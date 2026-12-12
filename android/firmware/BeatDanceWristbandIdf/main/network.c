#include "network.h"
#include "provision.h"

#include "driver/gpio.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_pm.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

enum {
    NET_READY = 1,
    STARTED = 1,
    LOST = 2,
    BUTTON = 4,
    SAVED = 8,
    JOIN_US = 12000000,
    RETRY_US = 1000000,
    MAX_RETRY_US = 30000000,
    BOOT_US = 1500000,
    SLEEP_BUTTON_CHECK_US = 250000,
    PORTAL_US = 180000000,
    CLOSE_PORTAL_US = 1600000,
};

static const char *tag = "beatdance_net";
static const char *hotspot_name;
static esp_netif_t *station;
static EventGroupHandle_t link;
static atomic_uint generation;
static TaskHandle_t worker;

static void link_down(void)
{
    xEventGroupClearBits(link, NET_READY);
    atomic_fetch_add(&generation, 1);
}

static void event(void *ctx, esp_event_base_t base, int32_t id, void *data)
{
    (void)ctx;
    (void)data;
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xTaskNotify(worker, STARTED, eSetBits);
    } else if ((base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)
               || (base == IP_EVENT && id == IP_EVENT_STA_LOST_IP)) {
        link_down();
        xTaskNotify(worker, LOST, eSetBits);
    }
}

static void button_edge(void *ctx)
{
    (void)ctx;
    BaseType_t wake = pdFALSE;
    xTaskNotifyFromISR(worker, BUTTON, eSetBits, &wake);
    if (wake) {
        portYIELD_FROM_ISR();
    }
}

static void saved(void)
{
    xTaskNotify(worker, SAVED, eSetBits);
}

static esp_err_t open_portal(void)
{
    wifi_config_t config = {.ap = {.channel = 1, .max_connection = 2, .authmode = WIFI_AUTH_WPA2_PSK}};
    memcpy(config.ap.ssid, hotspot_name, strlen(hotspot_name));
    config.ap.ssid_len = strlen(hotspot_name);
    memcpy(config.ap.password, BD_PAIR_PASSWORD, sizeof(BD_PAIR_PASSWORD));
    esp_err_t err = esp_wifi_set_mode(WIFI_MODE_AP);
    if (err == ESP_OK) {
        err = esp_wifi_set_config(WIFI_IF_AP, &config);
    }
    if (err == ESP_OK) {
        err = esp_wifi_start();
    }
    if (err == ESP_OK) {
        err = bd_portal_open(saved);
    }
    if (err == ESP_OK) {
        ESP_LOGW(tag, "Pairing hotspot %s / %s", hotspot_name, BD_PAIR_PASSWORD);
    } else {
        esp_wifi_stop();
    }
    return err;
}

static bool next_profile(unsigned *slot, bd_profile_t *profile)
{
    for (unsigned i = 0; i < BD_NETWORK_SLOTS; ++i) {
        const unsigned candidate = *slot;
        *slot = (*slot + 1) % BD_NETWORK_SLOTS;
        if (bd_load_profile(candidate, profile)) {
            return true;
        }
    }
    return false;
}

static esp_err_t join(const bd_profile_t *profile, bool *started)
{
    wifi_config_t config = {0};
    memcpy(config.sta.ssid, profile->ssid, strlen(profile->ssid));
    memcpy(config.sta.password, profile->password, strlen(profile->password));
    config.sta.threshold.authmode = profile->password[0] ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    config.sta.scan_method = WIFI_FAST_SCAN;
    esp_err_t err = ESP_OK;
    if (!*started) {
        err = esp_wifi_set_mode(WIFI_MODE_STA);
    }
    if (err == ESP_OK) {
        err = esp_wifi_set_config(WIFI_IF_STA, &config);
    }
    if (err == ESP_OK && !*started) {
        err = esp_wifi_start();
        *started = err == ESP_OK;
    }
    if (err == ESP_OK) {
        esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
        err = esp_wifi_connect();
    }
    return err;
}

static void manage(void *ctx)
{
    (void)ctx;
    const gpio_config_t button = {.pin_bit_mask = 1ULL << GPIO_NUM_0,
                                  .mode = GPIO_MODE_INPUT,
                                  .pull_up_en = GPIO_PULLUP_ENABLE,
                                  .intr_type = GPIO_INTR_ANYEDGE};
    ESP_ERROR_CHECK(gpio_config(&button));
    ESP_ERROR_CHECK(gpio_install_isr_service(0));
    ESP_ERROR_CHECK(gpio_isr_handler_add(GPIO_NUM_0, button_edge, NULL));
    esp_pm_config_t power = {.max_freq_mhz = 80, .min_freq_mhz = 40};
#if CONFIG_BEATDANCE_IDLE_LIGHT_SLEEP
    power.light_sleep_enable = gpio_wakeup_enable(GPIO_NUM_0, GPIO_INTR_LOW_LEVEL) == ESP_OK
        && esp_sleep_enable_gpio_wakeup() == ESP_OK;
    if (!power.light_sleep_enable) {
        ESP_LOGW(tag, "BOOT wake unavailable, keeping CPU light sleep off");
    }
#endif
    ESP_ERROR_CHECK(esp_pm_configure(&power));

    unsigned slot = (bd_next_slot() + BD_NETWORK_SLOTS - 1) % BD_NETWORK_SLOTS;
    bd_profile_t profile;
    bool pair = !next_profile(&slot, &profile);
    slot = (bd_next_slot() + BD_NETWORK_SLOTS - 1) % BD_NETWORK_SLOTS;
    bool portal = false;
    bool started = false;
    bool joining = false;
    bool handled_press = false;
    int retry = RETRY_US;
    int64_t held_since = 0;
    int64_t action_at = esp_timer_get_time();
    uint32_t events = 0;

    for (;;) {
        const int64_t now = esp_timer_get_time();
        if (gpio_get_level(GPIO_NUM_0)) {
            held_since = 0;
            handled_press = false;
        } else if (!held_since) {
            held_since = now;
        } else if (!handled_press && now - held_since >= BOOT_US) {
            handled_press = true;
            pair = !portal;
        }

        if (pair) {
            pair = false;
            link_down();
            if (started) {
                esp_wifi_stop();
            }
            started = joining = false;
            portal = open_portal() == ESP_OK;
            action_at = now + (portal ? PORTAL_US : RETRY_US);
            events = 0;
        } else if (portal) {
            if (events & SAVED) {
                action_at = now + CLOSE_PORTAL_US;
            }
            if (now >= action_at) {
                bd_portal_close();
                esp_wifi_stop();
                portal = false;
                slot = (bd_next_slot() + BD_NETWORK_SLOTS - 1) % BD_NETWORK_SLOTS;
                retry = RETRY_US;
                action_at = now;
            }
        } else {
            wifi_ap_record_t ap;
            if ((events & STARTED) && started && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
                joining = false;
                retry = RETRY_US;
                action_at = INT64_MAX;
                xEventGroupSetBits(link, NET_READY);
                ESP_LOGW(tag, "Station connected, discovery ready");
            } else if ((events & LOST) && started && (joining || action_at == INT64_MAX)) {
                link_down();
                joining = false;
                action_at = now + retry;
            }

            if (now >= action_at) {
                if (joining) {
                    esp_wifi_disconnect();
                    joining = false;
                    action_at = now + retry;
                } else if (next_profile(&slot, &profile)) {
                    joining = join(&profile, &started) == ESP_OK;
                    action_at = now + (joining ? JOIN_US : retry);
                    retry = retry < MAX_RETRY_US / 2 ? retry * 2 : MAX_RETRY_US;
                } else {
                    // An unconfigured band keeps its radio off after the portal expires.
                    if (started) {
                        esp_wifi_stop();
                        started = false;
                    }
                    action_at = INT64_MAX;
                }
            }
        }

        int64_t wake_at = action_at;
        if (held_since && !handled_press && held_since + BOOT_US < wake_at) {
            wake_at = held_since + BOOT_US;
        }
        // A GPIO wake can resume the CPU without delivering an edge interrupt to this task.
        if (power.light_sleep_enable && now + SLEEP_BUTTON_CHECK_US < wake_at) {
            wake_at = now + SLEEP_BUTTON_CHECK_US;
        }
        const int64_t remaining = wake_at == INT64_MAX ? INT64_MAX : wake_at - esp_timer_get_time();
        const TickType_t wait = remaining == INT64_MAX ? portMAX_DELAY
            : remaining > 0 ? pdMS_TO_TICKS((remaining + 999) / 1000) : 0;
        events = 0;
        xTaskNotifyWait(0, UINT32_MAX, &events, wait);
    }
}

void bd_network_start(const char *hotspot)
{
    hotspot_name = hotspot;
    link = xEventGroupCreate();
    configASSERT(link);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    station = esp_netif_create_default_wifi_sta();
    esp_netif_t *ap = esp_netif_create_default_wifi_ap();
    configASSERT(station && ap);
    const wifi_init_config_t config = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&config));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, ESP_EVENT_ANY_ID, event, NULL));
    if (xTaskCreate(manage, "network", 4096, NULL, 5, &worker) != pdPASS) {
        abort();
    }
}

void bd_wait_for_network(void)
{
    xEventGroupWaitBits(link, NET_READY, pdFALSE, pdTRUE, portMAX_DELAY);
}

bool bd_network_link(uint32_t *current, uint32_t *broadcast)
{
    *current = atomic_load(&generation);
    if (!(xEventGroupGetBits(link) & NET_READY)) {
        return false;
    }
    esp_netif_ip_info_t info;
    if (esp_netif_get_ip_info(station, &info) != ESP_OK || !info.ip.addr
        || *current != atomic_load(&generation)) {
        return false;
    }
    *broadcast = info.ip.addr | ~info.netmask.addr;
    return true;
}
