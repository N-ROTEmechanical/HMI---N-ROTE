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
    uint8_t preview;          /* náhled z editoru, 0xFF = žádný */
    uint16_t preview_timeout; /* s, 0 = bez limitu */
    uint32_t preview_start;
    uint32_t preview_last;    /* poslední zápis náhledu (limit běží od něj) */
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
    led.preview = 0xFF;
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

/*
 * Bez komunikace: 3 efekty x 3 barvy, střídání po period_ms (výchozí 6 s).
 * Pohyb je plynulý (jas mezi patry přechází postupně), konec každého úseku
 * se 1,5 s prolíná do dalšího. Snímek se normalizuje tak, aby vždy aspoň
 * 2 patra svítila naplno, i během prolnutí.
 */
#define SHOW_MAX_LEN 32u
#define SHOW_BG      14u          /* podklad ~5 % */
#define SHOW_XFADE   1500u

static const uint32_t show_palette[3] = {
    RGBW(150, 0, 255, 0),     /* fialová */
    RGBW(255, 0, 170, 0),     /* purpurová */
    RGBW(110, 0, 255, 110),   /* levandulová */
};

static uint32_t lerp_lvl(uint32_t a, uint32_t b, uint32_t t, uint32_t span)
{
    return t >= span ? b : (a * (span - t) + b * t) / span;
}

/* 0..256 -> 0..256 s plynulým rozjezdem a dojezdem */
static uint32_t smooth256(uint32_t u)
{
    return u * u * (768u - 2u * u) / 65536u;
}

/* trojúhelník 0..256..0 přes periodu */
static uint32_t tri256(uint32_t tt, uint32_t period)
{
    uint32_t x = (tt % period) * 512u / period;
    return x <= 256u ? x : 512u - x;
}

static uint32_t show_level(unsigned effect, uint32_t seg, uint32_t len, uint32_t tt)
{
    uint32_t s256 = seg * 256u;
    if (effect == 0) {
        /* stoupající vlna: 2 patra naplno, vpředu náběh, vzadu dozvuk */
        uint32_t x = (tt % 1500u) * len * 256u / 1500u;
        int32_t d = (int32_t)((x + len * 256u - s256) % (len * 256u));
        if (d > (int32_t)((len - 1u) * 256u)) {
            d -= (int32_t)(len * 256u);                 /* patro před čelem */
        }
        if (d < 0) {
            return lerp_lvl(SHOW_BG, 255u, (uint32_t)(256 + d), 256u);
        }
        if (d <= 512) {
            return 255u;
        }
        return lerp_lvl(255u, SHOW_BG, (uint32_t)d - 512u, 640u);
    }
    if (effect == 1) {
        /* dvojice pater plynule jezdí nahoru a dolů */
        uint32_t c = smooth256(tri256(tt, 4000u)) * (len - 2u) + 128u;   /* střed dvojice */
        uint32_t dist = s256 > c ? s256 - c : c - s256;
        if (dist <= 256u) {
            return 255u;
        }
        return lerp_lvl(255u, SHOW_BG, dist - 256u, 384u);
    }
    /* plnění zdola nahoru a zpět, vždy aspoň 2 patra */
    uint32_t cnt = 512u + smooth256(tri256(tt, 5000u)) * (len - 2u);
    if (s256 + 256u <= cnt) {
        return 255u;
    }
    if (s256 < cnt) {
        return lerp_lvl(SHOW_BG, 255u, cnt - s256, 256u);
    }
    return SHOW_BG;
}

static px_t show_frame(uint8_t *lv, uint32_t len, uint32_t t, uint32_t slot)
{
    uint32_t cycle = t / slot, tt = t % slot;
    uint32_t a = 0;                                     /* prolnutí do dalšího 0..256 */
    if (slot > SHOW_XFADE && tt > slot - SHOW_XFADE) {
        a = smooth256((tt - (slot - SHOW_XFADE)) * 256u / SHOW_XFADE);
    }
    unsigned ea = cycle % 3u, eb = (cycle + 1u) % 3u;
    uint32_t top1 = 0, top2 = 0;
    uint32_t raw[SHOW_MAX_LEN];
    for (uint32_t seg = 0; seg < len; ++seg) {
        uint32_t la = show_level(ea, seg, len, t);
        uint32_t lb = a ? show_level(eb, seg, len, t) : 0u;
        uint32_t l = (la * (256u - a) + lb * a) / 256u;
        raw[seg] = l;
        if (l > top1) {
            top2 = top1;
            top1 = l;
        } else if (l > top2) {
            top2 = l;
        }
    }
    for (uint32_t seg = 0; seg < len; ++seg) {
        uint32_t l = top2 && top2 < 255u ? raw[seg] * 255u / top2 : raw[seg];
        lv[seg] = (uint8_t)(l > 255u ? 255u : l);
    }
    px_t ca = led_color(show_palette[(cycle + cycle / 3u) % 3u]);
    px_t cb = led_color(show_palette[(cycle + 1u + (cycle + 1u) / 3u) % 3u]);
    px_t col = led_mix(ca, cb, (uint8_t)(a > 255u ? 255u : a));
    uint8_t mx = col.r;
    mx = col.g > mx ? col.g : mx;
    mx = col.b > mx ? col.b : mx;
    mx = col.w > mx ? col.w : mx;
    if (mx && mx < 255u) {
        col = (px_t){ (uint8_t)(col.r * 255u / mx), (uint8_t)(col.g * 255u / mx),
                      (uint8_t)(col.b * 255u / mx), (uint8_t)(col.w * 255u / mx) };
    }
    return col;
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

/* Jedna scéna do out[0..n-1], bez jasu z RPDO a stropu. */
static void render_scene(unsigned scene, px_t *out, uint16_t n, uint32_t t)
{
    const nr_config_t *c = led.cfg;
    const nr_scene_t *s = config_scene_c(c, scene < NR_SCENES ? scene : 0u);
    px_t c1 = led_color(s->color1), c2 = led_color(s->color2);
    uint32_t period = s->period_ms ? s->period_ms : 1000u;
    uint32_t phase = t % period;

    if (s->anim == ANIM_FX) {
        uint32_t buf[LED_MAX_PIXELS];
        uint8_t m = (uint8_t)(n > 255u ? 255u : n);
        fx_render(&c->fx[scene < NR_SCENES ? scene : 0u], t, m, buf);
        for (uint16_t i = 0; i < n; ++i) {
            out[i] = i < m ? led_color(buf[i]) : (px_t){ 0, 0, 0, 0 };
        }
        return;
    }
    uint8_t show_lv[SHOW_MAX_LEN];
    uint32_t show_len = s->param ? s->param : 9u;
    show_len = show_len < 4u ? 4u : show_len > SHOW_MAX_LEN ? SHOW_MAX_LEN : show_len;
    px_t show_col = { 0, 0, 0, 0 };
    if (s->anim == ANIM_SHOW) {
        show_col = show_frame(show_lv, show_len, t, period);
    }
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
            p = led_scale(show_col, show_lv[i % show_len]);
            break;
        default:
            break;
        }
        out[i] = p;
    }
}

/* Bez komunikace s maskou: scény z masky se střídají po show_slot_ms s prolnutím. */
static void render_rotation(px_t *out, uint16_t n, uint32_t t)
{
    const nr_config_t *c = led.cfg;
    uint8_t list[NR_SCENES];
    unsigned cnt = 0;
    for (unsigned i = 0; i < NR_SCENES; ++i) {
        if (c->show_mask & (1u << i)) {
            list[cnt++] = (uint8_t)i;
        }
    }
    uint32_t slot = c->show_slot_ms < 500u ? 500u : c->show_slot_ms;
    uint32_t k = t / slot, tt = t % slot;
    render_scene(list[k % cnt], out, n, tt);
    uint32_t xf = slot > SHOW_XFADE ? SHOW_XFADE : slot / 2u;
    if (cnt > 1u && tt > slot - xf) {
        static px_t next[LED_MAX_PIXELS];
        uint32_t into = tt - (slot - xf);
        render_scene(list[(k + 1u) % cnt], next, n, into);   /* další začíná od své fáze 0 */
        uint8_t a = (uint8_t)(smooth256(into * 256u / xf) > 255u ? 255u : smooth256(into * 256u / xf));
        for (uint16_t i = 0; i < n; ++i) {
            out[i] = led_mix(out[i], next[i], a);
        }
    }
}

void led_set_preview(uint8_t scene, uint16_t timeout_s, uint32_t now)
{
    if (scene >= NR_SCENES) {
        led.preview = 0xFF;
        return;
    }
    if (scene != led.preview) {
        led.preview_start = now;
    }
    led.preview = scene;
    led.preview_timeout = timeout_s;
    led.preview_last = now;
}

uint8_t led_preview(void)
{
    return led.preview;
}

uint16_t led_render(px_t *out, uint32_t now)
{
    const nr_config_t *c = led.cfg;
    uint16_t n = c->pixel_count;
    if (n > LED_MAX_PIXELS) {
        n = LED_MAX_PIXELS;
    }
    /* Před prvním SYNCem po změně scény drží animace svou počáteční fázi.
     * Když SYNC přestane chodit (výpadek reTerminalu), začne hned. */
    if (led.start_on_sync && !sync_fresh(now)) {
        led.start_on_sync = false;
        led.start = now;
    }
    uint32_t t = led.start_on_sync ? 0 : now - led.start;

    if (led.preview != 0xFF && led.preview_timeout
        && now - led.preview_last >= (uint32_t)led.preview_timeout * 1000u) {
        led.preview = 0xFF;
    }
    /* priorita: identifikace > náhled z editoru > bez komunikace > stav stroje */
    bool identify = led.override == SCENE_IDENTIFY;
    bool preview = !identify && led.preview != 0xFF;
    uint8_t scene = preview ? led.preview : led_current_scene();
    bool lost = !preview && led.override != 0xFF && !identify;
    bool full_height = identify || lost
        || (preview && (led.preview == c->lost_scene || (c->show_mask >> led.preview) & 1u));
    if (preview) {
        t = now - led.preview_start;
    }

    /* jas: z RPDO jen pro normální scénu, strop z konfigurace */
    uint8_t bright = (led.override != 0xFF || preview) ? 255 : led.brightness;
    uint8_t k = (uint8_t)((bright * c->max_brightness + 127u) / 255u);

    /* Maják: stav stroje jen v horních lit_pixels (nejvyšší index = horní patro). */
    uint16_t total = n, base = 0;
    if (!full_height && c->role == ROLE_BEACON && c->lit_pixels && c->lit_pixels < n) {
        base = (uint16_t)(n - c->lit_pixels);
        n = c->lit_pixels;
    }
    px_t off = { 0, 0, 0, 0 };
    for (uint16_t i = 0; i < base; ++i) {
        out[i] = off;
    }
    if (lost && scene == c->lost_scene && c->show_mask) {
        render_rotation(out + base, n, t);
    } else {
        render_scene(scene, out + base, n, t);
    }
    for (uint16_t i = 0; i < n; ++i) {
        out[base + i] = led_scale(out[base + i], k);
    }
    power_limit(out, total);
    return total;
}
