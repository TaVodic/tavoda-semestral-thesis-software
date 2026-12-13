#include "wifi_profiles.h"

#include <stdio.h>
#include <string.h>
#include "esp_console.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"

#define AP_SSID "IDAC-RTT"
#define AP_PASSWORD "idac-rtt-test"
#define AP_COUNTRY "SK"  // Set to the country where the tests are performed.
#define DEFAULT_PROFILE "2.4G_n_20"

typedef struct {
    const char *label;
    wifi_band_mode_t band;
    uint8_t protocols;
    wifi_bandwidth_t bandwidth;
    uint8_t channel;
    wifi_second_chan_t secondary;
    bool supported;
} profile_t;

#define N_24 (WIFI_PROTOCOL_11B | WIFI_PROTOCOL_11G | WIFI_PROTOCOL_11N)
#define N_5 (WIFI_PROTOCOL_11A | WIFI_PROTOCOL_11N)
static const profile_t profiles[] = {
    {"5G_n_20", WIFI_BAND_MODE_5G_ONLY, N_5, WIFI_BW20, 36, WIFI_SECOND_CHAN_NONE, true},
    {"5G_n_40", WIFI_BAND_MODE_5G_ONLY, N_5, WIFI_BW40, 36, WIFI_SECOND_CHAN_ABOVE, true},
    {"5G_ax_20", WIFI_BAND_MODE_5G_ONLY, N_5 | WIFI_PROTOCOL_11AC | WIFI_PROTOCOL_11AX,
        WIFI_BW20, 36, WIFI_SECOND_CHAN_NONE, true},
    {"2.4G_n_20", WIFI_BAND_MODE_2G_ONLY, N_24, WIFI_BW20, 1, WIFI_SECOND_CHAN_NONE, true},
    {"2.4G_n_40", WIFI_BAND_MODE_2G_ONLY, N_24, WIFI_BW40, 1, WIFI_SECOND_CHAN_ABOVE, true},
    {"2.4G_ax_20", WIFI_BAND_MODE_2G_ONLY, N_24 | WIFI_PROTOCOL_11AX,
        WIFI_BW20, 1, WIFI_SECOND_CHAN_NONE, true},
};

static const char *TAG = "wifi_profiles";
static const profile_t *active;
static bool ready;

static const profile_t *find_profile(const char *label)
{
    for (size_t i = 0; i < sizeof(profiles) / sizeof(profiles[0]); ++i) {
        if (strcmp(profiles[i].label, label) == 0) {
            return &profiles[i];
        }
    }
    return NULL;
}

static int wifi_command(int argc, char **argv)
{
    if (argc != 2) {
        printf("Usage: wifi <label|list|status>\n");
        return 1;
    }
    if (strcmp(argv[1], "list") == 0) {
        for (size_t i = 0; i < sizeof(profiles) / sizeof(profiles[0]); ++i) {
            printf("%s%s\n", profiles[i].label,
                   profiles[i].supported ? "" : " UNSUPPORTED: ax requires 20 MHz");
        }
        return 0;
    }
    if (strcmp(argv[1], "status") == 0) {
        printf("Profile: %s; AP %s\n", active ? active->label : "none", ready ? "ready" : "not ready");
        return 0;
    }
    const profile_t *selected = find_profile(argv[1]);
    if (!selected || !selected->supported) {
        printf("Rejected: %s. Use wifi list; ax at 40 MHz is unsupported.\n", argv[1]);
        return 1;
    }
    nvs_handle_t handle;
    esp_err_t err = nvs_open("rtt_profiles", NVS_READWRITE, &handle);
    if (err == ESP_OK) {
        err = nvs_set_str(handle, "label", selected->label);
        if (err == ESP_OK) {
            err = nvs_commit(handle);
        }
        nvs_close(handle);
    }
    if (err != ESP_OK) {
        printf("Could not save profile: %s\n", esp_err_to_name(err));
        return 1;
    }
    printf("Saved %s. Restarting; reconnect to %s before RTT.\n", selected->label, AP_SSID);
    fflush(stdout);
    vTaskDelay(pdMS_TO_TICKS(300));
    esp_restart();
    return 0;
}

void wifi_profiles_console_start(void)
{
    esp_console_repl_t *repl;
    esp_console_repl_config_t config = ESP_CONSOLE_REPL_CONFIG_DEFAULT();
    config.prompt = "rtt>";
    config.max_cmdline_length = 80;
    const esp_console_cmd_t command = {
        .command = "wifi",
        .help = "wifi <label|list|status>: save a hardcoded AP profile and restart",
        .func = wifi_command,
    };
    ESP_ERROR_CHECK(esp_console_register_help_command());
    ESP_ERROR_CHECK(esp_console_cmd_register(&command));
    ESP_ERROR_CHECK(esp_console_new_repl_stdio(&config, &repl));
    ESP_ERROR_CHECK(esp_console_start_repl(repl));
}

esp_err_t wifi_profiles_start(void)
{
    char label[32] = DEFAULT_PROFILE;
    nvs_handle_t handle;
    esp_err_t err = nvs_open("rtt_profiles", NVS_READONLY, &handle);
    if (err == ESP_OK) {
        size_t size = sizeof(label);
        err = nvs_get_str(handle, "label", label, &size);
        nvs_close(handle);
        if (err != ESP_OK) {
            strcpy(label, DEFAULT_PROFILE);
        }
    } else if (err != ESP_ERR_NVS_NOT_FOUND) {
        return err;
    }
    active = find_profile(label);
    if (!active || !active->supported) {
        ESP_LOGW(TAG, "Invalid saved profile; using %s", DEFAULT_PROFILE);
        active = find_profile(DEFAULT_PROFILE);
    }
    esp_netif_t *netif = esp_netif_create_default_wifi_ap();
    if (!netif) {
        return ESP_ERR_NO_MEM;
    }
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
#define CHECK(call) do { err = (call); if (err != ESP_OK) { \
    ESP_LOGE(TAG, "%s: %s", #call, esp_err_to_name(err)); return err; } } while (0)
    CHECK(esp_wifi_init(&init));
    CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    CHECK(esp_wifi_set_country_code(AP_COUNTRY, false));
    CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    wifi_config_t config = { .ap = {
        .ssid = "IDAC-RTT-setup",
        .password = AP_PASSWORD,
        .ssid_len = sizeof("IDAC-RTT-setup") - 1,
        .channel = 1,
        .ssid_hidden = 1,
        .authmode = WIFI_AUTH_WPA2_PSK,
        .pairwise_cipher = WIFI_CIPHER_TYPE_CCMP,
        .max_connection = 1,
    }};
    // Band-mode selection requires a started driver. Keep the bootstrap AP
    // hidden with a distinct SSID so the notebook cannot automatically rejoin
    // the test network before the band and protocol changes are finished.
    CHECK(esp_wifi_set_config(WIFI_IF_AP, &config));
    CHECK(esp_wifi_start());
    CHECK(esp_wifi_set_band_mode(active->band));
    CHECK(esp_wifi_set_protocol(WIFI_IF_AP, active->protocols));
    CHECK(esp_wifi_set_bandwidth(WIFI_IF_AP, active->bandwidth));
    config.ap.channel = active->channel;
    CHECK(esp_wifi_set_config(WIFI_IF_AP, &config));
    CHECK(esp_wifi_set_channel(active->channel, active->secondary));
    memset(config.ap.ssid, 0, sizeof(config.ap.ssid));
    memcpy(config.ap.ssid, AP_SSID, sizeof(AP_SSID) - 1);
    config.ap.ssid_len = sizeof(AP_SSID) - 1;
    config.ap.ssid_hidden = 0;
    CHECK(esp_wifi_set_config(WIFI_IF_AP, &config));
    CHECK(esp_wifi_set_channel(active->channel, active->secondary));

    wifi_band_mode_t band;
    wifi_bandwidth_t bandwidth;
    uint8_t protocols, primary;
    wifi_second_chan_t secondary;
    CHECK(esp_wifi_get_band_mode(&band));
    CHECK(esp_wifi_get_protocol(WIFI_IF_AP, &protocols));
    CHECK(esp_wifi_get_bandwidth(WIFI_IF_AP, &bandwidth));
    CHECK(esp_wifi_get_channel(&primary, &secondary));
    if (band != active->band || bandwidth != active->bandwidth || protocols != active->protocols ||
        primary != active->channel || secondary != active->secondary) {
        ESP_LOGE(TAG, "Driver settings differ from requested profile; RTT server disabled");
        return ESP_FAIL;
    }
    esp_netif_ip_info_t ip;
    CHECK(esp_netif_get_ip_info(netif, &ip));
    ready = true;
    ESP_LOGI(TAG, "AP READY profile=%s SSID=%s IP=" IPSTR " channel=%u secondary=%d protocols=0x%02x width=%u MHz",
             active->label, AP_SSID, IP2STR(&ip.ip), primary, secondary, protocols,
             bandwidth == WIFI_BW40 ? 40 : 20);
    return ESP_OK;
#undef CHECK
}
