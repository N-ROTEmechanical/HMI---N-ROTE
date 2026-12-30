/*
 * CAN-TOUCH V5.5: kapacitní kolečko (CY8CMBR3116 přes I2C, polling) a prstenec 20x WS2812B.
 *
 * TPDO1 (0x180+id), 5 B, při změně (nejvýš 25x/s) a každých 100 ms:
 *   [úhel lo, úhel hi (0-359, 0xFFFF = bez dotyku), příznaky, kroky i8, ťuknutí u8]
 *   příznaky: bit0 segmenty, bit1 střed, bit2 voda/GUARD (čeká na uvolnění), bit3 chyba snímače
 * RPDO1 (0x200+id): scéna prstence, stejně jako CAN-light.
 * NENÍ bezpečnostní funkce. Pohyb stroje vždy rozhoduje PLC.
 */
#include "app.h"
#include "canopen.h"
#include "cy8cmbr3116.h"
#include "hw.h"
#include "i2c.h"
#include "led_engine.h"
#include "pinout.h"
#include "touch_logic.h"
#include "ws2812.h"

#define FRAME_MS   20u
#define SAMPLE_MS  20u
#define RETRY_MS   2000u

const uint8_t app_product = PRODUCT_TOUCH;

static nr_config_t *cfg;
static px_t frame[LED_MAX_PIXELS];
static touch_state_t ts;
static cy8_data_t raw;
static bool comm, identifying, chip_ok, tpdo_pending = true;
static uint32_t identify_until, last_frame, last_sample, last_tpdo, last_retry, i2c_errors;
static const uint8_t ring_cs[8] = TOUCH_RING_CS;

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
    i2c_init();
    hw_delay_ms(20);                 /* TI2CBOOT po zapnutí */
    chip_ok = cy8_configure();
    if (!chip_ok) {
        uint8_t mfr[5] = { 1, 0, 0, 0, 0 };
        co_emcy(EMCY_DEVICE_HW, mfr);
    }
    touch_init(&ts);
    last_retry = now;
}

void app_comm(bool ok, uint32_t now)
{
    comm = ok;
    tpdo_pending = true;
    update_override(now);
}

void app_rpdo(uint8_t n, const uint8_t *d, uint8_t len, uint32_t now)
{
    if (n != 1 || len < 2) {
        return;
    }
    uint8_t flags = len >= 3 ? d[2] : 0;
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

static void sample(uint32_t now)
{
    bool fault = !chip_ok;
    if (chip_ok && !cy8_read(&raw)) {
        ++i2c_errors;
        fault = true;
        chip_ok = false;
        uint8_t mfr[5] = { 2, 0, 0, 0, 0 };
        co_emcy(EMCY_DEVICE_HW, mfr);
        last_retry = now;
    }
    if (!chip_ok && now - last_retry >= RETRY_MS) {
        last_retry = now;
        chip_ok = cy8_configure();
        if (chip_ok) {
            co_emcy(EMCY_RESET, 0);
        }
    }
    uint16_t ring[8] = { 0 };
    uint16_t center = 0, guard = 0;
    if (!fault) {
        for (unsigned i = 0; i < 8u; ++i) {
            ring[i] = raw.diff[ring_cs[i]];
        }
        center = raw.diff[TOUCH_CENTER_CS];
        guard = raw.diff[TOUCH_GUARD_CS];
        if (raw.buttons & (1u << TOUCH_GUARD_CS)) {
            guard = cfg->touch_threshold;
        }
    }
    touch_cfg_t tc = { cfg->touch_threshold, cfg->steps_per_rev, cfg->tap_max_ms };
    if (touch_update(&ts, ring, center, guard, fault, now, &tc)) {
        tpdo_pending = true;
    }
}

static void overlay_feedback(uint16_t n)
{
    if (!cfg->led_feedback || !(ts.flags & TF_RING) || n == 0) {
        return;
    }
    uint32_t pos = (ts.angle * n + 180u) / 360u % n;
    uint32_t idx = cfg->led_reverse ? (cfg->led_offset + n - pos) % n : (cfg->led_offset + pos) % n;
    px_t hi = { 255, 255, 255, 0 };
    frame[idx] = led_scale(hi, cfg->max_brightness);
    frame[(idx + 1u) % n] = led_mix(frame[(idx + 1u) % n], frame[idx], 96);
    frame[(idx + n - 1u) % n] = led_mix(frame[(idx + n - 1u) % n], frame[idx], 96);
}

void app_poll(uint32_t now, bool comm_ok)
{
    (void)comm_ok;
    if (identifying && (int32_t)(now - identify_until) >= 0) {
        identifying = false;
        update_override(now);
    }
    if (now - last_sample >= SAMPLE_MS) {
        last_sample = now;
        sample(now);
    }
    bool periodic = now - last_tpdo >= cfg->tpdo_period_ms;
    bool allowed = now - last_tpdo >= cfg->tpdo_inhibit_ms;
    if ((tpdo_pending && allowed) || periodic) {
        uint8_t d[5];
        touch_tpdo(&ts, d);
        if (co_tpdo(1, d, 5) || !comm) {
            tpdo_pending = false;
            last_tpdo = now;
        }
    }
    if (now - last_frame >= FRAME_MS && !ws_busy()) {
        uint16_t n = led_render(frame, now);
        overlay_feedback(n);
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
    *size = 2;
    switch (sub) {
    case 0: *value = 12; *size = 1; return 0;
    case 1: *value = ts.angle; return 0;
    case 2: *value = ts.flags; *size = 1; return 0;
    case 3: *value = chip_ok; *size = 1; return 0;
    case 4: *value = i2c_errors; *size = 4; return 0;
    /* 5..12: surové rozdílové čítače segmentů E2,E3,E6,E9,E8,E7,E4,E1 (po směru hodin) */
    default:
        if (sub >= 5 && sub <= 12) {
            *value = raw.diff[ring_cs[sub - 5]];
            return 0;
        }
        return SDO_ABORT_NO_SUB;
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
