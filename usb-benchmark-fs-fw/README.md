# ESP32-S3 CDC benchmark firmware

Implements S3B2 over native USB-OTG CDC. Update the host and firmware together.
See the [measurement guide](../usb-benchmark-sw/README.md) for wiring and protocol.

## Manual receive configuration

`BENCH_CDC_RX_MULTI_PACKET` is a CMake cache option. ON enables TinyUSB
`CFG_TUD_CDC_RX_NEED_ZLP=1` for throughput; OFF sets it to 0 for payload-only RTT.
The default is ON. This is a build selection, not a runtime host command.

From an ESP-IDF 6.1 terminal in this directory, build and flash throughput firmware:

```bash
idf.py -B build-cdc -D SDKCONFIG=sdkconfig.cdc -D BENCH_CDC_RX_MULTI_PACKET=ON build
idf.py -B build-cdc -D SDKCONFIG=sdkconfig.cdc -p COM15 flash
```

For RTT, manually rebuild and flash with single-packet reception:

```bash
idf.py -B build-cdc -D SDKCONFIG=sdkconfig.cdc -D BENCH_CDC_RX_MULTI_PACKET=OFF build
idf.py -B build-cdc -D SDKCONFIG=sdkconfig.cdc -p COM15 flash
```

Activate the ESP-IDF environment in MinGW Bash before running these commands.
Switch back to ON and rebuild/reflash before the next throughput measurement.
Do not edit managed TinyUSB sources to select the mode. This receive option is
independent of TinyUSB's automatic transmit ZLP handling, which is retained.

Replace COM5 with the programming port. The application enumerates a separate
native CDC port; close serial monitors on that benchmark port. UART0 prints
`S3B2 CDC benchmark ready`. Firmware is not flashed automatically by the host.

The optional pytest boot test requires pytest-embedded-idf and a UART-connected
board. Host and native protocol tests are in `../usb-benchmark-sw/`.
