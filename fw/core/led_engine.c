#include "led_engine.h"

#define SYNC_PERIOD_GUESS_MS 100u
#define SYNC_STALE_MS        1000u

static struct {
    const nr_config_t *cfg;
    uint8_t scene;
    uint8_t brightness;
    uint8_t override;
    uint32_t start;           /* začátek animace */
    bool start_on_sync;       /* čeká na SYNC, aby všechny moduly běžely ve fázi */
    uint32_t last_sync;
    bool sync_seen;
} led;

px_t led_color(uint32_t c)
{
    px_t p = { (uint8_t)(c >> 24), (uint8_t)(c >> 16), (uint8_t)(c >> 8), (uint8_t)c };
    return p;
}

static uint8_t lerp8(uint8_t a, uint8_t b, uint8_t t)
{
    return (uint8_t)((a * (255u - t) + b * t + 127u) / 255u);
}

px_t led_mix(px_t a, px_t b, uint8_t t)
{
    px_t p = { lerp8(a.r, b.r, t), lerp8(a.g, b.g, t), lerp8(a.b, b.b, t), lerp8(a.w, b.w, t) };
    return p;
}

px_t led_scale(px_t a, uint8_t k)
{
    px_t p = { (uint8_t)((a.r * k + 127u) / 255u), (uint8_t)((a.g * k + 127u) / 255u),
               (uint8_t)((a.b * k + 127u) / 255u), (uint8_t)((a.w * k + 127u) / 255u) };
    return p;
}

void led_init(const nr_config_t *cfg, uint32_t now)
{
    led.cfg = cfg;
    led.scene = SCENE_OFF;
    led.brightness = 255;
    led.override = 0xFF;
    led.start = now;
    led.start_on_sync = false;
    led.sync_seen = false;
}

static bool sync_fresh(uint32_t now)
{
    return led.sync_seen && now - led.last_sync < SYNC_STALE_MS;
}

static void restart(uint32_t now)
{
    if (sync_fresh(now)) {
        led.start_on_sync = true;
    } else {
        led.start = now;
        led.start_on_sync = false;
    }
}

void led_set_scene(uint8_t scene, uint8_t brightness, bool force_restart, uint32_t now)
{
    if (scene >= NR_SCENES) {
        scene = SCENE_OFF;
    }
    led.brightness = brightness;
    if (scene != led.scene || force_restart) {
        led.scene = scene;
        if (led.override == 0xFF) {
            restart(now);
        }
    }
}

void led_set_override(uint8_t scene, uint32_t now)
{
    if (scene != led.override) {
        led.override = scene;
        restart(now);
    }
}

void led_on_sync(uint32_t now)
{
    led.sync_seen = true;
    led.last_sync = now;
    if (led.start_on_sync) {
        led.start_on_sync = false;
        led.start = now;
    }
}

uint8_t led_current_scene(void)
{
    return led.override != 0xFF ? led.override : led.scene;
}

/* Bez komunikace: 3 efekty x 3 barvy, střídání po period_ms (výchozí 6 s). */
static px_t show_pixel(uint16_t i, uint32_t len, uint32_t t, uint32_t slot)
{
    static const uint32_t palette[3] = {
        RGBW(150, 0, 255, 0),     /* fialová */
        RGBW(255, 0, 170, 0),     /* purpurová */
        RGBW(110, 0, 255, 110),   /* levandulová */
    };
    if (len < 3u) {
        len = 3u;
    }
    uint32_t cycle = t / slot, tt = t % slot;
    unsigned effect = cycle % 3u;
    px_t col = led_color(palette[(cycle + cycle / 3u) % 3u]);
    uint32_t seg = i % len;
    uint8_t lvl = 14;                                   /* podklad ~5 % */
    if (effect == 0) {
        /* stoupající vlna, čelo 2 patra */
        uint32_t pos = (tt * len / 1500u) % len;
        uint32_t d = (pos + len - seg) % len;
        static const uint8_t tail[4] = { 255, 255, 90, 35 };
        if (d < 4u) {
            lvl = tail[d];
        }
    } else if (effect == 1) {
        /* dvojice pater jezdí nahoru a dolů */
        uint32_t span = len - 2u;
        uint32_t step = (tt * 2u * span / 2000u) % (2u * span);
        uint32_t p0 = step <= span ? step : 2u * span - step;
        if (seg == p0 || seg == p0 + 1u) {
            lvl = 255;
        } else if (seg + 1u == p0 || seg == p0 + 2u) {
            lvl = 50;
        }
    } else {
        /* plnění zdola nahoru a zpět, vždy aspoň 2 patra */
        uint32_t m = len - 2u;
        uint32_t st = (tt * 2u * m / 3000u) % (2u * m);
        uint32_t cnt = 2u + (st <= m ? st : 2u * m - st);
        if (seg < cnt) {
            lvl = 255;
        }
    }
    return led_scale(col, lvl);
}

static void power_limit(px_t *out, uint16_t n)
{
    uint32_t sum = 0;
    for (uint16_t i = 0; i < n; ++i) {
        sum += (uint32_t)out[i].r + out[i].g + out[i].b + out[i].w;
    }
    if (sum <= LED_POWER_BUDGET) {
        return;
    }
    uint8_t k = (uint8_t)(LED_POWER_BUDGET * 255u / sum);
    for (uint16_t i = 0; i < n; ++i) {
        out[i] = led_scale(out[i], k);
    }
}

uint16_t led_render(px_t *out, uint32_t now)
{
    const nr_config_t *c = led.cfg;
    uint16_t n = c->pixel_count;
    if (n > LED_MAX_PIXELS) {
        n = LED_MAX_PIXELS;
    }
    uint8_t scene = led_current_scene();
    const nr_scene_t *s = &c->scenes[scene < NR_SCENES ? scene : 0];
    px_t c1 = led_color(s->color1), c2 = led_color(s->color2);
    uint32_t period = s->period_ms ? s->period_ms : 1000u;
    /* Před prvním SYNCem po změně scény drží animace svou počáteční fázi.
     * Když SYNC přestane chodit (výpadek reTerminalu), začne hned. */
    if (led.start_on_sync && !sync_fresh(now)) {
        led.start_on_sync = false;
        led.start = now;
    }
    uint32_t t = led.start_on_sync ? 0 : now - led.start;
    uint32_t phase = t % period;

    /* jas: z RPDO (jen pro normální scénu) a strop z konfigurace */
    uint8_t bright = led.override != 0xFF ? 255 : led.brightness;
    uint8_t k = (uint8_t)((bright * c->max_brightness + 127u) / 255u);

    /* Maják: scéna jen v horních lit_pixels (nejvyšší index = horní patro), zbytek zhasnutý. */
    uint16_t total = n, base = 0;
    /* Přepsání (bez komunikace, identifikace) běží vždy přes celý maják. */
    if (led.override == 0xFF && c->role == ROLE_BEACON && c->lit_pixels && c->lit_pixels < n) {
        base = (uint16_t)(n - c->lit_pixels);
        n = c->lit_pixels;
    }
    px_t off = { 0, 0, 0, 0 };
    for (uint16_t i = 0; i < base; ++i) {
        out[i] = off;
    }
    out += base;

    for (uint16_t i = 0; i < n; ++i) {
        px_t p = { 0, 0, 0, 0 };
        switch (s->anim) {
        case ANIM_SOLID:
            p = c1;
            break;
        case ANIM_BREATHE: {
            uint32_t x = phase * 512u / period;              /* 0..511 */
            uint32_t tri = x < 256u ? x : 511u - x;          /* 0..255..0 */
            p = led_mix(c2, c1, (uint8_t)(tri * tri / 255u));
            break;
        }
        case ANIM_BLINK: {
            uint32_t duty = s->param ? s->param : 50u;
            p = phase * 100u < period * duty ? c1 : c2;
            break;
        }
        case ANIM_CHASE: {
            uint32_t width = s->param ? s->param : 1u;
            uint32_t pos = phase * n / period;
            uint32_t d = (i + n - pos) % n;
            p = d < width ? c1 : c2;
            break;
        }
        case ANIM_ALTERNATE: {
            bool first_half = i < (n + 1u) / 2u;
            bool swap = phase * 2u >= period;
            p = (first_half != swap) ? c1 : c2;
            break;
        }
        case ANIM_WAVE: {
            uint32_t len = s->param ? s->param : 9u;
            uint32_t pos = phase * len / period;
            uint32_t d = (pos + len - (i % len)) % len;   /* vzdálenost za čelem vlny */
            static const uint8_t tail[3] = { 255, 110, 40 };
            p = d < 3u ? led_mix(c2, c1, tail[d]) : c2;
            break;
        }
        case ANIM_SHOW:
            p = show_pixel(i, s->param ? s->param : 9u, t, period);
            break;
        default:
            break;
        }
        out[i] = led_scale(p, k);
    }
    power_limit(out - base, total);
    return total;
}
