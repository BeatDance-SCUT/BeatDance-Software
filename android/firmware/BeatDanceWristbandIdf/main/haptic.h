#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum {
    BD_HAPTIC_PACKET = 32,
    BD_HAPTIC_SLOTS = 8,
    BD_HAPTIC_PULSE_US = 50000,
    BD_HAPTIC_LEAD_US = 20000,
    BD_HAPTIC_REST_US = 40000,
    BD_HAPTIC_MAX_US = 900000,
};

typedef struct {
    uint32_t token, epoch, beat, revision, reference;
    int64_t offset, next_offset;
    bool stop;
} bd_haptic_command_t;

typedef struct {
    uint32_t beat, revision;
    int64_t target, next;
} bd_haptic_plan_t;

typedef struct {
    uint32_t epoch, beat;
    bool stopped, active;
    int64_t started, ended, off_at;
    bd_haptic_plan_t queue[BD_HAPTIC_SLOTS];
    uint32_t recent[32];
    unsigned recent_at;
} bd_haptic_t;

bool bd_haptic_decode(const void *data, size_t size, bd_haptic_command_t *command);
bool bd_haptic_apply(bd_haptic_t *state, bd_haptic_command_t command, int64_t reference, int64_t now);
void bd_haptic_stop(bd_haptic_t *state, int64_t now);
int64_t bd_haptic_update(bd_haptic_t *state, int64_t now);
