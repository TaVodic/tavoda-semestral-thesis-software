# The following lines of boilerplate have to be in your project's
# CMakeLists in this exact order for cmake to work correctly
cmake_minimum_required(VERSION 3.22)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
# "Trim" the build. Include the minimal set of components, main, and anything it depends on.
idf_build_set_property(MINIMAL_BUILD ON)
project(s3_usb_benchmark)

# Manual build selection: ON for throughput, OFF for payload-only RTT.
# Rebuild and reflash after changing this cache option. The host cannot switch it.
option(BENCH_CDC_RX_MULTI_PACKET "Use multi-packet CDC reception (throughput)" ON)
idf_component_get_property(tinyusb_lib espressif__tinyusb COMPONENT_LIB)
target_compile_definitions(${tinyusb_lib} PRIVATE
    CFG_TUD_CDC_RX_NEED_ZLP=$<BOOL:${BENCH_CDC_RX_MULTI_PACKET}>)
