#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum {
    ESP_OK = 0,
    ESP_FAIL = -1,
    ESP_ERR_NVS_NOT_FOUND = 1,
    NVS_READONLY = 0,
    NVS_READWRITE = 1,
    HTTP_POST = 1,
    HTTPD_400_BAD_REQUEST = 400,
    HTTPD_500_INTERNAL_SERVER_ERROR = 500,
};

typedef int esp_err_t;
typedef int nvs_handle_t;
typedef void *httpd_handle_t;
typedef struct {
    size_t content_len;
    const char *form;
    const char *content_type;
    size_t offset;
    bool slow;
    int status;
} httpd_req_t;
typedef struct {
    int recv_wait_timeout;
    int send_wait_timeout;
    int max_open_sockets;
} httpd_config_t;
#define HTTPD_DEFAULT_CONFIG() ((httpd_config_t){0})
typedef struct {
    const char *uri;
    int method;
    esp_err_t (*handler)(httpd_req_t *);
} httpd_uri_t;

esp_err_t httpd_start(httpd_handle_t *, const httpd_config_t *);
esp_err_t httpd_stop(httpd_handle_t);
esp_err_t httpd_register_uri_handler(httpd_handle_t, const httpd_uri_t *);
esp_err_t httpd_req_get_hdr_value_str(httpd_req_t *, const char *, char *, size_t);
int httpd_req_recv(httpd_req_t *, char *, size_t);
esp_err_t httpd_resp_send_err(httpd_req_t *, int, const char *);
esp_err_t httpd_resp_sendstr(httpd_req_t *, const char *);
int64_t esp_timer_get_time(void);

esp_err_t nvs_open(const char *, int, nvs_handle_t *);
void nvs_close(nvs_handle_t);
esp_err_t nvs_get_str(nvs_handle_t, const char *, char *, size_t *);
esp_err_t nvs_get_u8(nvs_handle_t, const char *, uint8_t *);
esp_err_t nvs_get_blob(nvs_handle_t, const char *, void *, size_t *);
esp_err_t nvs_set_blob(nvs_handle_t, const char *, const void *, size_t);
esp_err_t nvs_set_u8(nvs_handle_t, const char *, uint8_t);
esp_err_t nvs_commit(nvs_handle_t);
