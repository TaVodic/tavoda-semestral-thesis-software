# STM32H5E5 USB HS benchmark

USBX CDC ACM implements S3B2, using the same protocol engine as the ESP32
firmware. Update the host and firmware together. The host labels results with
`--speed HS`; this argument does not configure or verify the negotiated speed.

Build in MinGW Bash with the ARM GNU toolchain, CMake, and Ninja on PATH:

```bash
cmake --preset Release -DBENCH_USB_CDC_SHORT_PACKETS=OFF
cmake --build --preset Release
```

Flash `build/Release/stm32-usb-hs.elf` with your ST-LINK workflow. Use Release
for performance measurements; Debug changes CPU overhead substantially. Close
other programs using the application CDC port before running the benchmark.
The current application's CDC port is COM18; COM21 is the ST-LINK virtual UART.

## Windows CDC receive compatibility

### USB DMA experiment

`MX_USB_OTG_HS_PCD_Init()` currently enables the OTG HS internal DMA for
both receive and transmit. This is a temporary throughput experiment; no
receive sizes, packet policy, or integrity-check settings are changed by it.
USBX CDC zero-copy is disabled, so the controller uses USBX's allocated,
aligned endpoint buffers rather than application staging buffers. The
firmware enables instruction cache only; no data-cache maintenance is needed
for this configuration.

Rebuild and reflash before comparing against the DMA-disabled baseline. Keep
the same Release build, host settings, integrity-check setting, and packet
policy for both measurements. Hardware performance and correctness with DMA
still need validation. CubeMX regeneration can overwrite this initialization
line; retain `hpcd_USB_OTG_HS.Init.dma_enable = ENABLE` before `HAL_PCD_Init()`.

`BENCH_USB_CDC_SHORT_PACKETS` defaults to OFF, using the original full-packet
write path. When enabled, the STM32 limits each synchronous USBX write to one
byte less than the active bulk endpoint's maximum packet size:
511 bytes for HS. Each write therefore ends with a short USB data packet.
Protocol records can span multiple writes; their headers, payload pattern,
byte counts, and integrity checks are unchanged. Automatic USBX ZLP handling
remains enabled for builds that allow packet-aligned writes.

This is a compatibility workaround for data loss reproduced on the test PC's
Windows USB serial path. It reduces throughput and must be documented as part
of the implementation when discussing results in the thesis. Results describe
this CDC implementation, host driver, and packet policy; they do not establish
the maximum capacity of the HS USB bus.

The failed five-second diagnostic `hs_usb_trace_v2_benchmark.json` reported
64,952,880 payload bytes sent and 64,875,664 received. The STM32-only USBPcap
trace contained every expected wire byte, with a continuous valid pattern.
Windows marked requests containing exactly 77,824 wire bytes as
`USBD_STATUS_CANCELED`; those bytes were absent from Python's input. The capture
including cancelled requests contained 65,464,372 bytes; successful requests
contained 65,386,548 bytes, exactly matching the host's received stream. This
locates the observed loss between the captured USB completions and the serial
application; it does not identify a specific defect inside the closed driver.
The associated capture and analysis are in the host repository's ignored
`results/hs_usb_trace_v2*` diagnostic files.

Larger Windows receive queues, different serial read timeouts, background
reads, USB DMA, split frame writes, and stream coalescing did not eliminate the
failure in the diagnostic trials. They are not enabled by this workaround.
No frame resynchronization or ignored integrity errors are used.

Release validation with the workaround ON on 2026-11-29 completed
`--test all --repeat 3`: three
30-second runs per throughput direction, followed by one RTT session with
100 warm-ups and 3000 measured 64-byte exchanges. All counts and payload checks
passed. The mean upload rate was 52.84 Mbit/s and download rate 70.82 Mbit/s;
median RTT was 0.211 ms, p95 0.479 ms, and p99 0.618 ms. These were development
validation runs with other tools active, not controlled final thesis runs.
The complete report is `results/hs_short_packets_full_validation.json` in the
host directory. `hs_short_packets_validation_environment.json` records the
flashed ELF hash and build settings. A finite validation run cannot establish
that the Windows workaround covers every host/controller/driver configuration.
The final image also passed three five-second downloads with 508-byte payloads,
both transfer directions with 511- and 512-byte payloads, and 100 measured echo
exchanges each at 512 and 4096 bytes. These checks include frames whose lengths
do not align to the repeating pattern, as well as packet-aligned echo requests.

To opt into the short-packet workaround:

```bash
cmake --preset Release -DBENCH_USB_CDC_SHORT_PACKETS=ON
cmake --build --preset Release
```

Reflash after changing the option. CMake retains values in existing build caches;
use an explicit `-DBENCH_USB_CDC_SHORT_PACKETS=OFF` to disable a previously enabled
workaround. Successful runs and intermittent framing/count failures have both
been observed with the OFF build; retain the build setting with every measurement. Do not
combine measurements from the two packet policies as repetitions of one setup.

The vendored HAL also contains ST's ZLP enable-sequence workaround from
[ES0639, OTG_HS](https://www.st.com/content/st_com/en/technical-documents/es0639-stm32h5exxx5fxxx-device-errata-stmicroelectronics_asset/chunk-006-topic-function-es-otg-fs.html)
in `Drivers/STM32H5xx_HAL_Driver/Src/stm32h5xx_ll_usb.c`. That documented silicon
workaround alone did not resolve the observed Windows receive loss. Preserve
it when updating or regenerating vendor drivers; it is outside CubeMX user-code
sections.

## Measurement and protocol

See the [host measurement guide](../usb-benchmark-sw/README.md) for timed
throughput, RTT, and plotting commands. From the host directory:

```bash
./.venv/Scripts/usb-bench.exe --port COM18 --speed HS --test all --repeat 3
```

`--repeat` applies only to throughput. The default combined test performs three
pairs of 30-second transfers, then one 64-byte RTT session. Run small, aligned,
and nonaligned payload checks as well as the full test before selecting thesis
results. Both directions and RTT must pass count and pattern checks.

The ESP32 `BENCH_CDC_RX_MULTI_PACKET` option does not apply to USBX. STM32 reads
through a 512-byte staging buffer and retains surplus bytes for the next
protocol read, so throughput and RTT use the same STM32 image.

HAL's millisecond clock controls download duration; the host measures the
actual GO-to-DONE elapsed interval with a monotonic high-resolution clock.
Upload duration is controlled by the host. No synchronization of device and
host clocks is needed. Reset and reopen the board after an aborted session.

`USBX/App/benchmark_protocol.h` and `../firmware/main/benchmark_protocol.h` are
identical copies so both firmware repositories remain independently buildable.
Native C tests compile both at `-O0` and `-O3` and check wire compatibility;
physical tests are required for USB driver and packet-boundary behavior.
