#include "imu.h"
#include "haptic_gpio.h"
#include "network.h"
#include "protocol.h"

#include "esp_log.h"
#include "esp_mac.h"
#include "esp_pm.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "nvs_flash.h"
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>

static const char *tag = "beatdance";
static char device[23];
static char hotspot[17];
static uint8_t imu_id;
static bool imu_ready;
static uint32_t sequence;
static esp_pm_lock_handle_t training_power;

static int open_socket(void)
{
    const int fd = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (fd < 0) {
        return -1;
    }
    const struct sockaddr_in local = {.sin_family = AF_INET};
    const int allow = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &allow, sizeof(allow)) != 0
        || fcntl(fd, F_SETFL, O_NONBLOCK) != 0
        || bind(fd, (const struct sockaddr *)&local, sizeof(local)) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static bool send_packet(int fd, uint32_t ip, uint16_t port, const char *data, size_t size)
{
    const struct sockaddr_in remote = {.sin_family = AF_INET, .sin_port = htons(port),
                                        .sin_addr.s_addr = ip};
    return sendto(fd, data, size, 0, (const struct sockaddr *)&remote, sizeof(remote)) == (int)size;
}

static void receive_replies(int fd, bd_lease_t *lease)
{
    for (unsigned count = 0; count < 4; ++count) {
        char packet[BD_HAPTIC_PACKET + 1];
        struct sockaddr_in remote;
        socklen_t length = sizeof(remote);
        const int size = recvfrom(fd, packet, sizeof(packet), 0, (struct sockaddr *)&remote, &length);
        if (size < 0) {
            break;
        }
        const int64_t now = esp_timer_get_time();
        const uint16_t port = ntohs(remote.sin_port);
        if (!bd_reply(lease, now, remote.sin_addr.s_addr, port, packet, size)
            && lease->port == port && lease->ip == remote.sin_addr.s_addr && now < lease->deadline) {
            bd_motor_receive(packet, size);
        }
    }
}

static bool training_start(void)
{
    ESP_ERROR_CHECK(esp_pm_lock_acquire(training_power));
    if (bd_imu_set_active(true) != ESP_OK) {
        ESP_LOGW(tag, "Cannot wake IMU");
        esp_pm_lock_release(training_power);
        return false;
    }
    if (esp_wifi_set_ps(WIFI_PS_NONE) != ESP_OK) {
        ESP_LOGW(tag, "Cannot set low latency Wi-Fi mode");
    }
    ESP_LOGW(tag, "Streaming 6 axes at 50 Hz");
    return true;
}

static void training_stop(void)
{
    // Retry the sleep write once so a transient I2C error does not leave the IMU running.
    if (bd_imu_set_active(false) != ESP_OK && bd_imu_set_active(false) != ESP_OK) {
        ESP_LOGW(tag, "Cannot put IMU to sleep");
    }
    esp_wifi_set_ps(WIFI_PS_MIN_MODEM);
    ESP_ERROR_CHECK(esp_pm_lock_release(training_power));
    ESP_LOGW(tag, "Stream stopped, IMU idle");
}

static void stream(int fd, uint32_t generation, uint32_t broadcast)
{
    bd_lease_t lease = {0};
    bool sampling = false;
    int64_t next_sample = 0;
    uint32_t sent = 0;
    uint32_t missed = 0;
    uint32_t current = 0;
    while (bd_network_link(&current, &broadcast) && current == generation) {
        const int64_t now = esp_timer_get_time();
        if (bd_expire(&lease, now) && sampling) {
            bd_motor_reset(0);
            training_stop();
            sampling = false;
        }
        if (lease.port && imu_ready && !sampling) {
            sampling = training_start();
            if (sampling) {
                bd_motor_reset(esp_random() | 1);
                next_sample = esp_timer_get_time() + 80000;
            } else {
                lease = (bd_lease_t){.probe_at = now + BD_PROBE_US};
            }
        }
        if (sampling && now >= next_sample) {
            // Skip missed deadlines. Do not burst stale samples after a scheduling delay.
            const uint32_t skipped = (now - next_sample) / BD_PERIOD_US;
            next_sample += ((int64_t)skipped + 1) * BD_PERIOD_US;
            sequence += skipped;
            missed += skipped;
            const uint32_t seq = sequence++;
            bd_reading_t reading;
            if (bd_imu_read(&reading) == ESP_OK) {
                char packet[BD_PAYLOAD_SIZE + 96];
                int length = bd_json(packet, sizeof(packet), device, imu_id, seq,
                                     (uint32_t)(now / 1000), reading);
                length = bd_motor_sample(packet, sizeof(packet), length, seq, now);
                if (length > 0 && length < (int)sizeof(packet)
                    && send_packet(fd, lease.ip, lease.port, packet, length)) {
                    ++sent;
                } else {
                    ++missed;
                }
            } else {
                ++missed;
            }
        }
        if (now >= lease.probe_at) {
            char probe[BD_PROBE_SIZE];
            bd_probe(&lease, now, esp_random(), probe);
            send_packet(fd, lease.port ? lease.ip : broadcast,
                        lease.port ? lease.port : BD_DISCOVERY_PORT, probe, sizeof(probe) - 1);
        }

        int64_t wake = lease.probe_at;
        if (lease.port && lease.deadline < wake) {
            wake = lease.deadline;
        }
        if (sampling && next_sample < wake) {
            wake = next_sample;
        }
        const int64_t remaining = wake - esp_timer_get_time();
        if (remaining > 0) {
            const int64_t milliseconds = (remaining + 999) / 1000;
            struct timeval timeout = {.tv_sec = milliseconds / 1000,
                                      .tv_usec = (milliseconds % 1000) * 1000};
            fd_set read;
            FD_ZERO(&read);
            FD_SET(fd, &read);
            const int ready = select(fd + 1, &read, NULL, NULL, &timeout);
            if (ready > 0) {
                receive_replies(fd, &lease);
            } else if (ready < 0 && errno != EINTR) {
                break;
            }
        }
    }
    if (sampling) {
        bd_motor_reset(0);
        training_stop();
    }
    ESP_LOGW(tag, "Network stream closed: sent=%" PRIu32 ", missed=%" PRIu32, sent, missed);
}

void app_main(void)
{
    bd_motor_init();
    // Refuse to erase an unreadable NVS partition. It can contain legacy Wi-Fi credentials.
    ESP_ERROR_CHECK(nvs_flash_init());
    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_efuse_mac_get_default(mac));
    bd_names(mac, device, hotspot);
    const esp_err_t imu_error = bd_imu_init(&imu_id);
    imu_ready = imu_error == ESP_OK;
    ESP_LOGW(tag, "BeatDance ESP-IDF: %s, IMU WHO_AM_I=0x%02X (%s)", device, imu_id,
             esp_err_to_name(imu_error));

    ESP_ERROR_CHECK(esp_pm_lock_create(ESP_PM_NO_LIGHT_SLEEP, 0, "training", &training_power));
    bd_network_start(hotspot);
    for (;;) {
        bd_wait_for_network();
        uint32_t generation = 0;
        uint32_t broadcast = 0;
        if (!bd_network_link(&generation, &broadcast)) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        const int fd = open_socket();
        if (fd >= 0) {
            stream(fd, generation, broadcast);
            close(fd);
        }
        vTaskDelay(pdMS_TO_TICKS(fd < 0 ? 1000 : 50));
    }
}
