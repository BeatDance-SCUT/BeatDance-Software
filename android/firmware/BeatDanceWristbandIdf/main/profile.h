#pragma once

#include <stdbool.h>

enum { BD_NETWORK_SLOTS = 4, BD_MAX_FORM = 320 };
#define BD_PAIR_PASSWORD "test1234"

typedef struct {
    char ssid[33];
    char password[64];
} bd_profile_t;

bool bd_parse_profile(const char *form, bd_profile_t *profile);
