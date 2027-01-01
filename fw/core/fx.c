#include "fx.h"
#define ONE 256         /* jedno patro */

static uint32_t mix(uint32_t a, uint32_t b, uint32_t t)     /* t 0..255 */
{
    uint32_t r = 0;
    for (unsigned s = 0; s < 32; s += 8) {
        uint32_t x = (a >> s) & 255u, y = (b >> s) & 255u;
        r |= ((x * (255u - t) + y * t + 127u) / 255u) << s;
    }
    return r;
}

static uint32_t scale(uint32_t c, uint32_t k) { return mix(0, c, k); }

static uint32_t edge(int32_t d, int32_t e)
{
    if (d <= 0) return 255;
    if (d >= e) return 0;
    return (uint32_t)((e - d) * 255 / e);
}

static uint32_t square(uint32_t ph, uint32_t r)
{
    if (r == 0) return ph < 32768u ? 255 : 0;
    if (ph < r) return ph * 255u / r;
    if (ph < 32768u) return 255;
    if (ph < 32768u + r) return 255u - (ph - 32768u) * 255u / r;
    return 0;
}

void fx_render(const fx_t *f, uint32_t t, uint8_t n, uint32_t *out)
{
    if (!n) return;
    uint32_t period = f->period < 100u ? 100u : f->period;
    uint32_t smooth = f->smooth > 100u ? 100u : f->smooth;
    uint32_t nc = f->colors < 1u ? 1u : f->colors > 3u ? 3u : f->colors;
    uint32_t cyc = t / period, ph = (uint32_t)(((uint64_t)(t % period) << 16) / period);

    uint32_t col = f->color[cyc % nc];
    uint32_t win = smooth * 32768u / 100u;
    if (nc > 1u && ph > 65536u - win) {
        col = mix(col, f->color[(cyc + 1u) % nc], (ph - (65536u - win)) * 255u / win);
    }

    int32_t w = f->width < 1u ? 1 : f->width > n ? n : f->width;
    int32_t len = n * ONE, wide = w * ONE;
    int32_t e = (int32_t)(smooth * 2u * ONE / 100u);
    if (e < 1) e = 1;
    uint32_t tri = ph < 32768u ? ph * 2u : (65535u - ph) * 2u;
    int32_t pos = 0;
    switch (f->type) {
    case FX_RUN:    pos = (int32_t)((ph * (uint32_t)n) >> 8); break;
    case FX_BOUNCE: pos = (int32_t)((tri * (uint32_t)(n - w)) >> 8); break;
    case FX_FILL:   pos = wide + (int32_t)((tri * (uint32_t)(n - w)) >> 8); break;
    default: break;
    }
    if (smooth == 0) {
        pos = (pos + (f->type == FX_RUN ? 0 : ONE / 2)) / ONE * ONE;
    }

    uint32_t bright = f->bright > 100u ? 100u : f->bright;
    uint32_t base = (f->base > 100u ? 100u : f->base) * 255u / 100u;
    uint32_t ramp = smooth * 16384u / 100u;
    for (uint8_t i = 0; i < n; ++i) {
        uint8_t j = f->dir ? (uint8_t)(n - 1u - i) : i;
        int32_t c = j * ONE + ONE / 2;
        uint32_t l = 255;
        switch (f->type) {
        case FX_BREATHE: {
            uint32_t x = tri >> 8;
            l = x * x * (765u - 2u * x) / 65025u;
            break;
        }
        case FX_BLINK:
            l = square(ph, ramp);
            break;
        case FX_HALVES:
            l = square(ph, ramp);
            if (j >= (n + 1u) / 2u) l = 255u - l;
            break;
        case FX_RUN:
        case FX_BOUNCE: {
            int32_t d = c - (pos + wide / 2);
            if (d < 0) d = -d;
            if (f->type == FX_RUN) {
                d %= len;
                if (d > len / 2) d = len - d;
            }
            l = edge(d - wide / 2, e);
            break;
        }
        case FX_FILL:
            l = edge(c - pos, e);
            break;
        default:
            break;
        }
        l = base + (255u - base) * l / 255u;
        out[i] = scale(col, l * bright / 100u);
    }
}
