/*
 * CAN-light: maják nebo LED pásek (stejná deska, role v 0x2000:01).
 * RPDO1 (0x200+id): [scéna, jas 0-255, příznaky (bit0 = restart animace), rezerva]
 * Při ztrátě komunikace přehraje lost_scene (výchozí 11 = fialové stoupající světlo).
 */
#include "app.h"
#include "canopen.h"
#include "led_engine.h"
#include "ws2812.h"

#define FRAME_MS 20u

const uint8_t app_product = PRODUCT_LIGHT;

static nr_config_t *cfg;
static px_t frame[LED_MAX_PIXELS];
static uint32_t last_frame;
static uint32_t identify_until;
static bool identifying;
static bool comm;
static uint8_t last_brightness = 255;

static void update_override(uint32_t now)
{
    if (identifying) {
        led_set_override(SCENE_IDENTIFY, now);
    } else if (!comm) {
        led_set_override(cfg->lost_scene, now);
    } else {
        led_set_override(0xFF, now);
    }
}

void app_init(nr_config_t *c, uint32_t now)
{
    cfg = c;
    ws_init();
    led_init(cfg, now);
    update_override(now);
}

void app_comm(bool ok, uint32_t now)
{
    comm = ok;
    update_override(now);
}

void app_rpdo(uint8_t n, const uint8_t *d, uint8_t len, uint32_t now)
{
    if (n != 1 || len < 2) {
        return;
    }
    uint8_t flags = len >= 3 ? d[2] : 0;
    last_brightness = d[1];
    led_set_scene(d[0], d[1], (flags & 1u) != 0, now);
}

void app_sync(uint32_t now)
{
    led_on_sync(now);
}

void app_identify(uint16_t seconds, uint32_t now)
{
    identifying = seconds != 0;
    identify_until = now + seconds * 1000u;
    update_override(now);
}

void app_poll(uint32_t now, bool comm_ok)
{
    (void)comm_ok;
    if (identifying && (int32_t)(now - identify_until) >= 0) {
        identifying = false;
        update_override(now);
    }
#ifdef NR_COLORTEST
    /*
     * Test pořadí barev: 4 kroky po 2 s, dokola. V kroku k (1..4) svítí
     * prvních k segmentů jen k-tým bajtem pixelu na drátě. Barva v kroku k
     * = barva, kterou pásek čte z k-tého bajtu.
     */
    if (now - last_frame >= FRAME_MS && !ws_busy()) {
        unsigned k = (now / 2000u) % 4u;
        uint16_t order = 0x1111u & (uint16_t)~(0xFu << (12u - 4u * k));
        uint16_t n = cfg->pixel_count < LED_MAX_PIXELS ? cfg->pixel_count : LED_MAX_PIXELS;
        for (uint16_t i = 0; i < n; ++i) {
            frame[i] = (px_t){ i <= k ? 120u : 0u, 0, 0, 0 };
        }
        if (ws_show(frame, n, PIXEL_RGBW, order)) {
            last_frame = now;
        }
    }
    return;
#endif
    if (now - last_frame >= FRAME_MS && !ws_busy()) {
        uint16_t n = led_render(frame, now);
        if (ws_show(frame, n, cfg->pixel_type, cfg->color_order)) {
            last_frame = now;
        }
    }
}

void app_shutdown(void)
{
    /* zhasnout, ať během nahrávání nezůstane svítit starý stav stroje */
    static const px_t dark[LED_MAX_PIXELS];
    while (ws_busy()) {
    }
    (void)ws_show(dark, LED_MAX_PIXELS, cfg->pixel_type, cfg->color_order);
    while (ws_busy()) {
    }
}

uint32_t app_od_status(uint8_t sub, uint32_t *value, uint8_t *size)
{
    switch (sub) {
    case 0: *value = 2; *size = 1; return 0;
    case 1: *value = led_current_scene(); *size = 1; return 0;
    case 2: *value = last_brightness; *size = 1; return 0;
    default: return SDO_ABORT_NO_SUB;
    }
}

void app_preview(uint8_t scene, uint16_t timeout_s, uint32_t now)
{
    led_set_preview(scene, timeout_s, now);
}

uint8_t app_preview_scene(void)
{
    return led_preview();
}

uint8_t app_switch_state(void) { return 0; }
bool app_switch_set(uint8_t mask, uint8_t values) { (void)mask; (void)values; return false; }
