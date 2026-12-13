#ifndef CAN_BENCH_H
#define CAN_BENCH_H

#include <stdint.h>

/* MCU node API. TX and RX in the implementation refer to the MCU. */

void CAN_Init(void);

uint32_t CAN_GetTimeUs(void);
void CAN_Process(void);

#endif
