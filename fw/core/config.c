#include "config.h"
#include <stddef.h>
#include <string.h>
#include "crc.h"
#include "ecc.h"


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
    [SCENE_NO_COMM]   = { RGBW(150, 0, 255, 0), 0, 6000, ANIM_SHOW, 9 },
    [SCENE_IDENTIFY]  = { RGBW(255, 255, 255, 0), 0, 250, ANIM_BLINK, 50 },  /* RGB bílá, ať jde i na prstenci touch */
    [13]              = { RGBW(0, 255, 255, 0), 0, 1000, ANIM_SOLID, 0 },
    [14]              = { RGBW(255, 255, 255, 0), 0, 1000, ANIM_SOLID, 0 },
    [15]              = { RGBW(255, 0, 0, 0), RGBW(0, 0, 255, 0), 1000, ANIM_ALTERNATE, 0 },
    /* 16–31: volné pro vlastní efekty, výchozí fialová vlna */
    [16 ... 31]       = { RGBW(150, 0, 255, 0), RGBW(15, 0, 25, 0), 1500, ANIM_WAVE, 9 },
};

/* výchozí popis efektu z editoru: fialová vlna, 2 patra naplno */
static const nr_fx_t default_fx = {
    .type = FX_RUN, .dir = 0, .width = 2, .smooth = 60, .bright = 100, .base = 5, .colors = 1,
    .period = 1500, .uses = 0, .color = { RGBW(150, 0, 255, 0), 0, 0 },
};

static void default_scenes_hi(nr_config_t *c)
{
    memcpy(c->scenes_hi, &default_scenes[NR_SCENES_LO], sizeof c->scenes_hi);
    for (unsigned i = 0; i < NR_SCENES; ++i) {
        c->fx[i] = default_fx;
    }
    c->show_mask = 0;
    c->show_slot_ms = 6000;
}

void config_default_scene(nr_config_t *c, uint8_t product, unsigned n)
{
    (void)product;
    if (n >= NR_SCENES) {
        return;
    }
    *config_scene(c, n) = default_scenes[n];
    c->fx[n] = default_fx;
}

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

    memcpy(c->scenes, default_scenes, sizeof c->scenes);
    default_scenes_hi(c);
    c->lost_scene = SCENE_NO_COMM;
    c->max_brightness = 255;

    switch (product) {
    case PRODUCT_LIGHT:
        c->role = ROLE_STRIP;
        c->pixel_type = PIXEL_RGBW;       /* McLED ML-129-007-90, WS2814F */
        c->pixel_count = 50;
        c->color_order = 0x3012;          /* W,R,G,B – ověřeno na WS2814F (McLED) 2026-12-30 */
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
    uint32_t m = ecc_mark();
    int ok = c->magic == NR_CONFIG_MAGIC && c->version == NR_CONFIG_VERSION
        && c->size == sizeof *c && c->crc == config_crc(c);
    return ok && ecc_clean_since(m);
}

_Static_assert(offsetof(nr_config_t, magic) == 0 && offsetof(nr_config_t, size) == 6
               && offsetof(nr_config_t, sequence) == 8 && offsetof(nr_config_t, node_id) == 12
               && offsetof(nr_config_t, bitrate) == 13
               && offsetof(nr_config_t, crc) == sizeof(nr_config_t) - 4, "rozbitá smlouva se zavaděčem");

int config_raw_valid(const void *p)
{
    uint32_t m0 = ecc_mark();
    const nr_config_t *c = p;
    if (c->magic != NR_CONFIG_MAGIC || c->size < 20u || c->size > 2048u || (c->size & 3u)
        || !ecc_clean_since(m0)) {
        return 0;
    }
    uint32_t m = m0;
    uint32_t crc;
    memcpy(&crc, (const uint8_t *)p + c->size - 4u, 4);
    int ok = crc == crc32(p, c->size - 4u);
    return ok && ecc_clean_since(m);
}

void config_upgrade(nr_config_t *c, uint8_t product)
{
    /* hlídání terminálu nesmí být vypnuté (starší FW přijal 0) */
    uint32_t hb_node = (c->hb_consumer >> 16) & 0xFFu, hb_ms = c->hb_consumer & 0xFFFFu;
    if ((c->hb_consumer >> 24) || hb_node < 1u || hb_node > 127u || hb_ms < 200u || hb_ms > 10000u) {
        c->hb_consumer = (1u << 16) | 750u;
    }
    if (c->hb_producer_ms < 50u || c->hb_producer_ms > 10000u) {
        c->hb_producer_ms = 250;
    }
    if (c->version == 2u) {
        /* v2 končila parametry touch + CRC; nové položky jsou za nimi */
        default_scenes_hi(c);
        c->version = NR_CONFIG_VERSION;
        c->size = (uint16_t)sizeof *c;
    }
    if (c->bitrate != BITRATE_1000K && c->bitrate != BITRATE_500K
        && c->bitrate != BITRATE_250K && c->bitrate != BITRATE_125K) {
        c->bitrate = BITRATE_500K;
    }
    /* Původní neověřený výchozí R,G,B,W (0x0123) na WS2814F svítil špatně. */
    if (product == PRODUCT_LIGHT && c->pixel_type == PIXEL_RGBW && c->color_order == 0x0123u) {
        c->color_order = 0x3012u;
    }
}
