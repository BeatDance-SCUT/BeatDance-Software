#pragma once

#include "esp_err.h"
#include "profile.h"

bool bd_load_profile(unsigned slot, bd_profile_t *profile);
unsigned bd_next_slot(void);
esp_err_t bd_portal_open(void (*saved)(void));
void bd_portal_close(void);
