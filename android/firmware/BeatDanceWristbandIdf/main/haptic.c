#include "haptic.h"
#include <string.h>

static uint32_t read_word(const uint8_t *p)
{
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

static int64_t read_offset(const uint8_t *p)
{
    const uint32_t word = read_word(p);
    return word <= INT32_MAX ? (int64_t)word : (int64_t)word - (INT64_C(1) << 32);
}

bool bd_haptic_decode(const void *data, size_t size, bd_haptic_command_t *command)
{
    const uint8_t *p = data;
    if (size != BD_HAPTIC_PACKET || (memcmp(p, "BDH1", 4) && memcmp(p, "BDS1", 4))) {
        return false;
    }
    *command = (bd_haptic_command_t){
        .stop = p[2] == 'S', .token = read_word(p + 4), .epoch = read_word(p + 8),
        .beat = read_word(p + 12), .revision = read_word(p + 16), .reference = read_word(p + 20),
        .offset = read_offset(p + 24), .next_offset = read_offset(p + 28),
    };
    return command->epoch && (command->stop || (command->beat && command->revision));
}

void bd_haptic_stop(bd_haptic_t *state, int64_t now)
{
    memset(state->queue, 0, sizeof(state->queue));
    if (state->active) {
        state->active = false;
        state->ended = now;
    }
}

bool bd_haptic_apply(bd_haptic_t *state, bd_haptic_command_t command, int64_t reference, int64_t now)
{
    if (command.epoch < state->epoch) {
        return false;
    }
    if (command.stop) {
        bd_haptic_stop(state, now);
        state->epoch = command.epoch;
        state->stopped = true;
        return true;
    }
    const int64_t target = reference + command.offset - BD_HAPTIC_LEAD_US;
    const int64_t next = reference + command.next_offset - BD_HAPTIC_LEAD_US;
    if (reference < 0 || target < now - BD_HAPTIC_MAX_US || target > now + BD_HAPTIC_MAX_US
        || next <= target || next - target > 3000000
        || (command.epoch == state->epoch && state->stopped)) {
        return false;
    }
    if (command.epoch > state->epoch) {
        bd_haptic_stop(state, now);
        state->epoch = command.epoch;
        state->stopped = false;
    }
    for (unsigned i = 0; i < sizeof(state->recent) / sizeof(state->recent[0]); ++i) {
        if (state->recent[i] == command.beat) {
            return false;
        }
    }
    bd_haptic_plan_t *slot = NULL;
    for (unsigned i = 0; i < BD_HAPTIC_SLOTS; ++i) {
        bd_haptic_plan_t *candidate = &state->queue[i];
        if (candidate->beat == command.beat) {
            if (candidate->revision >= command.revision) {
                return false;
            }
            slot = candidate;
            break;
        }
        if (!candidate->beat && !slot) {
            slot = candidate;
        }
    }
    if (!slot) {
        return false;
    }
    *slot = (bd_haptic_plan_t){command.beat, command.revision, target, next};
    return true;
}

int64_t bd_haptic_update(bd_haptic_t *state, int64_t now)
{
    if (state->active) {
        if (now < state->off_at) {
            return state->off_at;
        }
        state->active = false;
        state->ended = now;
    }
    int64_t future = INT64_MAX;
    int64_t estimated_next = 0;
    bd_haptic_plan_t *due = NULL;
    bd_haptic_plan_t *on_time = NULL;
    for (unsigned i = 0; i < BD_HAPTIC_SLOTS; ++i) {
        bd_haptic_plan_t *plan = &state->queue[i];
        if (!plan->beat) {
            continue;
        }
        if (plan->target > now) {
            if (plan->target < future) {
                future = plan->target;
            }
        } else {
            if (plan->next > estimated_next) {
                estimated_next = plan->next;
            }
            if (now - plan->target <= 5000 && (!on_time || plan->target > on_time->target)) {
                on_time = plan;
            }
            if (!due || plan->target < due->target) {
                due = plan;
            }
        }
    }
    if (!due) {
        return future;
    }
    const int64_t available = state->ended + BD_HAPTIC_REST_US;
    if (now < available) {
        return available < future ? available : future;
    }
    if (on_time) {
        // Once a new beat starts, older unresolved beats no longer belong in the current gap.
        for (unsigned i = 0; i < BD_HAPTIC_SLOTS; ++i) {
            if (state->queue[i].beat && state->queue[i].target < on_time->target) {
                state->queue[i].beat = 0;
            }
        }
        due = on_time;
    }
    const int64_t needed = now + BD_HAPTIC_PULSE_US + BD_HAPTIC_REST_US;
    const int64_t boundary = future == INT64_MAX ? estimated_next : future;
    if (due->target < now - BD_HAPTIC_MAX_US || needed > boundary) {
        due->beat = 0;
        return now;
    }
    state->beat = due->beat;
    state->recent[state->recent_at++ % (sizeof(state->recent) / sizeof(state->recent[0]))] = due->beat;
    due->beat = 0;
    state->started = now;
    state->active = true;
    state->off_at = now + BD_HAPTIC_PULSE_US;
    return state->off_at;
}
