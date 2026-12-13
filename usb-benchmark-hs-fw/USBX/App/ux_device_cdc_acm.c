/* USER CODE BEGIN Header */
/**
 ******************************************************************************
 * @file    ux_device_cdc_acm.c
 * @author  MCD Application Team
 * @brief   USBX Device applicative file
 ******************************************************************************
 * @attention
 *
 * Copyright (c) 2026 STMicroelectronics.
 * All rights reserved.
 *
 * This software is licensed under terms that can be found in the LICENSE file
 * in the root directory of this software component.
 * If no LICENSE file comes with this software, it is provided AS-IS.
 *
 ******************************************************************************
 */
/* USER CODE END Header */

/* Includes ------------------------------------------------------------------*/
#include "ux_device_cdc_acm.h"

/* Private includes ----------------------------------------------------------*/
/* USER CODE BEGIN Includes */
#include <string.h>
#include "benchmark_protocol.h"
/* STM32 peripheral register types and register-access macros. */
#include "stm32h5xx_hal.h"

/* USER CODE END Includes */

/* Private typedef -----------------------------------------------------------*/
/* USER CODE BEGIN PTD */
typedef enum {
  BENCH_WAITING_FOR_HOST,
  BENCH_READING_COMMAND,
  BENCH_SENDING_READY,
  BENCH_READING_GO,
  BENCH_READING_PAYLOAD,
  BENCH_WRITING_PAYLOAD,
  BENCH_SENDING_DONE,
  BENCH_FINISHED
} BenchmarkStage;

/* USER CODE END PTD */

/* Private define ------------------------------------------------------------*/
/* USER CODE BEGIN PD */
#define CDC_EVENT_STATE_CHANGED (1UL << 0)
/* USER CODE END PD */

/* Private macro -------------------------------------------------------------*/
/* USER CODE BEGIN PM */

/* USER CODE END PM */

/* Private variables ---------------------------------------------------------*/
/* USER CODE BEGIN PV */
static UX_SLAVE_CLASS_CDC_ACM *cdc_instance = UX_NULL;
static UCHAR cdc_dtr = 0;
static TX_EVENT_FLAGS_GROUP cdc_events;

/* USB receive staging: protocol messages may share a USB packet. */
_Static_assert(BENCH_USB_RX_BATCH_SIZE <= UX_SLAVE_REQUEST_DATA_MAX_LENGTH, "RX batch must fit the USBX endpoint buffer");
_Static_assert(BENCH_USB_RX_BATCH_SIZE % 512U == 0, "RX batch must contain whole HS packets");
static UCHAR receive_buffer[BENCH_USB_RX_BATCH_SIZE];
static ULONG receive_position = 0;
static ULONG receive_length = 0;

static volatile BenchmarkStage benchmark_stage = BENCH_WAITING_FOR_HOST;

/* Count bytes returned by USBX, including command and GO bytes.
 * These help distinguish USB reception from protocol processing.
 */
static volatile ULONG usb_received_bytes = 0;
static volatile ULONG usb_last_read_length = 0;

/* USER CODE END PV */

/* Private function prototypes -----------------------------------------------*/
/* USER CODE BEGIN PFP */

/* USER CODE END PFP */

/* Private user code ---------------------------------------------------------*/
/* USER CODE BEGIN 0 */
UINT CDC_App_Init(void) {
  return tx_event_flags_create(&cdc_events, "CDC events");
}

UINT CDC_App_WaitStateChange(void) {
  ULONG actual_flags;

  return tx_event_flags_get(&cdc_events, CDC_EVENT_STATE_CHANGED, TX_OR_CLEAR,
                            &actual_flags, TX_WAIT_FOREVER);
}

static UX_SLAVE_CLASS_CDC_ACM *CDC_GetReadyInstance(void) {
  UX_SLAVE_CLASS_CDC_ACM *instance = UX_NULL;
  UINT previous_posture;

  /* Take a consistent snapshot of state updated by USB callbacks.
   * Restore interrupts before performing any blocking operation.
   */
  previous_posture = tx_interrupt_control(TX_INT_DISABLE);

  if (cdc_dtr != 0) {
    instance = cdc_instance;
  }

  tx_interrupt_control(previous_posture);

  return instance;
}

static UINT CDC_WriteAll(UX_SLAVE_CLASS_CDC_ACM *instance, const UCHAR *source,
                         ULONG length) {
  ULONG sent = 0;
  ULONG write_limit = length;
#if BENCH_USB_CDC_SHORT_PACKETS
  /* This Windows CDC workaround completes each USB read with a short packet.
   * Full-sized packets in a cancelled, partially filled usbser URB were seen
   * in the capture but never delivered to the application. Keep protocol
   * framing and validation unchanged; only USB write boundaries differ.
   */
  UX_SLAVE_ENDPOINT *endpoint = instance->ux_slave_class_cdc_acm_interface->ux_slave_interface_first_endpoint;
  if ((endpoint->ux_slave_endpoint_descriptor.bEndpointAddress & UX_ENDPOINT_DIRECTION) != UX_ENDPOINT_IN)
    endpoint = endpoint->ux_slave_endpoint_next_endpoint;
  ULONG packet_size = endpoint->ux_slave_endpoint_descriptor.wMaxPacketSize;
  if (packet_size < 2) return UX_ERROR;
  write_limit = packet_size - 1;
#endif

  while (sent < length) {
    ULONG actual_length = 0;
    ULONG requested = length - sent;
    if (requested > write_limit) requested = write_limit;

    /* USBX's synchronous write uses a mutable pointer type.
     * Our source buffer remains unchanged until the call completes.
     */
    UINT status = ux_device_class_cdc_acm_write(
        instance, (UCHAR *)(source + sent), requested, &actual_length);

    if (status != UX_SUCCESS)
      return status;

    if (actual_length == 0)
      return UX_ERROR;

    sent += actual_length;
  }

  return UX_SUCCESS;
}

static UINT CDC_ReadExact(UX_SLAVE_CLASS_CDC_ACM *instance, UCHAR *destination,
                          ULONG required_length) {
  ULONG copied = 0;

  while (copied < required_length) {
    if (receive_position == receive_length) {
      ULONG actual_length = 0;

      /* Request whole packets already needed by this protocol read. Small
       * reads retain one-packet staging so coalesced protocol bytes survive.
       * Bounding by needed bytes lets packet-aligned echoes complete without
       * waiting for the next host write or a terminating short packet.
       */
      ULONG requested = ((required_length - copied) / 512U) * 512U;
      UCHAR *read_destination = receive_buffer;

      /* USBX copies from its DMA endpoint buffer into this destination.
       * Whole packets fit in the caller's remaining space, so copy those
       * directly into the protocol buffer. Partial packets use staging to
       * preserve bytes belonging to the next protocol read.
       */
      if (requested >= 512U) read_destination = destination + copied;
      if (requested < 512U) requested = 512U;
      if (requested > sizeof(receive_buffer)) requested = sizeof(receive_buffer);

      UINT status = ux_device_class_cdc_acm_read(instance, read_destination, requested, &actual_length);

      if (status != UX_SUCCESS) {
        return status;
      }

      usb_last_read_length = actual_length;
      usb_received_bytes += actual_length;

      if (read_destination != receive_buffer) {
        copied += actual_length;
        continue;
      }

      receive_position = 0;
      receive_length = actual_length;

      /* A zero-length USB packet contains no protocol bytes. */
      if (receive_length == 0) {
        continue;
      }
    }

    ULONG available = receive_length - receive_position;
    ULONG needed = required_length - copied;
    ULONG copy_length = available;

    if (copy_length > needed) {
      copy_length = needed;
    }

    memcpy(destination + copied, receive_buffer + receive_position,
           copy_length);

    receive_position += copy_length;
    copied += copy_length;

    /* Any unused staging bytes remain for the next protocol read. */
  }

  return UX_SUCCESS;
}

static bool Protocol_Read(void *context, uint8_t *dst, uint32_t size) {
  benchmark_stage = BENCH_READING_PAYLOAD;
  return CDC_ReadExact((UX_SLAVE_CLASS_CDC_ACM *)context, dst, size) == UX_SUCCESS;
}

static bool Protocol_Write(void *context, const uint8_t *src, uint32_t size) {
  benchmark_stage = BENCH_WRITING_PAYLOAD;
  return CDC_WriteAll((UX_SLAVE_CLASS_CDC_ACM *)context, src, size) == UX_SUCCESS;
}

static uint64_t Protocol_NowUs(void *context) {
  (void)context;
  /* Unsigned subtraction extends the 32-bit HAL millisecond clock across wrap. */
  static uint32_t previous;
  static uint64_t milliseconds;
  uint32_t now = HAL_GetTick();
  milliseconds += (uint32_t)(now - previous);
  previous = now;
  return milliseconds * 1000;
}

UINT CDC_App_Transaction(void) {
  UX_SLAVE_CLASS_CDC_ACM *instance;
  UINT status;

  /* Wait for an active CDC interface with DTR asserted. */
  benchmark_stage = BENCH_WAITING_FOR_HOST;
  for (;;) {
    instance = CDC_GetReadyInstance();

    if (instance != UX_NULL) {
      break;
    }

    status = CDC_App_WaitStateChange();

    if (status != TX_SUCCESS) {
      return status;
    }
  }

  /* This initial implementation waits indefinitely for incoming data.
   * Configure timeouts before beginning the transaction, not while
   * an earlier transfer is still pending.
   *
   * USBX interprets these pointer arguments as scalar timeout values;
   * they are not addresses to dereference.
   */
  VOID *read_timeout = (VOID *)(ALIGN_TYPE)TX_WAIT_FOREVER;
  VOID *write_timeout = (VOID *)(ALIGN_TYPE)UX_MS_TO_TICK_NON_ZERO(2000);

  status = ux_device_class_cdc_acm_ioctl(
      instance, UX_SLAVE_CLASS_CDC_ACM_IOCTL_SET_READ_TIMEOUT, read_timeout);

  if (status != UX_SUCCESS) {
    return status;
  }

  status = ux_device_class_cdc_acm_ioctl(
      instance, UX_SLAVE_CLASS_CDC_ACM_IOCTL_SET_WRITE_TIMEOUT, write_timeout);

  if (status != UX_SUCCESS) {
    return status;
  }

  const bench_io io = {instance, Protocol_Read, Protocol_Write, Protocol_NowUs};
  bool success = bench_transaction(&io);
  benchmark_stage = success ? BENCH_FINISHED : BENCH_WAITING_FOR_HOST;
  return success ? UX_SUCCESS : UX_ERROR;
}

/* USER CODE END 0 */

/**
 * @brief  USBD_CDC_ACM_Activate
 *         This function is called when insertion of a CDC ACM device.
 * @param  cdc_acm_instance: Pointer to the cdc acm class instance.
 * @retval none
 */
VOID USBD_CDC_ACM_Activate(VOID *cdc_acm_instance) {
  /* USER CODE BEGIN USBD_CDC_ACM_Activate */
  // UX_PARAMETER_NOT_USED(cdc_acm_instance);

  /* Diagnostic: suppress OUT NAK interrupt notifications.
   *
   * The endpoint can still respond with NAK normally.
   * We are testing whether repeated NAK interrupts prevent the
   * application thread from preparing its next receive.
   *
   * USB_OTG_DEVICE_BASE selects the controller's device registers.
   */
  USB_OTG_DeviceTypeDef *usb_device =
      (USB_OTG_DeviceTypeDef *)((ULONG)USB_OTG_HS + USB_OTG_DEVICE_BASE);

  CLEAR_BIT(usb_device->DOEPMSK, USB_OTG_DOEPMSK_NAKM);

  cdc_instance = (UX_SLAVE_CLASS_CDC_ACM *)cdc_acm_instance;
  tx_event_flags_set(&cdc_events, CDC_EVENT_STATE_CHANGED, TX_OR);
  /* USER CODE END USBD_CDC_ACM_Activate */

  return;
}

/**
 * @brief  USBD_CDC_ACM_Deactivate
 *         This function is called when extraction of a CDC ACM device.
 * @param  cdc_acm_instance: Pointer to the cdc acm class instance.
 * @retval none
 */
VOID USBD_CDC_ACM_Deactivate(VOID *cdc_acm_instance) {
  /* USER CODE BEGIN USBD_CDC_ACM_Deactivate */
  UX_PARAMETER_NOT_USED(cdc_acm_instance);
  cdc_instance = UX_NULL;
  cdc_dtr = 0;
  tx_event_flags_set(&cdc_events, CDC_EVENT_STATE_CHANGED, TX_OR);
  /* USER CODE END USBD_CDC_ACM_Deactivate */

  return;
}

/**
 * @brief  USBD_CDC_ACM_ParameterChange
 *         This function is invoked to manage the CDC ACM class requests.
 * @param  cdc_acm_instance: Pointer to the cdc acm class instance.
 * @retval none
 */
VOID USBD_CDC_ACM_ParameterChange(VOID *cdc_acm_instance) {
  /* USER CODE BEGIN USBD_CDC_ACM_ParameterChange */
  UX_SLAVE_CLASS_CDC_ACM *instance = (UX_SLAVE_CLASS_CDC_ACM *)cdc_acm_instance;

  UX_SLAVE_CLASS_CDC_ACM_LINE_STATE_PARAMETER line_state = {0};

  if (ux_device_class_cdc_acm_ioctl(instance,
                                    UX_SLAVE_CLASS_CDC_ACM_IOCTL_GET_LINE_STATE,
                                    &line_state) == UX_SUCCESS) {
    cdc_dtr = line_state.ux_slave_class_cdc_acm_parameter_dtr;
    tx_event_flags_set(&cdc_events, CDC_EVENT_STATE_CHANGED, TX_OR);
  }

  /* USER CODE END USBD_CDC_ACM_ParameterChange */

  return;
}

/* USER CODE BEGIN 1 */

/* USER CODE END 1 */
