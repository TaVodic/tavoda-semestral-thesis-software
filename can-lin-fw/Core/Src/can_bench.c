/* CAN benchmark MCU node. TX and RX in this module refer to the MCU. */
#include "can_bench.h"
#include "main.h"
#include <stdio.h>

/* Peripheral handles are created by CubeMX in main.c. */
extern FDCAN_HandleTypeDef hfdcan1;
extern TIM_HandleTypeDef htim2;

#define BENCH_COMMAND_ID  0x100U
#define BENCH_RESPONSE_ID 0x101U
#define BENCH_DATA_ID     0x123U

#define BENCH_CMD_RESET      0x04U
#define BENCH_CMD_START_TX   0x02U
#define BENCH_CMD_ARM_RX     0x01U
#define BENCH_CMD_GET_RESULT 0x03U

#define BENCH_RSP_READY  0x80U
#define BENCH_RSP_ERROR  0xFFU
#define BENCH_RSP_RESULT 0x81U

#define BENCH_ERROR_UNKNOWN_COMMAND 1U
#define BENCH_ERROR_ARGUMENT        2U
#define BENCH_ERROR_STATE           3U

#define BENCH_FLAG_RX_LOST   (1UL << 0U)
#define BENCH_FLAG_CAN_ERROR (1UL << 2U)
#define BENCH_FLAG_BUS_OFF   (1UL << 3U)
#define BENCH_FLAG_TX_LOST   (1UL << 1U)
#define BENCH_FLAG_TX_STALL  (1UL << 4U)

#define BENCH_MARK_READY 1U
#define BENCH_MARK_DATA  2U

#define BENCH_TX_STALL_US 1000000U

typedef enum {
  BENCH_IDLE = 0,
  BENCH_RX_ACTIVE,
  BENCH_TX_WAIT_READY,
  BENCH_TX_ACTIVE,
  BENCH_DONE
} CAN_State;

typedef struct {
  uint32_t frame_count;
  uint32_t elapsed_us;
  uint32_t sequence_errors;
  uint32_t data_errors;
  uint32_t error_flags;
} CAN_Result;

static volatile CAN_State bench_state = BENCH_IDLE;
static volatile CAN_Result bench_result;

static volatile uint32_t expected_frame_count = 0U;
static volatile uint32_t rx_next_sequence = 0U;
static volatile uint32_t rx_first_us = 0U;

/* The interrupt publishes one command for the main loop. */
static volatile uint8_t command_pending = 0U;
static volatile uint8_t pending_command = 0U;
static volatile uint32_t pending_argument = 0U;

static uint32_t tx_queued_frames = 0U;
static volatile uint32_t tx_first_us = 0U;
static volatile uint32_t tx_last_progress_us = 0U;

static uint32_t CAN_ReadU32(const uint8_t *data) {
  /* Assemble four little-endian bytes into one unsigned value. */
  return ((uint32_t)data[0]) | ((uint32_t)data[1] << 8U) | ((uint32_t)data[2] << 16U) |
         ((uint32_t)data[3] << 24U);
}

static void CAN_WriteU32(uint8_t *data, uint32_t value) {
  /* Store the least significant byte first. */
  data[0] = (uint8_t)value;
  data[1] = (uint8_t)(value >> 8U);
  data[2] = (uint8_t)(value >> 16U);
  data[3] = (uint8_t)(value >> 24U);
}

static void CAN_ResetRun(void) {
  uint32_t saved_interrupt_mask = __get_PRIMASK();

  /* Clear shared measurements while CAN interrupt updates are paused. */
  __disable_irq();

  bench_state = BENCH_IDLE;

  bench_result.frame_count = 0U;
  bench_result.elapsed_us = 0U;
  bench_result.sequence_errors = 0U;
  bench_result.data_errors = 0U;
  bench_result.error_flags = 0U;

  expected_frame_count = 0U;
  rx_next_sequence = 0U;
  rx_first_us = 0U;
  tx_queued_frames = 0U;
  tx_first_us = 0U;
  tx_last_progress_us = 0U;

  /* Clear retained HAL and interrupt error indications for the new run. */
  hfdcan1.ErrorCode = HAL_FDCAN_ERROR_NONE;
  __HAL_FDCAN_CLEAR_FLAG(&hfdcan1, FDCAN_FLAG_RX_FIFO0_MESSAGE_LOST | FDCAN_FLAG_ARB_PROTOCOL_ERROR | FDCAN_FLAG_DATA_PROTOCOL_ERROR | FDCAN_FLAG_BUS_OFF | FDCAN_FLAG_TX_EVT_FIFO_ELT_LOST);
  __set_PRIMASK(saved_interrupt_mask);
}

uint32_t CAN_GetTimeUs(void) {
  return __HAL_TIM_GET_COUNTER(&htim2);
}

static void CAN_SendControlResponse(uint8_t response, uint32_t value) {
  FDCAN_TxHeaderTypeDef header = {0};

  /*
     * Provide eight backing bytes because the HAL copies complete words.
     * DataLength selects the five bytes transmitted on the bus.
     */
  uint8_t payload[8] = {0};

  payload[0] = response;
  CAN_WriteU32(&payload[1], value);

  header.Identifier = BENCH_RESPONSE_ID;
  header.IdType = FDCAN_STANDARD_ID;
  header.TxFrameType = FDCAN_DATA_FRAME;
  header.DataLength = FDCAN_DLC_BYTES_5;
  header.ErrorStateIndicator = FDCAN_ESI_ACTIVE;
  header.BitRateSwitch = FDCAN_BRS_ON;
  header.FDFormat = FDCAN_FD_CAN;
  header.TxEventFifoControl = FDCAN_NO_TX_EVENTS;
  header.MessageMarker = 0U;

  /* Confirm READY transmission before starting the data burst. */
  if (bench_state == BENCH_TX_WAIT_READY && response == BENCH_RSP_READY) {
    header.TxEventFifoControl = FDCAN_STORE_TX_EVENTS;
    header.MessageMarker = BENCH_MARK_READY;
  }

  if (HAL_FDCAN_AddMessageToTxFifoQ(&hfdcan1, &header, payload) != HAL_OK) {
    Error_Handler();
  }
}

static void CAN_SendResult(void) {
  CAN_Result snapshot;
  FDCAN_TxHeaderTypeDef header = {0};
  uint8_t payload[24] = {0};

  uint32_t saved_interrupt_mask = __get_PRIMASK();

  /* Freeze MCU acquisition and copy a consistent set of measurements. */
  __disable_irq();

  bench_state = BENCH_DONE;
  snapshot = bench_result;

  __set_PRIMASK(saved_interrupt_mask);

  payload[0] = BENCH_RSP_RESULT;

  CAN_WriteU32(&payload[1], snapshot.frame_count);
  CAN_WriteU32(&payload[5], snapshot.elapsed_us);
  CAN_WriteU32(&payload[9], snapshot.sequence_errors);
  CAN_WriteU32(&payload[13], snapshot.data_errors);
  CAN_WriteU32(&payload[17], snapshot.error_flags);

  header.Identifier = BENCH_RESPONSE_ID;
  header.IdType = FDCAN_STANDARD_ID;
  header.TxFrameType = FDCAN_DATA_FRAME;
  header.DataLength = FDCAN_DLC_BYTES_24;
  header.ErrorStateIndicator = FDCAN_ESI_ACTIVE;
  header.BitRateSwitch = FDCAN_BRS_ON;
  header.FDFormat = FDCAN_FD_CAN;
  header.TxEventFifoControl = FDCAN_NO_TX_EVENTS;
  header.MessageMarker = 0U;

  if (HAL_FDCAN_AddMessageToTxFifoQ(&hfdcan1, &header, payload) != HAL_OK) {
    Error_Handler();
  }

  printf("MCU result: frames=%lu, elapsed=%lu us, sequence_errors=%lu, data_errors=%lu, flags=0x%08lX\r\n", (unsigned long)snapshot.frame_count, (unsigned long)snapshot.elapsed_us, (unsigned long)snapshot.sequence_errors, (unsigned long)snapshot.data_errors, (unsigned long)snapshot.error_flags);
}

static void CAN_ProcessRxFrame(const FDCAN_RxHeaderTypeDef *header, const uint8_t *payload, uint32_t timestamp_us) {
  if (bench_state != BENCH_RX_ACTIVE) {
    return;
  }

  if (bench_result.frame_count == 0U) {
    rx_first_us = timestamp_us;
  }

  /*
     * Unsigned subtraction handles counter wrap when the elapsed interval
     * is shorter than one complete timer period.
     */
  bench_result.elapsed_us = timestamp_us - rx_first_us;
  bench_result.frame_count++;

  if (header->FDFormat != FDCAN_FD_CAN || header->BitRateSwitch != FDCAN_BRS_ON ||
      header->DataLength != FDCAN_DLC_BYTES_64) {
    bench_result.data_errors++;
    return;
  }

  uint32_t sequence = CAN_ReadU32(payload);

  if (sequence != rx_next_sequence || sequence >= expected_frame_count) {
    bench_result.sequence_errors++;
  }

  /* Continue checking from the sequence actually received. */
  rx_next_sequence = sequence + 1U;

  for (uint32_t index = 4U; index < 64U; index++) {
    if (payload[index] != (uint8_t)index) {
      bench_result.data_errors++;
      break;
    }
  }
}

static void CAN_StopTx(uint32_t error_flag) {
  uint32_t saved_interrupt_mask = __get_PRIMASK();

  /* Stop generation and request cancellation of outstanding transmissions. */
  __disable_irq();

  bench_state = BENCH_DONE;
  bench_result.error_flags |= error_flag;

  uint32_t pending = READ_REG(hfdcan1.Instance->TXBRP);

  if (pending != 0U) {
    if (HAL_FDCAN_AbortTxRequest(&hfdcan1, pending) != HAL_OK) {
      Error_Handler();
    }
  }

  __set_PRIMASK(saved_interrupt_mask);
}

static void CAN_FillTxFifo(void) {
  if (bench_state != BENCH_TX_WAIT_READY && bench_state != BENCH_TX_ACTIVE) {
    return;
  }

  if (bench_result.error_flags != 0U) {
    CAN_StopTx(0U);
    return;
  }

  /*
     * Read the progress timestamp before reading the current time.
     * A later interrupt update then leaves the elapsed calculation valid.
     */
  uint32_t last_progress = tx_last_progress_us;

  if ((uint32_t)(CAN_GetTimeUs() - last_progress) >= BENCH_TX_STALL_US) {
    CAN_StopTx(BENCH_FLAG_TX_STALL);
    return;
  }

  if (bench_state != BENCH_TX_ACTIVE) {
    return;
  }

  FDCAN_TxHeaderTypeDef header = {0};
  uint8_t payload[64];

  header.Identifier = BENCH_DATA_ID;
  header.IdType = FDCAN_STANDARD_ID;
  header.TxFrameType = FDCAN_DATA_FRAME;
  header.DataLength = FDCAN_DLC_BYTES_64;
  header.ErrorStateIndicator = FDCAN_ESI_ACTIVE;
  header.BitRateSwitch = FDCAN_BRS_ON;
  header.FDFormat = FDCAN_FD_CAN;
  header.TxEventFifoControl = FDCAN_STORE_TX_EVENTS;
  header.MessageMarker = BENCH_MARK_DATA;

  for (uint32_t index = 4U; index < 64U; index++) {
    payload[index] = (uint8_t)index;
  }

  /* Supply every available FIFO slot while frames remain to be submitted. */
  while (bench_state == BENCH_TX_ACTIVE && tx_queued_frames < expected_frame_count &&
         HAL_FDCAN_GetTxFifoFreeLevel(&hfdcan1) > 0U) {
    CAN_WriteU32(payload, tx_queued_frames);

    if (HAL_FDCAN_AddMessageToTxFifoQ(&hfdcan1, &header, payload) != HAL_OK) {
      CAN_StopTx(BENCH_FLAG_CAN_ERROR);
      return;
    }

    tx_queued_frames++;
  }
}

void CAN_Init(void) {
  FDCAN_FilterTypeDef filter = {0};

  /* Start TIM2 as a free-running microsecond counter. */
  __HAL_TIM_SET_COUNTER(&htim2, 0U);

  if (HAL_TIM_Base_Start(&htim2) != HAL_OK) {
    Error_Handler();
  }

  /* Route commands and benchmark data into RX FIFO0. */
  filter.IdType = FDCAN_STANDARD_ID;
  filter.FilterIndex = 0U;
  filter.FilterType = FDCAN_FILTER_DUAL;
  filter.FilterConfig = FDCAN_FILTER_TO_RXFIFO0;
  filter.FilterID1 = BENCH_COMMAND_ID;
  filter.FilterID2 = BENCH_DATA_ID;

  if (HAL_FDCAN_ConfigFilter(&hfdcan1, &filter) != HAL_OK) {
    Error_Handler();
  }

  /* Accept the configured IDs and reject other IDs and remote frames. */
  if (HAL_FDCAN_ConfigGlobalFilter(&hfdcan1, FDCAN_REJECT, FDCAN_REJECT, FDCAN_REJECT_REMOTE, FDCAN_REJECT_REMOTE) != HAL_OK) {
    Error_Handler();
  }

  /*
     * Compensate the transceiver loop delay during CAN FD transmission.
     * Use ST's recommended starting offset for these bit-timing settings.
     */
  uint32_t tdc_offset = hfdcan1.Init.DataPrescaler * hfdcan1.Init.DataTimeSeg1;

  if (HAL_FDCAN_ConfigTxDelayCompensation(&hfdcan1, tdc_offset, 0U) != HAL_OK) {
    Error_Handler();
  }

  if (HAL_FDCAN_EnableTxDelayCompensation(&hfdcan1) != HAL_OK) {
    Error_Handler();
  }

  uint32_t notifications = FDCAN_IT_RX_FIFO0_NEW_MESSAGE | FDCAN_IT_RX_FIFO0_MESSAGE_LOST |
                           FDCAN_IT_ARB_PROTOCOL_ERROR | FDCAN_IT_DATA_PROTOCOL_ERROR | FDCAN_IT_BUS_OFF |
                           FDCAN_IT_TX_EVT_FIFO_NEW_DATA | FDCAN_IT_TX_EVT_FIFO_ELT_LOST;

  if (HAL_FDCAN_ActivateNotification(&hfdcan1, notifications, 0U) != HAL_OK) {
    Error_Handler();
  }

  /* Put the CAN controller on the bus. */
  if (HAL_FDCAN_Start(&hfdcan1) != HAL_OK) {
    Error_Handler();
  }
}

void CAN_Process(void) {
  uint8_t command;
  uint32_t argument;
  uint32_t saved_interrupt_mask;

  CAN_FillTxFifo();

  /* Handle commands and serial logging after the transmit burst finishes. */
  if (bench_state == BENCH_TX_WAIT_READY || bench_state == BENCH_TX_ACTIVE) {
    return;
  }

  /* Wait for outstanding transmissions or cancellations to complete. */
  if (READ_REG(hfdcan1.Instance->TXBRP) != 0U) {
    return;
  }

  if (command_pending == 0U) {
    return;
  }

  /* Keep the command pending until a reply can be queued. */
  if (HAL_FDCAN_GetTxFifoFreeLevel(&hfdcan1) == 0U) {
    return;
  }

  /*
     * Copy the shared command as one protected operation.
     * Restore the interrupt state that was active on entry.
     */
  saved_interrupt_mask = __get_PRIMASK();
  __disable_irq();

  command = pending_command;
  argument = pending_argument;
  command_pending = 0U;

  __set_PRIMASK(saved_interrupt_mask);

  printf("MCU command received: 0x%02X, argument=%lu\r\n", (unsigned int)command, (unsigned long)argument);

  if (command == BENCH_CMD_RESET) {
    if (argument != 0U) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_ARGUMENT);
      return;
    }

    CAN_ResetRun();
    CAN_SendControlResponse(BENCH_RSP_READY, 0U);
    return;
  }

  if (command == BENCH_CMD_ARM_RX) {
    if (argument < 2U) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_ARGUMENT);
      return;
    }

    if (bench_state == BENCH_RX_ACTIVE) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_STATE);
      return;
    }

    CAN_ResetRun();

    expected_frame_count = argument;
    bench_state = BENCH_RX_ACTIVE;

    CAN_SendControlResponse(BENCH_RSP_READY, argument);
    return;
  }

  if (command == BENCH_CMD_START_TX) {
    if (argument < 2U) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_ARGUMENT);
      return;
    }

    if (bench_state == BENCH_RX_ACTIVE) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_STATE);
      return;
    }

    CAN_ResetRun();

    expected_frame_count = argument;
    tx_last_progress_us = CAN_GetTimeUs();
    bench_state = BENCH_TX_WAIT_READY;

    CAN_SendControlResponse(BENCH_RSP_READY, argument);
    return;
  }

  if (command == BENCH_CMD_GET_RESULT) {
    if (argument != 0U) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_ARGUMENT);
      return;
    }

    if (bench_state == BENCH_IDLE) {
      CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_STATE);
      return;
    }

    CAN_SendResult();
    return;
  }

  CAN_SendControlResponse(BENCH_RSP_ERROR, BENCH_ERROR_UNKNOWN_COMMAND);
}

void HAL_FDCAN_RxFifo0Callback(FDCAN_HandleTypeDef *hfdcan, uint32_t interrupt_flags) {
  FDCAN_RxHeaderTypeDef header;
  uint8_t payload[64];

  if (hfdcan->Instance != FDCAN1) {
    return;
  }

  if ((interrupt_flags & FDCAN_IT_RX_FIFO0_MESSAGE_LOST) != 0U && bench_state != BENCH_IDLE) {
    bench_result.error_flags |= BENCH_FLAG_RX_LOST;
  }

  /* Read frames in FIFO order, including data preceding GET_RESULT. */
  while (HAL_FDCAN_GetRxFifoFillLevel(hfdcan, FDCAN_RX_FIFO0) > 0U) {
    if (HAL_FDCAN_GetRxMessage(hfdcan, FDCAN_RX_FIFO0, &header, payload) != HAL_OK) {
      Error_Handler();
    }

    uint32_t timestamp_us = CAN_GetTimeUs();

    if (header.IdType != FDCAN_STANDARD_ID || header.RxFrameType != FDCAN_DATA_FRAME) {
      continue;
    }

    if (header.Identifier == BENCH_DATA_ID) {
      CAN_ProcessRxFrame(&header, payload, timestamp_us);
      continue;
    }

    if (header.Identifier != BENCH_COMMAND_ID || header.FDFormat != FDCAN_FD_CAN ||
        header.BitRateSwitch != FDCAN_BRS_ON || header.DataLength != FDCAN_DLC_BYTES_5) {
      continue;
    }

    if (command_pending == 0U) {
      pending_command = payload[0];
      pending_argument = CAN_ReadU32(&payload[1]);

      /* Publish the command after storing both fields. */
      command_pending = 1U;
    }
  }
}

void HAL_FDCAN_ErrorCallback(FDCAN_HandleTypeDef *hfdcan) {
  if (hfdcan->Instance == FDCAN1 && bench_state != BENCH_IDLE) {
    bench_result.error_flags |= BENCH_FLAG_CAN_ERROR;
  }
}

void HAL_FDCAN_ErrorStatusCallback(FDCAN_HandleTypeDef *hfdcan, uint32_t interrupt_flags) {
  if (hfdcan->Instance != FDCAN1 || bench_state == BENCH_IDLE) {
    return;
  }

  if ((interrupt_flags & FDCAN_IT_BUS_OFF) != 0U) {
    bench_result.error_flags |= BENCH_FLAG_BUS_OFF;
  }
}

void HAL_FDCAN_TxEventFifoCallback(FDCAN_HandleTypeDef *hfdcan, uint32_t interrupt_flags) {
  FDCAN_TxEventFifoTypeDef event;

  if (hfdcan->Instance != FDCAN1) {
    return;
  }

  if ((interrupt_flags & FDCAN_IT_TX_EVT_FIFO_ELT_LOST) != 0U && bench_state != BENCH_IDLE) {
    bench_result.error_flags |= BENCH_FLAG_TX_LOST;
  }

  /* Count successful MCU transmissions and record their completion timing. */
  while ((READ_REG(hfdcan->Instance->TXEFS) & FDCAN_TXEFS_EFFL) != 0U) {
    if (HAL_FDCAN_GetTxEvent(hfdcan, &event) != HAL_OK) {
      Error_Handler();
    }

    uint32_t timestamp_us = CAN_GetTimeUs();

    if (bench_state != BENCH_TX_WAIT_READY && bench_state != BENCH_TX_ACTIVE) {
      continue;
    }

    if (event.EventType != FDCAN_TX_EVENT) {
      bench_result.error_flags |= BENCH_FLAG_CAN_ERROR;
      continue;
    }

    if (event.MessageMarker == BENCH_MARK_READY && bench_state == BENCH_TX_WAIT_READY) {
      tx_last_progress_us = timestamp_us;
      bench_state = BENCH_TX_ACTIVE;
      continue;
    }

    if (event.MessageMarker == BENCH_MARK_DATA && bench_state == BENCH_TX_ACTIVE) {
      if (bench_result.frame_count == 0U) {
        tx_first_us = timestamp_us;
      }

      bench_result.frame_count++;
      bench_result.elapsed_us = timestamp_us - tx_first_us;
      tx_last_progress_us = timestamp_us;

      if (bench_result.frame_count == expected_frame_count) {
        bench_state = BENCH_DONE;
      }
    }
  }
}
