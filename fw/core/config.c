#include "config.h"
#include <stddef.h>
#include <string.h>
#include "crc.h"

#define RGBW(r, g, b, w) (((uint32_t)(r) << 24) | ((uint32_t)(g) << 16) | ((uint32_t)(b) << 8) | (uint32_t)(w))

/* Výchozí scény. Barvy podle konvence N-ROTE: zelená chod, modrá materiál,
 * žlutá neblokační chyba, červená blokační chyba. Vše jde přepsat přes SDO 0x21nn. */
static const nr_scene_t default_scenes[NR_SCENES] = {
    [SCENE_OFF]       = { 0, 0, 1000, ANIM_OFF, 0 },
    [SCENE_READY]     = { RGBW(0, 255, 0, 0), RGBW(0, 40, 0, 0), 3000, ANIM_BREATHE, 0 },
    [SCENE_RUN]       = { RGBW(0, 255, 0, 0), 0, 1000, ANIM_SOLID, 0 },
    [SCENE_FINISHING] = { RGBW(0, 255, 0, 0), 0, 1000, ANIM_BLINK, 50 },
    [SCENE_MATERIAL]  = { RGBW(0, 0, 255, 0), RGBW(0, 0, 40, 0), 2000, ANIM_BREATHE, 0 },
    [SCENE_WARNING]   = { RGBW(255, 180, 0, 0), 0, 1000, ANIM_SOLID, 0 },
    [SCENE_FAULT]     = { RGBW(255, 0, 0, 0), 0, 800, ANIM_BLINK, 50 },
    [SCENE_TSTOP]     = { RGBW(255, 0, 0, 0), 0, 1000, ANIM_SOLID, 0 },
    [SCENE_ESTOP]     = { RGBW(255, 0, 0, 0), 0, 300, ANIM_BLINK, 50 },
    [SCENE_HOMING]    = { RGBW(0, 0, 0, 255), RGBW(0, 0, 0, 20), 1500, ANIM_CHASE, 3 },
    [SCENE_MANUAL]    = { RGBW(0, 0, 0, 180), 0, 1000, ANIM_SOLID, 0 },
    /* Bez komunikace: fialové světlo stoupá po patrech přes slabě fialové pozadí.
     * Fialová se nepoplete s barvami stavů stroje. */
    [SCENE_NO_COMM]   = { RGBW(160, 0, 255, 0), RGBW(16, 0, 26, 0), 1200, ANIM_WAVE, 9 },
    [SCENE_IDENTIFY]  = { RGBW(255, 255, 255, 0), 0, 250, ANIM_BLINK, 50 },  /* RGB bílá, ať jde i na prstenci touch */
    [13]              = { RGBW(0, 255, 255, 0), 0, 1000, ANIM_SOLID, 0 },
    [14]              = { RGBW(255, 255, 255, 0), 0, 1000, ANIM_SOLID, 0 },
    [15]              = { RGBW(255, 0, 0, 0), RGBW(0, 0, 255, 0), 1000, ANIM_ALTERNATE, 0 },
};

void config_defaults(nr_config_t *c, uint8_t product)
{
    memset(c, 0, sizeof *c);
    c->magic = NR_CONFIG_MAGIC;
    c->version = NR_CONFIG_VERSION;
    c->size = (uint16_t)sizeof *c;
    c->node_id = NODE_ID_UNCONFIGURED;
    c->bitrate = BITRATE_500K;
    c->hb_producer_ms = 250;
    c->hb_consumer = (1u << 16) | 750u;   /* reTerminal = node 1, timeout 750 ms */

    memcpy(c->scenes, default_scenes, sizeof default_scenes);
    c->lost_scene = SCENE_NO_COMM;
    c->max_brightness = 255;

    switch (product) {
    case PRODUCT_LIGHT:
        c->role = ROLE_STRIP;
        c->pixel_type = PIXEL_RGBW;       /* McLED ML-129-007-90, WS2814F */
        c->pixel_count = 50;
        c->color_order = 0x3012;          /* W,R,G,B – ověřeno na WS2814F (McLED) 2026-12-30 */
        c->max_brightness = 160;          /* strop kvůli proudu 50 px na 24 V */
        break;
    case PRODUCT_TOUCH:
        c->role = ROLE_RING;
        c->pixel_type = PIXEL_RGB;        /* WS2812B-2020 */
        c->pixel_count = 20;
        c->color_order = 0x1023;          /* G,R,B */
        c->max_brightness = 120;
        break;
    default:
        break;
    }
    c->debounce_ms = 20;
    c->lamp_max_pct = 100;
    c->hold_ms = 800;
    c->tpdo_period_ms = 100;
    c->tpdo_inhibit_ms = 40;
    c->touch_threshold = 60;
    c->steps_per_rev = 24;
    c->led_feedback = 1;
    c->led_reverse = 0;
    c->led_offset = 0;
    c->tap_max_ms = 400;
    c->crc = config_crc(c);
}

uint32_t config_crc(const nr_config_t *c)
{
    return crc32(c, offsetof(nr_config_t, crc));
}

int config_valid(const nr_config_t *c)
{
    return c->magic == NR_CONFIG_MAGIC && c->version == NR_CONFIG_VERSION
        && c->size == sizeof *c && c->crc == config_crc(c);
}

void config_upgrade(nr_config_t *c, uint8_t product)
{
    /* Původní neověřený výchozí R,G,B,W (0x0123) na WS2814F svítil špatně. */
    if (product == PRODUCT_LIGHT && c->pixel_type == PIXEL_RGBW && c->color_order == 0x0123u) {
        c->color_order = 0x3012u;
    }
}
