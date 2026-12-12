#pragma once

#include "haptic.h"

void bd_motor_init(void);
void bd_motor_reset(uint32_t token);
void bd_motor_receive(const void *data, size_t size);
int bd_motor_sample(char *packet, size_t size, int length, uint32_t seq, int64_t now);
