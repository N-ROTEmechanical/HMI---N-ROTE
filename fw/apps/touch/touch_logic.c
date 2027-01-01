#include "touch_logic.h"

#define QUIET_MS 500u

void touch_init(touch_state_t *s)
{
    s->angle = TOUCH_NO_ANGLE;
    s->flags = 0;
    s->steps = 0;
    s->taps = 0;
    s->angle10 = 0;
    s->accum10 = 0;
    s->ring_active = s->center_active = s->rotated = false;
    s->blocked = true;          /* po startu vyžadovat klid */
    s->center_since = 0;
    s->quiet_since = 0;
}

int touch_angle10(const uint16_t d[8], uint16_t threshold)
{
    unsigned m = 0;
    for (unsigned i = 1; i < 8; ++i) {
        if (d[i] > d[m]) {
            m = i;
        }
    }
    if (d[m] < threshold) {
        return -1;
    }
    int32_t l = d[(m + 7u) % 8u], c = d[m], r = d[(m + 1u) % 8u];
    /* těžiště tří sousedních segmentů, výsledek v rozsahu -1..1 segmentu */
    int32_t a = (int32_t)m * 450 + (r - l) * 450 / (l + c + r);
    a %= 3600;
    if (a < 0) {
        a += 3600;
    }
    return (int)a;
}

static int16_t wrap_delta(int32_t d)
{
    while (d > 1800) d -= 3600;
    while (d < -1800) d += 3600;
    return (int16_t)d;
}

bool touch_update(touch_state_t *s, const uint16_t ring[8], uint16_t center, uint16_t guard,
                  bool fault, uint32_t now, const touch_cfg_t *cfg)
{
    uint16_t angle_old = s->angle;
    uint8_t flags_old = s->flags;
    int8_t steps_old = s->steps;
    uint8_t taps_old = s->taps;

    uint16_t thr = cfg->threshold;
    uint16_t thr_off = (uint16_t)(thr * 3u / 4u);    /* hystereze */
    uint16_t ring_max = 0;
    for (unsigned i = 0; i < 8; ++i) {
        if (ring[i] > ring_max) ring_max = ring[i];
    }
    bool water = guard >= thr;
    bool anything = ring_max >= thr_off || center >= thr_off || water;

    if (fault || water) {
        s->blocked = true;
    }
    if (s->blocked) {
        if (anything || fault) {
            s->quiet_since = now;
        } else if (now - s->quiet_since >= QUIET_MS) {
            s->blocked = false;
        }
    }

    bool ring_on = false, center_on = false;
    if (!s->blocked) {
        uint16_t ring_thr = s->ring_active ? thr_off : thr;
        uint16_t center_thr = s->center_active ? thr_off : thr;
        if (center >= center_thr && center >= ring_max) {
            center_on = true;
        } else if (ring_max >= ring_thr) {
            ring_on = true;
        }
    }

    /* otáčení */
    if (ring_on) {
        int a = touch_angle10(ring, s->ring_active ? thr_off : thr);
        if (a >= 0) {
            if (!s->ring_active) {
                s->accum10 = 0;             /* první údaj je výchozí */
            } else {
                s->accum10 = (int16_t)(s->accum10 + wrap_delta(a - (int32_t)s->angle10));
                int16_t step = (int16_t)(3600 / (cfg->steps_per_rev ? cfg->steps_per_rev : 24));
                while (s->accum10 >= step) { s->steps++; s->accum10 -= step; s->rotated = true; }
                while (s->accum10 <= -step) { s->steps--; s->accum10 += step; s->rotated = true; }
            }
            s->angle10 = (uint16_t)a;
        } else {
            ring_on = false;
        }
    }
    s->ring_active = ring_on;

    /* ťuknutí na střed: krátký dotyk bez otáčení */
    if (center_on && !s->center_active) {
        s->center_since = now;
    } else if (!center_on && s->center_active) {
        if (!s->rotated && !s->blocked && now - s->center_since <= cfg->tap_max_ms) {
            s->taps++;
        }
    }
    s->center_active = center_on;
    if (!ring_on && !center_on) {
        s->rotated = false;                 /* po uvolnění znovu povolit TAP */
    }

    s->angle = ring_on ? (uint16_t)((s->angle10 + 5u) / 10u % 360u) : TOUCH_NO_ANGLE;
    s->flags = (uint8_t)((ring_on ? TF_RING : 0) | (center_on ? TF_CENTER : 0)
                         | (s->blocked && !fault ? TF_WATER : 0) | (fault ? TF_FAULT : 0));
    return s->angle != angle_old || s->flags != flags_old || s->steps != steps_old || s->taps != taps_old;
}

void touch_tpdo(const touch_state_t *s, uint8_t out[5])
{
    out[0] = (uint8_t)s->angle;
    out[1] = (uint8_t)(s->angle >> 8);
    out[2] = s->flags;
    out[3] = (uint8_t)s->steps;
    out[4] = s->taps;
}
