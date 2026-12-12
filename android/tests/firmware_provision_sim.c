#include "firmware_provision_io.h"
#include "provision.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static esp_err_t (*post)(httpd_req_t *);
static int64_t now;
static unsigned notified;
static bool fail_save;
static bool have_next;
static uint8_t next;
static bd_profile_t stored;

esp_err_t httpd_start(httpd_handle_t *server, const httpd_config_t *cfg)
{
    assert(cfg->recv_wait_timeout == 2 && cfg->send_wait_timeout == 2 && cfg->max_open_sockets == 3);
    *server = &post;
    return ESP_OK;
}

esp_err_t httpd_stop(httpd_handle_t server)
{
    assert(server == &post);
    post = NULL;
    return ESP_OK;
}

esp_err_t httpd_register_uri_handler(httpd_handle_t server, const httpd_uri_t *uri)
{
    assert(server == &post && uri->method == HTTP_POST && !strcmp(uri->uri, "/provision"));
    post = uri->handler;
    return ESP_OK;
}

esp_err_t httpd_req_get_hdr_value_str(httpd_req_t *req, const char *field, char *out, size_t size)
{
    assert(!strcmp(field, "Content-Type"));
    const int length = snprintf(out, size, "%s", req->content_type);
    return length >= 0 && (size_t)length < size ? ESP_OK : ESP_FAIL;
}

int httpd_req_recv(httpd_req_t *req, char *out, size_t size)
{
    if (req->slow) {
        now += 2000000;
        size = 1;
    }
    memcpy(out, req->form + req->offset, size);
    req->offset += size;
    return size;
}

esp_err_t httpd_resp_send_err(httpd_req_t *req, int status, const char *body)
{
    assert(*body);
    req->status = status;
    return ESP_OK;
}

esp_err_t httpd_resp_sendstr(httpd_req_t *req, const char *body)
{
    assert(!strcmp(body, "Saved") && notified == 0);
    req->status = 200;
    return ESP_OK;
}

int64_t esp_timer_get_time(void)
{
    return now;
}

esp_err_t nvs_open(const char *name, int mode, nvs_handle_t *handle)
{
    assert(!strcmp(name, "beatdance-net"));
    *handle = mode;
    return ESP_OK;
}

void nvs_close(nvs_handle_t handle)
{
    assert(handle == NVS_READONLY || handle == NVS_READWRITE);
}

esp_err_t nvs_get_str(nvs_handle_t handle, const char *key, char *out, size_t *size)
{
    (void)handle;
    const char *value = !strcmp(key, "s2") ? "Old Wi-Fi" : !strcmp(key, "p2") ? "previous123" : NULL;
    if (!value) {
        return ESP_ERR_NVS_NOT_FOUND;
    }
    assert(*size > strlen(value));
    strcpy(out, value);
    *size = strlen(value) + 1;
    return ESP_OK;
}

esp_err_t nvs_get_u8(nvs_handle_t handle, const char *key, uint8_t *out)
{
    (void)handle;
    if (!strcmp(key, "next") && have_next) {
        *out = next;
    } else if (!strcmp(key, "write")) {
        *out = 1;
    } else {
        return ESP_ERR_NVS_NOT_FOUND;
    }
    return ESP_OK;
}

esp_err_t nvs_get_blob(nvs_handle_t handle, const char *key, void *out, size_t *size)
{
    (void)handle;
    if (strcmp(key, "w2") || !stored.ssid[0]) {
        return ESP_ERR_NVS_NOT_FOUND;
    }
    assert(*size == sizeof(stored));
    memcpy(out, &stored, *size);
    return ESP_OK;
}

esp_err_t nvs_set_blob(nvs_handle_t handle, const char *key, const void *data, size_t size)
{
    assert(handle == NVS_READWRITE && !strcmp(key, "w2") && size == sizeof(stored));
    if (fail_save) {
        return ESP_FAIL;
    }
    memcpy(&stored, data, size);
    return ESP_OK;
}

esp_err_t nvs_set_u8(nvs_handle_t handle, const char *key, uint8_t value)
{
    assert(handle == NVS_READWRITE && !strcmp(key, "next"));
    have_next = true;
    next = value;
    return ESP_OK;
}

esp_err_t nvs_commit(nvs_handle_t handle)
{
    assert(handle == NVS_READWRITE);
    return ESP_OK;
}

static void saved(void)
{
    ++notified;
}

int main(void)
{
    bd_profile_t profile;
    assert(bd_load_profile(2, &profile) && !strcmp(profile.password, "previous123"));
    assert(!bd_load_profile(0, &profile) && bd_next_slot() == 1);
    assert(bd_portal_open(saved) == ESP_OK && post);

    const char encoded[] = "ssid=Old+Wi-Fi&password=changed%2B456";
    const httpd_req_t request = {
        .content_len = sizeof(encoded) - 1, .form = encoded,
        .content_type = "application/x-www-form-urlencoded",
    };
    httpd_req_t attempt = request;
    attempt.content_type = "application/json";
    assert(post(&attempt) == ESP_OK && attempt.status == 400 && !notified);
    attempt = request;
    attempt.slow = true;
    assert(post(&attempt) == ESP_FAIL && attempt.offset == 1 && !notified && !stored.ssid[0]);
    attempt = request;
    fail_save = true;
    assert(post(&attempt) == ESP_OK && attempt.status == 500 && !notified);
    attempt = request;
    fail_save = false;
    assert(post(&attempt) == ESP_OK && attempt.status == 200 && notified == 1);
    assert(bd_load_profile(2, &profile) && !strcmp(profile.ssid, "Old Wi-Fi")
        && !strcmp(profile.password, "changed+456") && bd_next_slot() == 3);
    bd_portal_close();
    assert(!post);
    puts("Provisioning simulation passed: legacy NVS, HTTP submit, timeout, storage failure and reload.");
}
