/*
 * SPDX-FileCopyrightText: 2026 Espressif Systems (Shanghai) CO LTD
 *
 * SPDX-License-Identifier: Apache-2.0
 */
#include "sdkconfig.h"
#if CONFIG_EXTERNAL_COEX_ENABLE
#include "driver/gpio.h"
#include <stdio.h>
#include <string.h>
#include "esp_system.h"
#include "esp_log.h"
#include "esp_coexist.h"
#include "linenoise/linenoise.h"
#include "argtable3/argtable3.h"
#include "esp_console.h"
#include "ext_coex_cmd.h"
#include "soc/soc.h"

#define TAG "extcoex"
static struct {
    struct arg_int *mode;
    struct arg_int *wire_type;
    struct arg_int *request_pin;
    struct arg_int *priority_pin;
    struct arg_int *grant_pin;
    struct arg_int *tx_line_pin;
    struct arg_lit *disable;
    struct arg_end *end;
} ext_coex_args;

static void reset_ext_coex_pins(external_coex_wire_t wire_type, const esp_external_coex_gpio_set_t *gpio_pin)
{
    switch (wire_type) {
    case EXTERN_COEX_WIRE_4:
        gpio_reset_pin(gpio_pin->tx_line);
        __attribute__((fallthrough));
    case EXTERN_COEX_WIRE_3:
        gpio_reset_pin(gpio_pin->priority);
        __attribute__((fallthrough));
    case EXTERN_COEX_WIRE_2:
        gpio_reset_pin(gpio_pin->grant);
        __attribute__((fallthrough));
    case EXTERN_COEX_WIRE_1:
        gpio_reset_pin(gpio_pin->request);
        break;
    default:
        break;
    }
}

static int process_ext_coex_config(int argc, char **argv)
{
    int nerrors = arg_parse(argc, argv, (void **) &ext_coex_args);
    if (nerrors != 0) {
        arg_print_errors(stderr, ext_coex_args.end, argv[0]);
        return 1;
    }
    static esp_external_coex_gpio_set_t gpio_pin = {0};
    static external_coex_wire_t wire_type = EXTERN_COEX_WIRE_1;
    esp_extern_coex_work_mode_t mode = EXTERNAL_COEX_UNKNOWN_ROLE;

    if (ext_coex_args.disable->count) {
        ESP_LOGI(TAG, "External coexist disabled");
        ESP_ERROR_CHECK(esp_disable_extern_coex_gpio_pin());
        reset_ext_coex_pins(wire_type, &gpio_pin);

        // TODO: Once IDF supports retrieving the current coexistence parameters,
        // call the API to get the parameters (operating mode, active level type)
        // and configure the corresponding IO outputs to prevent them from affecting
        // the peer device after coexistence is disabled.

        return 0;
    }
    if (ext_coex_args.mode->count) {
        mode = ext_coex_args.mode->ival[0];
    } else {
        ESP_LOGE(TAG, "no valid arguments: mode");
        return 1;
    }

    if (ext_coex_args.wire_type->count) {
        wire_type = ext_coex_args.wire_type->ival[0];
    } else {
        ESP_LOGE(TAG, "no valid arguments: wire_type");
        return 1;
    }

    if (ext_coex_args.request_pin->count) {
        gpio_pin.request = ext_coex_args.request_pin->ival[0];
    } else {
        ESP_LOGE(TAG, "no valid arguments: request_pin");
        return 1;
    }

    if (ext_coex_args.grant_pin->count) {
        gpio_pin.grant = ext_coex_args.grant_pin->ival[0];
    } else if (wire_type > EXTERN_COEX_WIRE_1) {
        ESP_LOGE(TAG, "no valid arguments for wire mode: %d: grant_pin", wire_type);
        return 1;
    }

    if (ext_coex_args.priority_pin->count) {
        gpio_pin.priority = ext_coex_args.priority_pin->ival[0];
    } else if (wire_type > EXTERN_COEX_WIRE_2) {
        ESP_LOGE(TAG, "no valid arguments for wire mode: %d: priority_pin", wire_type);
        return 1;
    }

    if (ext_coex_args.tx_line_pin->count) {
        gpio_pin.tx_line = ext_coex_args.tx_line_pin->ival[0];
    } else if (wire_type > EXTERN_COEX_WIRE_3) {
        ESP_LOGE(TAG, "no valid arguments for wire mode: %d: tx_line_pin", wire_type);
        return 1;
    }

    esp_external_coex_set_work_mode(mode);
    ESP_ERROR_CHECK(esp_enable_extern_coex_gpio_pin(wire_type, gpio_pin));

    return 0;
}

void register_cmd_extcoex(void)
{
    ext_coex_args.mode =
        arg_int0("m", "mode", "<mode>", "set the ext coex work mode (0: EXTERNAL_COEX_LEADER_ROLE; 1: EXTERNAL_COEX_FOLLOWER_ROLE;)");
    ext_coex_args.wire_type =
        arg_int0("w", "wire", "<wire_type>", "set the ext coex wire type (0: 1-wire, 1: 2-wires, 2: 3-wires, 3: 4-wires)");
    ext_coex_args.request_pin =
        arg_int0("r", "request_pin", "<request_pin>", "set the ext coex request pin");
    ext_coex_args.priority_pin =
        arg_int0("p", "priority_pin", "<priority_pin>", "set the ext coex priority pin");
    ext_coex_args.grant_pin =
        arg_int0("g", "grant_pin", "<grant_pin>", "set the ext coex grant pin");
    ext_coex_args.tx_line_pin =
        arg_int0("t", "tx_line_pin", "<tx_line_pin>", "set the ext coex tx line pin");
    ext_coex_args.disable =
        arg_lit0("d", "disable", "disable ext coexist");
    ext_coex_args.end = arg_end(2);

    const esp_console_cmd_t cmd = {
        .command = "extcoex",
        .help = "configure the pending address table",
        .hint = NULL,
        .func = &process_ext_coex_config,
        .argtable = &ext_coex_args
    };
    ESP_ERROR_CHECK(esp_console_cmd_register(&cmd));
}
#endif
