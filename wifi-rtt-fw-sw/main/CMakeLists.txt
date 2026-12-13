idf_component_register(SRCS "tcp_server.c" "wifi_profiles.c"
                    INCLUDE_DIRS "."
                    PRIV_REQUIRES esp_wifi esp_netif esp_event esp_system nvs_flash console lwip freertos)
