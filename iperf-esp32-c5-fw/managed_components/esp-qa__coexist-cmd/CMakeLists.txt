set(srcs "")
set(priv_requires console esp_coex esp_driver_gpio)

if(CONFIG_ESP_COEX_EXTERNAL_COEXIST_ENABLE)
    list(APPEND srcs "src/ext_coex_cmd.c")
endif()

idf_component_register(SRCS "${srcs}"
                    INCLUDE_DIRS "include"
                    PRIV_REQUIRES ${priv_requires})

if(CMAKE_CXX_COMPILER_VERSION VERSION_GREATER 11.0 AND srcs)
    target_compile_options(${COMPONENT_LIB} PRIVATE "-Wno-format")
endif()
