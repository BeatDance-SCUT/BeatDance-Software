#pragma once

#include <stdbool.h>
#include <stdint.h>

void bd_network_start(const char *hotspot);
void bd_wait_for_network(void);
bool bd_network_link(uint32_t *generation, uint32_t *broadcast);
