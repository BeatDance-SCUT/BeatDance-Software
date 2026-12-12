#include "provision.h"

#include "esp_http_server.h"
#include "esp_timer.h"
#include "nvs.h"
#include <string.h>

static const char namespace[] = "beatdance-net";
static httpd_handle_t server;
static void (*on_saved)(void);

static bool load(nvs_handle_t store, unsigned slot, bd_profile_t *profile)
{
    *profile = (bd_profile_t){0};
    const char key[] = {'w', '0' + slot, '\0'};
    size_t length = sizeof(*profile);
    const esp_err_t err = nvs_get_blob(store, key, profile, &length);
    if (err == ESP_OK && length == sizeof(*profile)) {
        return profile->ssid[0] && memchr(profile->ssid, 0, sizeof(profile->ssid))
            && memchr(profile->password, 0, sizeof(profile->password));
    }
    // Arduino Preferences wrote each of the four profiles as two strings.
    *profile = (bd_profile_t){0};
    const char ssid_key[] = {'s', '0' + slot, '\0'};
    const char password_key[] = {'p', '0' + slot, '\0'};
    length = sizeof(profile->ssid);
    if (nvs_get_str(store, ssid_key, profile->ssid, &length) != ESP_OK || !profile->ssid[0]) {
        return false;
    }
    length = sizeof(profile->password);
    const esp_err_t password_err = nvs_get_str(store, password_key, profile->password, &length);
    return password_err == ESP_OK || password_err == ESP_ERR_NVS_NOT_FOUND;
}

bool bd_load_profile(unsigned slot, bd_profile_t *profile)
{
    nvs_handle_t store;
    if (nvs_open(namespace, NVS_READONLY, &store) != ESP_OK) {
        return false;
    }
    const bool found = load(store, slot, profile);
    nvs_close(store);
    return found;
}

static unsigned next_slot(nvs_handle_t store)
{
    uint8_t next = 0;
    if (nvs_get_u8(store, "next", &next) != ESP_OK) {
        nvs_get_u8(store, "write", &next);
    }
    return next % BD_NETWORK_SLOTS;
}

unsigned bd_next_slot(void)
{
    nvs_handle_t store;
    if (nvs_open(namespace, NVS_READONLY, &store) != ESP_OK) {
        return 0;
    }
    const unsigned slot = next_slot(store);
    nvs_close(store);
    return slot;
}

static esp_err_t save(const bd_profile_t *profile)
{
    nvs_handle_t store;
    esp_err_t err = nvs_open(namespace, NVS_READWRITE, &store);
    if (err != ESP_OK) {
        return err;
    }
    unsigned slot = next_slot(store);
    for (unsigned i = 0; i < BD_NETWORK_SLOTS; i++) {
        bd_profile_t previous;
        if (load(store, i, &previous) && !strcmp(previous.ssid, profile->ssid)) {
            slot = i;
            break;
        }
    }
    // Keep each SSID and password together, so an interrupted write cannot mix profiles.
    const char key[] = {'w', '0' + slot, '\0'};
    err = nvs_set_blob(store, key, profile, sizeof(*profile));
    if (err == ESP_OK) {
        err = nvs_commit(store);
    }
    if (err == ESP_OK && nvs_set_u8(store, "next", (slot + 1) % BD_NETWORK_SLOTS) == ESP_OK) {
        nvs_commit(store);
    }
    nvs_close(store);
    return err;
}

static esp_err_t post(httpd_req_t *request)
{
    char header[64];
    if (httpd_req_get_hdr_value_str(request, "Content-Type", header, sizeof(header)) != ESP_OK
        || strcmp(header, "application/x-www-form-urlencoded")) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid Wi-Fi profile");
    }
    char form[BD_MAX_FORM + 1];
    const size_t length = request->content_len;
    if (!length || length >= sizeof(form)) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid Wi-Fi profile");
    }
    size_t used = 0;
    const int64_t deadline = esp_timer_get_time() + 2000000;
    while (used < length) {
        if (esp_timer_get_time() >= deadline) {
            return ESP_FAIL;
        }
        const int received = httpd_req_recv(request, form + used, length - used);
        if (received <= 0) {
            return ESP_FAIL;
        }
        used += received;
    }
    form[used] = '\0';
    bd_profile_t profile;
    if (memchr(form, 0, length) || !bd_parse_profile(form, &profile)) {
        return httpd_resp_send_err(request, HTTPD_400_BAD_REQUEST, "Invalid Wi-Fi profile");
    }
    if (save(&profile) != ESP_OK) {
        return httpd_resp_send_err(request, HTTPD_500_INTERNAL_SERVER_ERROR, "Cannot save profile");
    }
    const esp_err_t result = httpd_resp_sendstr(request, "Saved");
    on_saved();
    return result;
}

esp_err_t bd_portal_open(void (*saved)(void))
{
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.recv_wait_timeout = 2;
    config.send_wait_timeout = 2;
    config.max_open_sockets = 3;
    on_saved = saved;
    esp_err_t err = httpd_start(&server, &config);
    if (err == ESP_OK) {
        const httpd_uri_t uri = {.uri = "/provision", .method = HTTP_POST, .handler = post};
        err = httpd_register_uri_handler(server, &uri);
        if (err != ESP_OK) {
            bd_portal_close();
        }
    }
    return err;
}

void bd_portal_close(void)
{
    if (server) {
        httpd_stop(server);
        server = NULL;
    }
}
