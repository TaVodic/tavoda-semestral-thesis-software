/* S3B2 protocol engine. Keep identical to the STM32 copy.
 * Transport callbacks must transfer exactly the requested bytes or return false.
 * Only the sender's clock controls throughput duration; the host measures the
 * complete GO-to-DONE interval. No clock synchronization is required.
 */
#ifndef BENCHMARK_PROTOCOL_H
#define BENCHMARK_PROTOCOL_H
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define BENCH_BLOCK 4096U
#define BENCH_MAX_DURATION_MS 3600000U
#define BENCH_MAX_EXCHANGES 2000000U

typedef struct {
  void *context;
  bool (*read)(void *, uint8_t *, uint32_t);
  bool (*write)(void *, const uint8_t *, uint32_t);
  uint64_t (*now_us)(void *);
} bench_io;

static uint32_t bench_get32(const uint8_t *p) {
  return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
         (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void bench_put(uint8_t *p, uint64_t value, unsigned width) {
  for (unsigned i = 0; i < width; ++i) p[i] = (uint8_t)(value >> (8 * i));
}

static bool bench_reply(const bench_io *io, uint32_t op,
                        uint64_t count, uint64_t errors) {
  uint8_t reply[24] = {'S', '3', 'R', '2'};
  bench_put(reply + 4, op, 4);
  bench_put(reply + 8, count, 8);
  bench_put(reply + 16, errors, 8);
  return io->write(io->context, reply, sizeof(reply));
}

static bool bench_transaction(const bench_io *io) {
  uint8_t command[16];
  /* One application task owns this buffer for the entire transaction. */
  static uint8_t block[BENCH_BLOCK + 4];
  /* Extra bytes allow a full block comparison at any 0..255 pattern offset. */
  static uint8_t expected[BENCH_BLOCK + 255];
  if (!io->read(io->context, command, sizeof(command))) return false;
  uint32_t op = bench_get32(command + 4);
  uint32_t argument = bench_get32(command + 8);
  uint32_t parameter = bench_get32(command + 12);
  if (memcmp(command, "S3B2", 4) || op < 1 || op > 3 || !argument || !parameter)
    return false;
  if (op == 3) {
    /* Setup once: argument=payload bytes, parameter=number of exchanges. */
    if (argument > BENCH_BLOCK || parameter > BENCH_MAX_EXCHANGES) return false;
    if (!bench_reply(io, op, 0, 0)) return false;
    for (uint32_t i = 0; i < parameter; ++i) {
      if (!io->read(io->context, block, argument) ||
          !io->write(io->context, block, argument)) return false;
    }
    return bench_reply(io, op, (uint64_t)argument * parameter, 0);
  }
  /* Throughput: argument=duration ms, parameter=maximum block bytes. */
  if (argument > BENCH_MAX_DURATION_MS || parameter > BENCH_BLOCK) return false;
  /* Prepare the repeating pattern before READY and the timed GO interval. */
  if (op == 1) {
    for (uint32_t i = 0; i < sizeof(expected); ++i)
      expected[i] = (uint8_t)i;
  }
  if (!bench_reply(io, op, 0, 0)) return false;
  uint8_t go;
  if (!io->read(io->context, &go, 1) || go != 'G') return false;
  uint64_t start = io->now_us(io->context);
  uint64_t count = 0, errors = 0;
  if (op == 1) {
    /* Host streams framed payload until its deadline, then sends length zero.
     * Framing permits arbitrary payload values without an in-band stop byte.
     */
    for (;;) {
      if (!io->read(io->context, block, 4)) return false;
      uint32_t length = bench_get32(block);
      if (!length) break;
      if (length > parameter) return false;
      if (!io->read(io->context, block + 4, length)) return false;
      /* Fixed-size memcpy loads allow any pattern offset without aliasing.
       * Compare four bytes at once, counting unequal bytes in each word.
       */
      const uint8_t *expected_payload = expected + (uint8_t)count;
      uint32_t block_errors = 0;
      uint32_t i = 0;
      for (; i + sizeof(uint32_t) <= length; i += sizeof(uint32_t)) {
        uint32_t received_word;
        uint32_t expected_word;
        memcpy(&received_word, block + 4 + i, sizeof(received_word));
        memcpy(&expected_word, expected_payload + i, sizeof(expected_word));
        uint32_t difference = received_word ^ expected_word;
        if (difference != 0) {
          block_errors += (difference & UINT32_C(0x000000ff)) != 0;
          block_errors += (difference & UINT32_C(0x0000ff00)) != 0;
          block_errors += (difference & UINT32_C(0x00ff0000)) != 0;
          block_errors += (difference & UINT32_C(0xff000000)) != 0;
        }
      }
      /* Check the final one to three bytes individually. */
      for (; i < length; ++i)
        block_errors += block[4 + i] != expected_payload[i];
      errors += block_errors;
      count += length;
    }
  } else {
    while (io->now_us(io->context) - start < (uint64_t)argument * 1000) {
      bench_put(block, parameter, 4);
      for (uint32_t i = 0; i < parameter; ++i)
        block[4 + i] = (uint8_t)(count + i);
      if (!io->write(io->context, block, parameter + 4)) return false;
      count += parameter;
    }
    bench_put(block, 0, 4);
    if (!io->write(io->context, block, 4)) return false;
  }
  return bench_reply(io, op, count, errors);
}
#endif
