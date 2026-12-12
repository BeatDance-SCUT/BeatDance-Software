#include "protocol.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

void bd_names(const uint8_t mac[6], char device[23], char hotspot[17])
{
    // Arduino's getEfuseMac copied the MAC bytes into a little-endian integer.
    snprintf(device, 23, "beatdance-%02x%02x%02x%02x%02x%02x",
             mac[5], mac[4], mac[3], mac[2], mac[1], mac[0]);
    snprintf(hotspot, 17, "BeatDance-%02x%02x%02x", mac[2], mac[1], mac[0]);
}

void bd_probe(bd_lease_t *lease, int64_t now, uint32_t nonce, char packet[BD_PROBE_SIZE])
{
    snprintf(packet, BD_PROBE_SIZE, "BEATDANCE_DISCOVER_V1 %08" PRIx32, nonce);
    snprintf(lease->expected, sizeof(lease->expected), "BEATDANCE_RECEIVER_V1 %08" PRIx32, nonce);
    lease->probe_at = now + BD_PROBE_US;
}

bool bd_reply(bd_lease_t *lease, int64_t now, uint32_t ip, uint16_t port,
              const char *data, size_t size)
{
    if (now >= lease->probe_at || !port || !lease->expected[0]
        || size != sizeof(lease->expected) - 1 || memcmp(data, lease->expected, size)
        || (lease->port && (lease->ip != ip || lease->port != port))) {
        return false;
    }
    lease->ip = ip;
    lease->port = port;
    lease->deadline = now + BD_TIMEOUT_US;
    lease->expected[0] = '\0';
    return true;
}

bool bd_expire(bd_lease_t *lease, int64_t now)
{
    if (!lease->port || now < lease->deadline) {
        return false;
    }
    *lease = (bd_lease_t){0};
    return true;
}

int bd_json(char *out, size_t capacity, const char *device, uint8_t imu_id, uint32_t seq,
            uint32_t time_ms, bd_reading_t raw)
{
    return snprintf(out, capacity,
                    "{\"v\":1,\"device\":\"%s\",\"seq\":%" PRIu32 ",\"t_ms\":%" PRIu32 ","
                    "\"imu_id\":\"0x%02X\",\"acc_g\":[%.4f,%.4f,%.4f],"
                    "\"gyro_dps\":[%.3f,%.3f,%.3f],\"temp_c\":%.2f}",
                    device, seq, time_ms, imu_id, raw.ax / 8192.0f, raw.ay / 8192.0f,
                    raw.az / 8192.0f, raw.gx / 65.5f, raw.gy / 65.5f, raw.gz / 65.5f,
                    raw.temperature / 333.87f + 21.0f);
}
