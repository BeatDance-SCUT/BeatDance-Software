#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum {
    BD_DISCOVERY_PORT = 5006,
    BD_PROBE_US = 2000000,
    BD_TIMEOUT_US = 6000000,
    BD_PERIOD_US = 20000,
    BD_PROBE_SIZE = sizeof("BEATDANCE_DISCOVER_V1 00000000"),
    BD_REPLY_SIZE = sizeof("BEATDANCE_RECEIVER_V1 00000000"),
    BD_PAYLOAD_SIZE = 256,
};

typedef struct {
    uint32_t ip;
    uint16_t port;
    int64_t deadline;
    int64_t probe_at;
    char expected[BD_REPLY_SIZE];
} bd_lease_t;

typedef struct {
    int16_t ax, ay, az, temperature, gx, gy, gz;
} bd_reading_t;

void bd_names(const uint8_t mac[6], char device[23], char hotspot[17]);
void bd_probe(bd_lease_t *lease, int64_t now, uint32_t nonce, char packet[BD_PROBE_SIZE]);
bool bd_reply(bd_lease_t *lease, int64_t now, uint32_t ip, uint16_t port,
              const char *data, size_t size);
bool bd_expire(bd_lease_t *lease, int64_t now);
int bd_json(char *out, size_t capacity, const char *device, uint8_t imu_id, uint32_t seq,
            uint32_t time_ms, bd_reading_t raw);
