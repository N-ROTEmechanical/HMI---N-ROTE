#include "button_logic.h"

void btn_init(btn_state_t *s, uint8_t raw, uint32_t now)
{
    raw &= 0x0Fu;
    s->sample = raw;
    s->stable = raw;
    s->hold = 0;
    s->boot_held = raw;
    for (unsigned i = 0; i < 4; ++i) {
        s->edges[i] = 0;
        s->changed_at[i] = now;
        s->pressed_at[i] = now;
    }
}

bool btn_update(btn_state_t *s, uint8_t raw, uint32_t now, uint8_t debounce_ms, uint16_t hold_ms)
{
    raw &= 0x0Fu;
    uint8_t old_stable = s->stable, old_hold = s->hold;
    uint8_t changed = raw ^ s->sample;
    s->sample = raw;
    for (unsigned i = 0; i < 4; ++i) {
        uint8_t bit = (uint8_t)(1u << i);
        if (changed & bit) {
            s->changed_at[i] = now;
        }
        if ((s->stable ^ raw) & bit && now - s->changed_at[i] >= debounce_ms) {
            if (raw & bit) {
                s->stable |= bit;
                s->pressed_at[i] = now;
                s->edges[i]++;
            } else {
                s->stable &= (uint8_t)~bit;
                s->hold &= (uint8_t)~bit;
            }
        }
        /* Držení jen pro stisk vzniklý za běhu (ne pro tlačítko držené od startu). */
        if ((s->stable & bit) && !(s->boot_held & bit) && !(s->hold & bit)
            && now - s->pressed_at[i] >= hold_ms) {
            s->hold |= bit;
        }
        if (!(s->stable & bit)) {
            s->boot_held &= (uint8_t)~bit;
        }
    }
    return s->stable != old_stable || s->hold != old_hold;
}

void btn_tpdo(const btn_state_t *s, uint8_t out[6])
{
    out[0] = s->stable;
    for (unsigned i = 0; i < 4; ++i) {
        out[1 + i] = s->edges[i];
    }
    out[5] = s->hold;
}

uint16_t lamp_duty(uint8_t mode, uint32_t now, uint8_t max_pct)
{
    uint32_t full = (uint32_t)max_pct * 10u;
    switch (mode) {
    case LAMP_ON:
        return (uint16_t)full;
    case LAMP_BLINK_SLOW:
        return (now % 1000u) < 500u ? (uint16_t)full : 0;
    case LAMP_BLINK_FAST:
        return (now % 250u) < 125u ? (uint16_t)full : 0;
    case LAMP_BREATHE: {
        uint32_t x = (now % 2000u) * 512u / 2000u;
        uint32_t tri = x < 256u ? x : 511u - x;
        return (uint16_t)(full * tri * tri / (255u * 255u));
    }
    default:
        return 0;
    }
}
