#pragma once

#include "esp_err.h"

// Credentials and radio presets live in wifi_profiles.c, not menuconfig.
esp_err_t wifi_profiles_start(void);
void wifi_profiles_console_start(void);
