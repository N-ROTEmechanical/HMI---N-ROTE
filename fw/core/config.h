/* Trvalá konfigurace modulu (ukládá se do flash, mění se přes SDO). */
#ifndef NR_CONFIG_H
#define NR_CONFIG_H
#include <stdint.h>
#include "fx.h"

#define NR_VENDOR_ID        0x4E524F54u   /* "NROT" */
#define FW_VERSION_MAJOR    0u
#define FW_VERSION_MINOR    1u
#define NR_CONFIG_MAGIC     0x4E52434Fu   /* "NRCO" */
#define NR_CONFIG_VERSION   3u   /* 3: 32 scén, popis efektu z editoru, střídání bez komunikace */
#define RGBW(r, g, b, w) (((uint32_t)(r) << 24) | ((uint32_t)(g) << 16) | ((uint32_t)(b) << 8) | (uint32_t)(w))

enum { PRODUCT_LIGHT = 1, PRODUCT_BUTTON = 2, PRODUCT_TOUCH = 3 };
enum { ROLE_BEACON = 0, ROLE_STRIP = 1, ROLE_RING = 2 };
enum { PIXEL_RGB = 0, PIXEL_RGBW = 1 };

/* LSS / CiA 305 tabulka přenosových rychlostí. */
enum { BITRATE_1000K = 0, BITRATE_800K = 1, BITRATE_500K = 2, BITRATE_250K = 3, BITRATE_125K = 4 };

#define NODE_ID_UNCONFIGURED 0xFFu
#define NR_SCENES           32u
#define NR_SCENES_LO        16u   /* scény 0–15 na původním místě (v2) */

/* Světelné scény podle stavu stroje (kontrakt s reTerminalem). */
enum {
    SCENE_OFF = 0, SCENE_READY = 1, SCENE_RUN = 2, SCENE_FINISHING = 3,
    SCENE_MATERIAL = 4, SCENE_WARNING = 5, SCENE_FAULT = 6, SCENE_TSTOP = 7,
    SCENE_ESTOP = 8, SCENE_HOMING = 9, SCENE_MANUAL = 10, SCENE_NO_COMM = 11,
    SCENE_IDENTIFY = 12,
};

enum {
    ANIM_OFF = 0,
    ANIM_SOLID = 1,      /* color1 */
    ANIM_BREATHE = 2,    /* plynule color2 -> color1 -> color2 za period_ms */
    ANIM_BLINK = 3,      /* color1 / color2, param = střída v % (0 = 50 %) */
    ANIM_CHASE = 4,      /* běžící světlo color1 na pozadí color2, param = šířka v px */
    ANIM_ALTERNATE = 5,  /* polovina color1, polovina color2, prohození po půl periody */
    ANIM_WAVE = 6,       /* světlo s dozvukem stoupá vzhůru, opakuje se každých param px
                            (výchozí 9 = jedno patro majáku), funguje na libovolné délce */
    ANIM_SHOW = 7,       /* bez komunikace: střídá efekty a barvy (fialová, purpurová,
                            levandulová) po 6 s, vždy aspoň 2 patra na plný jas; param = patra */
    ANIM_COUNT,
    ANIM_FX = 10,        /* efekt z editoru, popis v cfg->fx[n] (fx.c) */
};

/* Popis efektu z editoru (24 B, little endian), společný s panelem: fx.h / fx.c. */
typedef fx_t nr_fx_t;
_Static_assert(sizeof(nr_fx_t) == 24, "nr_fx_t musí mít 24 B");

typedef struct {
    uint32_t color1;     /* 0xRRGGBBWW */
    uint32_t color2;     /* 0xRRGGBBWW */
    uint16_t period_ms;
    uint8_t anim;
    uint8_t param;
} nr_scene_t;

/*
 * Pevná smlouva se zavaděčem, který se přes CAN nemění: magic, size, sequence,
 * node_id a bitrate zůstávají na stejném místě a CRC32 je vždy poslední 4 bajty.
 * Zbytek struktury lze měnit (zvýšit NR_CONFIG_VERSION).
 */
typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t size;
    uint32_t sequence;

    /* CANopen */
    uint8_t node_id;            /* 1..127, 0xFF = nekonfigurováno (LSS) */
    uint8_t bitrate;            /* BITRATE_* */
    uint16_t hb_producer_ms;    /* 0x1017 */
    uint32_t hb_consumer;       /* 0x1016:01 (node << 16) | timeout_ms */

    /* LED (light + touch) */
    uint8_t role;               /* ROLE_* */
    uint8_t pixel_type;         /* PIXEL_RGB / PIXEL_RGBW */
    uint16_t pixel_count;
    uint16_t color_order;       /* 4 nibbly, nejvyšší = první na drátě; 0=R 1=G 2=B 3=W */
    uint8_t max_brightness;     /* strop jasu 0..255 (proud pásku) */
    uint8_t lost_scene;         /* scéna při ztrátě komunikace */
    uint8_t lit_pixels;         /* maják: svítí jen horních N pixelů (0 = všechny) */
    uint8_t btn_modes;          /* CAN-button: režim IN1–4 po 2 bitech (BTN_MODE_*) */
    uint8_t btn_toggle_keep;    /* CAN-button: 1 = vypínače drží stav i bez komunikace */
    uint8_t reserved0;
    nr_scene_t scenes[NR_SCENES_LO];

    /* CAN-button */
    uint8_t debounce_ms;
    uint8_t lamp_max_pct;       /* strop střídy lamp 0..100 % */
    uint16_t hold_ms;           /* práh dlouhého stisku */
    uint16_t tpdo_period_ms;    /* periodické TPDO1 (button i touch) */
    uint16_t tpdo_inhibit_ms;   /* min. rozestup TPDO (touch, 40 ms = 25/s) */

    /* CAN-TOUCH */
    uint16_t touch_threshold;   /* min. rozdílový čítač pro dotyk segmentu */
    uint8_t steps_per_rev;      /* počet kroků na otáčku */
    uint8_t led_feedback;       /* 1 = zvýraznit LED pod prstem */
    uint8_t led_reverse;        /* 1 = LED číslované proti směru hodin */
    uint8_t led_offset;         /* index LED na 12 h */
    uint16_t tap_max_ms;        /* max. délka ťuknutí na střed */

    /* od verze 3 */
    nr_scene_t scenes_hi[NR_SCENES - NR_SCENES_LO];   /* scény 16–31 */
    nr_fx_t fx[NR_SCENES];      /* popis efektu pro scény s anim = ANIM_FX */
    uint32_t show_mask;         /* 2400:05 střídání scén bez komunikace (0 = lost_scene) */
    uint16_t show_slot_ms;      /* 2400:06 doba jednoho efektu */
    uint16_t reserved1;

    uint32_t crc;               /* CRC32 všech předchozích bajtů */
} nr_config_t;

static inline nr_scene_t *config_scene(nr_config_t *c, unsigned n)
{
    return n < NR_SCENES_LO ? &c->scenes[n] : &c->scenes_hi[(n - NR_SCENES_LO) % (NR_SCENES - NR_SCENES_LO)];
}
static inline const nr_scene_t *config_scene_c(const nr_config_t *c, unsigned n)
{
    return n < NR_SCENES_LO ? &c->scenes[n] : &c->scenes_hi[(n - NR_SCENES_LO) % (NR_SCENES - NR_SCENES_LO)];
}

void config_defaults(nr_config_t *c, uint8_t product);
/* Vrátí scénu n (i popis efektu) na výchozí. */
void config_default_scene(nr_config_t *c, uint8_t product, unsigned n);
uint32_t config_crc(const nr_config_t *c);
int config_valid(const nr_config_t *c);
/* Platná konfigurace libovolné verze (čte až 2 kB od adresy c). */
int config_raw_valid(const void *c);

/* Oprava uložených hodnot ze starších verzí FW. */
void config_upgrade(nr_config_t *c, uint8_t product);

#endif
