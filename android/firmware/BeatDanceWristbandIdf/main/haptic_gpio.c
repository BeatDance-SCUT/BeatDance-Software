#include "haptic_gpio.h"
#include "driver/gpio.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

enum { MOTOR_GPIO = GPIO_NUM_5, REFERENCE_COUNT = 64 };

static struct {
    uint32_t seq;
    int64_t stamp;
} references[REFERENCE_COUNT];
static uint32_t token;
static bd_haptic_t motor;
static esp_timer_handle_t timer;
static SemaphoreHandle_t lock;

static void update(int64_t now)
{
    int64_t wake;
    do {
        wake = bd_haptic_update(&motor, now);
    } while (wake == now);
    gpio_set_level(MOTOR_GPIO, motor.active);
    esp_timer_stop(timer);
    if (wake != INT64_MAX) {
        const int64_t delay = wake - esp_timer_get_time();
        ESP_ERROR_CHECK(esp_timer_start_once(timer, delay > 0 ? delay : 1));
    }
}

static void timer_callback(void *unused)
{
    (void)unused;
    xSemaphoreTake(lock, portMAX_DELAY);
    update(esp_timer_get_time());
    xSemaphoreGive(lock);
}

void bd_motor_init(void)
{
    ESP_ERROR_CHECK(gpio_set_level(MOTOR_GPIO, 0));
    const gpio_config_t config = {.pin_bit_mask = UINT64_C(1) << MOTOR_GPIO,
                                 .mode = GPIO_MODE_OUTPUT, .pull_down_en = GPIO_PULLDOWN_ENABLE};
    ESP_ERROR_CHECK(gpio_config(&config));
    lock = xSemaphoreCreateMutex();
    configASSERT(lock);
    const esp_timer_create_args_t args = {.callback = timer_callback, .name = "beat_motor"};
    ESP_ERROR_CHECK(esp_timer_create(&args, &timer));
}

void bd_motor_reset(uint32_t new_token)
{
    xSemaphoreTake(lock, portMAX_DELAY);
    token = new_token;
    memset(references, 0, sizeof(references));
    motor = (bd_haptic_t){0};
    update(esp_timer_get_time());
    xSemaphoreGive(lock);
}

void bd_motor_receive(const void *data, size_t size)
{
    bd_haptic_command_t command;
    if (!bd_haptic_decode(data, size, &command) || !token || command.token != token) {
        return;
    }
    const unsigned index = command.reference % REFERENCE_COUNT;
    const int64_t reference = references[index].seq == command.reference && references[index].stamp
                              ? references[index].stamp : -1;
    xSemaphoreTake(lock, portMAX_DELAY);
    const int64_t now = esp_timer_get_time();
    if (bd_haptic_apply(&motor, command, reference, now)) {
        update(now);
    }
    xSemaphoreGive(lock);
}

int bd_motor_sample(char *packet, size_t size, int length, uint32_t seq, int64_t now)
{
    if (length <= 0 || (size_t)length >= size) {
        return length;
    }
    const unsigned index = seq % REFERENCE_COUNT;
    references[index].seq = seq;
    references[index].stamp = now;
    xSemaphoreTake(lock, portMAX_DELAY);
    const uint32_t epoch = motor.epoch, beat = motor.beat;
    const uint32_t started = motor.started / 1000;
    const bool active = motor.active;
    const uint32_t ended = active ? 0 : motor.ended / 1000;
    xSemaphoreGive(lock);
    const int extra = snprintf(packet + length - 1, size - length + 1,
        ",\"haptic\":[%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%d]}",
        token, epoch, beat, started, ended, active);
    return extra < 0 ? extra : length - 1 + extra;
}
