#include "imu.h"

#include "driver/i2c_master.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static i2c_master_dev_handle_t sensor;

static esp_err_t write_reg(uint8_t reg, uint8_t value)
{
    const uint8_t bytes[] = {reg, value};
    return i2c_master_transmit(sensor, bytes, sizeof(bytes), 8);
}

static esp_err_t read_regs(uint8_t reg, uint8_t *out, size_t length)
{
    return i2c_master_transmit_receive(sensor, &reg, 1, out, length, 8);
}

esp_err_t bd_imu_init(uint8_t *identity)
{
    const i2c_master_bus_config_t bus_config = {
        .i2c_port = I2C_NUM_0,
        .sda_io_num = GPIO_NUM_8,
        .scl_io_num = GPIO_NUM_9,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };
    const i2c_device_config_t config = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address = 0x68,
        .scl_speed_hz = 100000,
    };
    i2c_master_bus_handle_t bus;
    esp_err_t err = i2c_new_master_bus(&bus_config, &bus);
    if (err != ESP_OK) {
        return err;
    }
    err = i2c_master_bus_add_device(bus, &config, &sensor);
    if (err != ESP_OK) {
        return err;
    }
    err = read_regs(0x75, identity, 1);
    if (err != ESP_OK) {
        return err;
    }
    if (*identity != 0x70 && *identity != 0x71) {
        return ESP_ERR_NOT_SUPPORTED;
    }
    err = write_reg(0x6b, 0x80);
    if (err != ESP_OK) {
        return err;
    }
    vTaskDelay(pdMS_TO_TICKS(100));
    // Retain the Arduino firmware's ranges, low-pass filters and 50 Hz divider.
    const uint8_t registers[][2] = {
        {0x6b, 0x01}, {0x6c, 0x00}, {0x1a, 0x04}, {0x1d, 0x04},
        {0x19, 19}, {0x1c, 0x08}, {0x1b, 0x08}, {0x6b, 0x41},
    };
    for (size_t i = 0; i < sizeof(registers) / sizeof(registers[0]); ++i) {
        err = write_reg(registers[i][0], registers[i][1]);
        if (err != ESP_OK) {
            return err;
        }
    }
    return ESP_OK;
}

esp_err_t bd_imu_set_active(bool active)
{
    return write_reg(0x6b, active ? 0x01 : 0x41);
}

static int16_t read_be16(const uint8_t *raw)
{
    return (int16_t)((uint16_t)raw[0] << 8 | raw[1]);
}

esp_err_t bd_imu_read(bd_reading_t *reading)
{
    uint8_t raw[14];
    const esp_err_t err = read_regs(0x3b, raw, sizeof(raw));
    if (err == ESP_OK) {
        *reading = (bd_reading_t){
            .ax = read_be16(raw), .ay = read_be16(raw + 2), .az = read_be16(raw + 4),
            .temperature = read_be16(raw + 6), .gx = read_be16(raw + 8),
            .gy = read_be16(raw + 10), .gz = read_be16(raw + 12),
        };
    }
    return err;
}
