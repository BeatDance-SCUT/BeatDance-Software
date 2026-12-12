#include "profile.h"

#include <string.h>

static int hex_value(char c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return -1;
}

static bool decode(const char *start, const char *end, char *out, size_t capacity)
{
    size_t used = 0;
    while (start < end) {
        unsigned char c = *start++;
        if (c == '%') {
            if (end - start < 2) {
                return false;
            }
            const int high = hex_value(start[0]);
            const int low = hex_value(start[1]);
            if (high < 0 || low < 0) {
                return false;
            }
            c = (high << 4) | low;
            start += 2;
        } else if (c == '+') {
            c = ' ';
        }
        if (!c || used + 1 >= capacity) {
            return false;
        }
        out[used++] = (char)c;
    }
    out[used] = '\0';
    return true;
}

bool bd_parse_profile(const char *form, bd_profile_t *profile)
{
    *profile = (bd_profile_t){0};
    bool ssid = false;
    bool password = false;
    while (*form) {
        const char *end = form + strcspn(form, "&");
        const char *equal = memchr(form, '=', end - form);
        if (!equal) {
            return false;
        }
        const size_t key_len = equal - form;
        if (key_len == 4 && !memcmp(form, "ssid", 4) && !ssid) {
            ssid = decode(equal + 1, end, profile->ssid, sizeof(profile->ssid));
            if (!ssid) {
                return false;
            }
        } else if (key_len == 8 && !memcmp(form, "password", 8) && !password) {
            password = decode(equal + 1, end, profile->password, sizeof(profile->password));
            if (!password) {
                return false;
            }
        } else {
            return false;
        }
        form = end + (*end == '&');
    }
    return ssid && profile->ssid[0] && password
        && (!profile->password[0] || strlen(profile->password) >= 8);
}
