#pragma once

#include "esp_err.h"
#include "protocol.h"

esp_err_t bd_imu_init(uint8_t *identity);
esp_err_t bd_imu_set_active(bool active);
esp_err_t bd_imu_read(bd_reading_t *reading);
