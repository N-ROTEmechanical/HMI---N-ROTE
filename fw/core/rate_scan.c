#include "rate_scan.h"
#include "config.h"

static const uint8_t rates[4] = { BITRATE_500K, BITRATE_250K, BITRATE_125K, BITRATE_1000K };

void rate_scan_init(rate_scan_t *s, uint8_t stored, uint32_t now)
{
    *s = (rate_scan_t){ .stored = stored, .bitrate = stored, .since = now };
}

bool rate_scan_poll(rate_scan_t *s, bool got_frame, bool rx_errors, uint32_t now)
{
    if (s->locked) {
        return false;
    }
    if (got_frame) {
        bool reinit = s->listen_only;       /* rychlost sedí, začít i vysílat */
        s->locked = true;
        s->scanning = false;
        s->listen_only = false;
        return reinit;
    }
    if (!s->scanning) {
        if (!rx_errors || now - s->since < RATE_SCAN_WAIT_MS) {
            return false;
        }
        s->scanning = true;
        s->step = 0;
    } else {
        if (now - s->since < RATE_SCAN_DWELL_MS) {
            return false;
        }
        s->step++;
    }
    s->since = now;
    if (s->step >= 8u) {                    /* nic nenalezeno, zpět na uloženou a znovu čekat */
        s->scanning = false;
        s->listen_only = false;
        s->bitrate = s->stored;
        return true;
    }
    s->listen_only = s->step < 4u;
    s->bitrate = rates[s->step & 3u];
    return true;
}
