/*
 * LIN benchmark: UART7, 20 kbit/s, enhanced checksum, eight data bytes.
 * PB4 (TX) -> TLIN1029A TXD; PA8 (RX) <- TLIN1029A RXD; EN = 3.3 V.
 * The master node needs the external LIN pullup and series diode.
 *
 * ST-LINK VCP commands use the CAN_bench payload: command + uint32 LE.
 * READY/ERROR contain five bytes; RESULT contains 24 bytes, including padding.
 * The VCP carries binary control messages. LIN carries the benchmark data.
 * PC-to-MCU cycles IDs 0x20..0x2F with preloaded sequence values 0..15.
 * MCU-to-PC uses ID 0x12 and an increasing 32-bit sequence value.
 * Frames run back-to-back; the STM32 timer measures the achieved throughput.
 */
#include "lin_bench.h"
#include "main.h"
#include <string.h>

extern UART_HandleTypeDef huart3;
extern UART_HandleTypeDef huart7;
extern TIM_HandleTypeDef htim2;

#define LIN_MCU_TX_ID  0x12U
#define LIN_MCU_RX_ID_BASE 0x20U
#define LIN_RX_RESPONSE_COUNT 16U
#define LIN_DATA_SIZE  8U
#define LIN_TIMEOUT_MS 10U
/* Allow one 50 us bit time for the received checksum's stop bit to finish. */
#define LIN_RX_STOP_GUARD_US 50U
/* Bound normal run length using a conservative 10 ms allowance per frame. */
#define LIN_MAX_FRAMES (UINT32_MAX / (LIN_TIMEOUT_MS * 1000U))

#define CMD_ARM_RX     0x01U
#define CMD_START_TX   0x02U
#define CMD_GET_RESULT 0x03U
#define CMD_RESET      0x04U
#define RSP_READY      0x80U
#define RSP_RESULT     0x81U
#define RSP_ERROR      0xFFU

#define ERROR_UNKNOWN_COMMAND 1U
#define ERROR_ARGUMENT        2U
#define ERROR_STATE           3U

#define FLAG_UART_ERROR     (1UL << 0U)
#define FLAG_CHECKSUM_ERROR (1UL << 1U)
#define FLAG_ECHO_ERROR     (1UL << 2U)

typedef enum { LIN_IDLE = 0, LIN_RX_ACTIVE, LIN_TX_ACTIVE, LIN_DONE } LIN_State;

typedef struct {
  uint32_t frame_count;
  uint32_t elapsed_us;
  uint32_t sequence_errors;
  uint32_t data_errors;
  uint32_t error_flags;
} LIN_Result;

static LIN_State bench_state = LIN_IDLE;
static LIN_Result result;
static uint32_t expected_count;
static uint32_t first_frame_us;

/* The UART interrupt fills one command while the main loop handles LIN. */
static uint8_t command_bytes[5];
static volatile uint8_t command_pending;
static volatile uint8_t command_rx_error;

static uint32_t LIN_TimeUs(void) { return __HAL_TIM_GET_COUNTER(&htim2); }

static uint32_t LIN_ReadU32(const uint8_t *data) {
  return (uint32_t)data[0] | ((uint32_t)data[1] << 8U) | ((uint32_t)data[2] << 16U) |
         ((uint32_t)data[3] << 24U);
}

static void LIN_WriteU32(uint8_t *data, uint32_t value) {
  data[0] = (uint8_t)value;
  data[1] = (uint8_t)(value >> 8U);
  data[2] = (uint8_t)(value >> 16U);
  data[3] = (uint8_t)(value >> 24U);
}

static uint8_t LIN_ProtectedId(uint8_t identifier) {
  /* LIN adds two parity bits to the six-bit frame identifier. */
  uint8_t p0 = (identifier ^ (identifier >> 1U) ^ (identifier >> 2U) ^ (identifier >> 4U)) & 1U;
  uint8_t p1 = (~((identifier >> 1U) ^ (identifier >> 3U) ^ (identifier >> 4U) ^ (identifier >> 5U))) & 1U;
  return identifier | (uint8_t)(p0 << 6U) | (uint8_t)(p1 << 7U);
}

static uint8_t LIN_Checksum(uint8_t protected_id, const uint8_t *data) {
  /* Enhanced checksum includes the protected identifier and end-around carry. */
  uint16_t sum = protected_id;

  for (uint32_t index = 0U; index < LIN_DATA_SIZE; index++) {
    sum += data[index];
    if (sum > 255U) {
      sum -= 255U;
    }
  }

  return (uint8_t)(~sum);
}

static void LIN_SendControl(uint8_t response, uint32_t value) {
  uint8_t bytes[5];
  bytes[0] = response;
  LIN_WriteU32(&bytes[1], value);

  if (HAL_UART_Transmit(&huart3, bytes, sizeof(bytes), 100U) != HAL_OK) {
    Error_Handler();
  }
}

static void LIN_SendResult(void) {
  uint8_t bytes[24] = {0};
  bench_state = LIN_DONE;
  bytes[0] = RSP_RESULT;
  LIN_WriteU32(&bytes[1], result.frame_count);
  LIN_WriteU32(&bytes[5], result.elapsed_us);
  LIN_WriteU32(&bytes[9], result.sequence_errors);
  LIN_WriteU32(&bytes[13], result.data_errors);
  LIN_WriteU32(&bytes[17], result.error_flags);

  if (HAL_UART_Transmit(&huart3, bytes, sizeof(bytes), 100U) != HAL_OK) {
    Error_Handler();
  }
}

static void LIN_ResetRun(void) {
  bench_state = LIN_IDLE;
  memset(&result, 0, sizeof(result));
  expected_count = 0U;
  first_frame_us = 0U;
}

static void LIN_ArmCommandReception(void) {
  if (HAL_UART_Receive_IT(&huart3, command_bytes, sizeof(command_bytes)) != HAL_OK) {
    Error_Handler();
  }
}

static void LIN_HandleCommand(void) {
  uint8_t command = command_bytes[0];
  uint32_t argument = LIN_ReadU32(&command_bytes[1]);
  command_pending = 0U;

  if (command == CMD_RESET) {
    if (argument != 0U) {
      LIN_SendControl(RSP_ERROR, ERROR_ARGUMENT);
      return;
    }
    LIN_ResetRun();
    LIN_SendControl(RSP_READY, 0U);
    return;
  }

  if (command == CMD_GET_RESULT) {
    if (argument != 0U) {
      LIN_SendControl(RSP_ERROR, ERROR_ARGUMENT);
      return;
    }
    if (bench_state == LIN_IDLE) {
      LIN_SendControl(RSP_ERROR, ERROR_STATE);
      return;
    }
    /* An early result request stops the burst and returns partial counters. */
    LIN_SendResult();
    return;
  }

  if (command != CMD_ARM_RX && command != CMD_START_TX) {
    LIN_SendControl(RSP_ERROR, ERROR_UNKNOWN_COMMAND);
    return;
  }
  if (argument < 2U || argument > LIN_MAX_FRAMES) {
    LIN_SendControl(RSP_ERROR, ERROR_ARGUMENT);
    return;
  }
  if (bench_state == LIN_RX_ACTIVE || bench_state == LIN_TX_ACTIVE) {
    LIN_SendControl(RSP_ERROR, ERROR_STATE);
    return;
  }

  LIN_ResetRun();
  expected_count = argument;
  if (command == CMD_ARM_RX) {
    bench_state = LIN_RX_ACTIVE;
  } else {
    bench_state = LIN_TX_ACTIVE;
  }
  LIN_SendControl(RSP_READY, argument);
}

static uint8_t LIN_WaitForBreakComplete(void) {
  uint32_t start_ms = HAL_GetTick();
  /* SBKF clears during the stop bits when the requested break finishes. */
  while (__HAL_UART_GET_FLAG(&huart7, UART_FLAG_SBKF) != RESET) {
    if ((uint32_t)(HAL_GetTick() - start_ms) >= LIN_TIMEOUT_MS) {
      result.error_flags |= FLAG_UART_ERROR;
      return 0U;
    }
  }
  return 1U;
}

static uint8_t LIN_SendByte(uint8_t byte) {
  uint8_t echo;

  /* Read each transmitted byte through the transceiver before sending the next. */
  if (HAL_UART_Transmit(&huart7, &byte, 1U, LIN_TIMEOUT_MS) != HAL_OK) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }
  if (HAL_UART_Receive(&huart7, &echo, 1U, LIN_TIMEOUT_MS) != HAL_OK) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }
  if ((READ_REG(huart7.Instance->ISR) & (USART_ISR_FE | USART_ISR_NE | USART_ISR_ORE)) != 0U) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }
  if (echo != byte) {
    result.error_flags |= FLAG_ECHO_ERROR;
    return 0U;
  }
  return 1U;
}

static uint8_t LIN_SendHeader(uint8_t protected_id) {
  /* LIN mode generates a 13-bit break followed by its recessive delimiter. */
  if (HAL_LIN_SendBreak(&huart7) != HAL_OK || LIN_WaitForBreakComplete() == 0U) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }

  /* Clear the framing indication and received zero from our own break. */
  __HAL_UART_CLEAR_FLAG(&huart7, UART_CLEAR_FEF | UART_CLEAR_NEF | UART_CLEAR_OREF | UART_CLEAR_LBDF);
  __HAL_UART_SEND_REQ(&huart7, UART_RXDATA_FLUSH_REQUEST);

  if (LIN_SendByte(0x55U) == 0U) {
    return 0U;
  }
  return LIN_SendByte(protected_id);
}

static uint8_t LIN_TransferFrame(void) {
  uint8_t data[LIN_DATA_SIZE + 1U];
  uint8_t identifier = LIN_MCU_TX_ID;
  if (bench_state == LIN_RX_ACTIVE) {
    /* Each ID selects one response already stored in the VN1630 hardware. */
    identifier = LIN_MCU_RX_ID_BASE + (uint8_t)(result.frame_count % LIN_RX_RESPONSE_COUNT);
  }
  uint8_t protected_id = LIN_ProtectedId(identifier);

  if (LIN_SendHeader(protected_id) == 0U) {
    return 0U;
  }

  if (bench_state == LIN_TX_ACTIVE) {
    LIN_WriteU32(data, result.frame_count);
    for (uint32_t index = 4U; index < LIN_DATA_SIZE; index++) {
      data[index] = (uint8_t)index;
    }
    data[LIN_DATA_SIZE] = LIN_Checksum(protected_id, data);

    for (uint32_t index = 0U; index < sizeof(data); index++) {
      if (LIN_SendByte(data[index]) == 0U) {
        return 0U;
      }
    }
    return 1U;
  }

  /* The VN1630 supplies the response to the MCU-generated header. */
  if (HAL_UART_Receive(&huart7, data, sizeof(data), LIN_TIMEOUT_MS) != HAL_OK) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }
  uint32_t received_us = LIN_TimeUs();
  if ((READ_REG(huart7.Instance->ISR) & (USART_ISR_FE | USART_ISR_NE | USART_ISR_ORE)) != 0U) {
    result.error_flags |= FLAG_UART_ERROR;
    return 0U;
  }
  if (data[LIN_DATA_SIZE] != LIN_Checksum(protected_id, data)) {
    result.error_flags |= FLAG_CHECKSUM_ERROR;
    return 0U;
  }
  /* The preloaded response sequence repeats after sixteen master headers. */
  if (LIN_ReadU32(data) != result.frame_count % LIN_RX_RESPONSE_COUNT) {
    result.sequence_errors++;
  }
  for (uint32_t index = 4U; index < LIN_DATA_SIZE; index++) {
    if (data[index] != (uint8_t)index) {
      result.data_errors++;
      break;
    }
  }
  /* Validate the data while allowing the final received stop bit to finish. */
  while ((uint32_t)(LIN_TimeUs() - received_us) < LIN_RX_STOP_GUARD_US) {
  }
  return 1U;
}

void LIN_Init(void) {
  __HAL_TIM_SET_COUNTER(&htim2, 0U);
  if (HAL_TIM_Base_Start(&htim2) != HAL_OK) {
    Error_Handler();
  }
  LIN_ResetRun();
  LIN_ArmCommandReception();
}

void LIN_Process(void) {
  if (command_rx_error != 0U) {
    /* Restart the five-byte command receiver after a serial overrun. */
    command_rx_error = 0U;
    command_pending = 0U;
    if (HAL_UART_AbortReceive(&huart3) != HAL_OK) {
      Error_Handler();
    }
    LIN_ArmCommandReception();
  }
  if (command_pending != 0U) {
    LIN_HandleCommand();
    LIN_ArmCommandReception();
  }
  if (bench_state != LIN_RX_ACTIVE && bench_state != LIN_TX_ACTIVE) {
    return;
  }

  /* Transfer one complete frame per call, then immediately service the next. */
  if (LIN_TransferFrame() == 0U) {
    bench_state = LIN_DONE;
    return;
  }
  uint32_t completed_us = LIN_TimeUs();
  if (result.frame_count == 0U) {
    first_frame_us = completed_us;
  }
  result.frame_count++;
  result.elapsed_us = completed_us - first_frame_us;
  if (result.frame_count == expected_count) {
    bench_state = LIN_DONE;
  }
}

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart) {
  if (huart->Instance == USART3) {
    command_pending = 1U;
  }
}

void HAL_UART_ErrorCallback(UART_HandleTypeDef *huart) {
  if (huart->Instance == USART3) {
    command_rx_error = 1U;
  }
}
