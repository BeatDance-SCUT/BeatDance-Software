idf_component_register(
    SRCS "main.c" "network.c" "imu.c" "protocol.c" "provision.c" "form.c" "haptic.c" "haptic_gpio.c"
    PRIV_REQUIRES esp_driver_gpio esp_driver_i2c esp_event esp_http_server esp_hw_support
                  esp_netif esp_pm esp_timer esp_wifi lwip nvs_flash
    INCLUDE_DIRS ".")
