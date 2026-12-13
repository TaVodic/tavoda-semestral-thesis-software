/*
 * ESP32-S3 firmware: the device half of the USB CDC benchmark.
 *
 * Start reading at app_main(), the entry point called by ESP-IDF.
 * It initializes USB, waits for the PC, and calls transaction() for each test.
 * transaction() understands three commands:
 *   1 = upload:   receive bytes from the PC and check their values.
 *   2 = download: generate bytes and send them to the PC.
 *   3 = echo:     return the received bytes so the PC can measure round-trip time.
 *
 * CDC ACM is the USB serial interface that appears as a COM port on the PC.
 * TinyUSB manages USB packets; this file deals with a continuous byte stream.
 * FreeRTOS is the scheduler that lets our application and TinyUSB share the CPU.
 * Python measures elapsed time; the download sender controls its duration.
 * The exact byte format is documented in ../../usb-benchmark-sw/README.md.
 */
/* Standard C types and byte comparison, followed by ESP-IDF/FreeRTOS/USB APIs. */
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "tinyusb.h"
#include "tinyusb_cdc_acm.h"
#include "tinyusb_default_config.h"
#include <stdint.h>
#include <string.h>
#include "benchmark_protocol.h"

#define TIMEOUT_US 10000000LL             /* Abort after 10 seconds without progress. */
/* static keeps these objects for the lifetime of the program and private to
 * this source file. worker identifies our FreeRTOS task; data is reused so no
 * memory allocation is needed while transferring payloads. uint8_t = one byte. */
static TaskHandle_t worker;

/* TinyUSB calls this callback from its own task when receive data is available.
 * A notification wakes our application task. The application then reads bytes.
 * Keeping the callback short lets TinyUSB continue servicing the USB connection. */
static void received(int itf, cdcacm_event_t *event) {
  /* These arguments are required by the callback API but unused here.
   * Casting to void tells the compiler that this is intentional. */
  (void)itf;
  (void)event;
  xTaskNotifyGive(worker);
}

/* Read exactly size bytes into the memory pointed to by dst.
 * Return true on success, false on a driver error or a no-progress timeout.
 * One USB receive event may provide only part of the requested data, so loop.
 * Only app_main reads/writes. The USB callback never blocks or copies data. */
static bool read_exact(uint8_t *dst, size_t size) {
  /* esp_timer_get_time() counts microseconds; last tracks the last progress. */
  int64_t last = esp_timer_get_time();
  while (size) {
    size_t n = 0;
    /* Interface 0 is our only CDC port. &n passes the address of n so the
     * driver can write the actual number of bytes read into that variable. */
    if (tinyusb_cdcacm_read(0, dst, size, &n) != ESP_OK) {
      return false;
    }
    /* Advance the destination pointer and reduce the remaining byte count. */
    dst += n;
    size -= n;
    if (n) {
      last = esp_timer_get_time();
    } else {
      if (esp_timer_get_time() - last > TIMEOUT_US) {
        return false;
      }
      /* Sleep until notified, or for at most 10 ms. A receive notification
       * can wake us sooner; this is NOT a fixed 10 ms delay per transfer.
       * pdTRUE clears the accumulated notification count when consumed. */
      ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(10));
    }
  }
  return true;
}

/* Queue every byte for transmission, retrying if the TX buffer fills up.
 * const means we do not modify the caller's source bytes. Success means queued,
 * not necessarily already received by the PC. The host checks actual reception. */
static bool write_all(const uint8_t *src, size_t size) {
  int64_t last = esp_timer_get_time();
  while (size) {
    if (!tud_cdc_connected()) {
      return false;
    }
    /* n may be smaller than size, including zero when the buffer is full. */
    size_t n = tinyusb_cdcacm_write_queue(0, src, size);
    src += n;
    size -= n;
    /* A pending nonblocking flush is normal. Backpressure is never dropped. */
    tinyusb_cdcacm_write_flush(0, 0);
    /* The second argument above is zero: request transmission without
     * waiting inside flush(). TinyUSB continues sending in the background. */
    if (n) {
      last = esp_timer_get_time();
    } else {
      if (esp_timer_get_time() - last > TIMEOUT_US) {
        return false;
      }
      /* Give other tasks CPU time before retrying. One scheduler tick is
       * 1 ms with this project's CONFIG_FREERTOS_HZ=1000 setting. */
      vTaskDelay(1);
    }
  }
  return true;
}

/* The shared protocol uses the existing bounded CDC stream helpers. */
static bool protocol_read(void *context, uint8_t *dst, uint32_t size) {
  (void)context;
  return read_exact(dst, size);
}

static bool protocol_write(void *context, const uint8_t *src, uint32_t size) {
  (void)context;
  return write_all(src, size);
}

static uint64_t protocol_now_us(void *context) {
  (void)context;
  return (uint64_t)esp_timer_get_time();
}

static bool transaction(void) {
  const bench_io io = {NULL, protocol_read, protocol_write, protocol_now_us};
  return bench_transaction(&io);
}

void app_main(void) {
  /* Save the current task handle before callbacks can begin notifying it. */
  worker = xTaskGetCurrentTaskHandle();
  const tinyusb_config_t config = TINYUSB_DEFAULT_CONFIG();
  /* Install the USB stack with its default CDC descriptors/configuration.
   * ESP_ERROR_CHECK stops execution on initialization failure. */
  ESP_ERROR_CHECK(tinyusb_driver_install(&config));
  const tinyusb_config_cdcacm_t cdc = {
      .cdc_port = 0,
      .callback_rx = received,
  };
  /* C designated initializers name the fields being set; other fields are 0.
   * Register our callback for incoming bytes on CDC interface 0. */
  ESP_ERROR_CHECK(tinyusb_cdcacm_init(&cdc));
  /* Logs go to UART0, not into the binary benchmark stream. */
  ESP_LOGI("benchmark", "S3B2 CDC benchmark ready");
  /* for (;;) means run forever. TinyUSB uses the host's DTR control signal
   * as part of its connected indication; Python asserts DTR when opening. */
  for (;;) {
    while (!tud_cdc_connected()) {
      vTaskDelay(pdMS_TO_TICKS(10));
    }
    /* An idle open port is fine; only partial commands/payloads time out. */
    if (!tud_cdc_available()) {
      /* No command yet: sleep rather than continuously busy-looping. */
      ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(10));
      continue;
    }
    if (!transaction()) {
      /* An aborted session requires reconnect/reset, never parse leftover payload. */
      /* Wait for the host to close/disconnect, then reboot to clear state. */
      while (tud_cdc_connected()) {
        vTaskDelay(pdMS_TO_TICKS(10));
      }
      esp_restart();
    }
  }
}
