#include <stddef.h>
#include <stdlib.h>
/* Testy logiky firmware na PC: CANopen/LSS/SDO, LED engine, tlačítka, dotyk, CY8 konfigurace. */
#include <string.h>
#include "button_logic.h"
#include "canopen.h"
#include "crc.h"
#include "cy8cmbr3116.h"
#include "led_engine.h"
#include "test.h"
#include "touch_logic.h"
#include "ws2812.h"

int test_failures, test_checks;

/* ---------- mock platformy ---------- */
typedef struct { uint16_t id; uint8_t len; uint8_t d[8]; } frame_t;
static frame_t sent[64];
static int nsent;
static nr_config_t cfg;
static int stores, rpdos, syncs, comm_events;
static bool last_comm;
static uint8_t last_rpdo[8];

bool co_hw_send(uint16_t id, const uint8_t *d, uint8_t len)
{
    if (nsent < 64) {
        sent[nsent].id = id;
        sent[nsent].len = len;
        memcpy(sent[nsent].d, d, len);
        nsent++;
    }
    return true;
}
static uint32_t bitrate_switches;
void co_hw_set_bitrate(uint8_t b) { (void)b; ++bitrate_switches; }
void co_hook_reset_node(void) {}
bool co_hook_store(void) { stores++; return true; }
void co_hook_restore_defaults(void) { config_defaults(&cfg, PRODUCT_LIGHT); }
void co_hook_rpdo(uint8_t n, const uint8_t *d, uint8_t len, uint32_t now)
{
    (void)n; (void)now; rpdos++; memcpy(last_rpdo, d, len);
}
void co_hook_sync(uint32_t now) { (void)now; syncs++; }
void co_hook_comm(bool ok, uint32_t now) { (void)now; comm_events++; last_comm = ok; }
uint32_t co_hook_od_read(uint16_t i, uint8_t s, uint32_t *v, uint8_t *z) { (void)i; (void)s; (void)v; (void)z; return SDO_ABORT_NO_OBJECT; }
uint32_t co_hook_od_write(uint16_t i, uint8_t s, uint32_t v, uint8_t z) { (void)i; (void)s; (void)v; (void)z; return SDO_ABORT_NO_OBJECT; }

/* náhrada NMI při chybě ECC: další kontrola obsahu flash uvidí chybu */
volatile uint32_t flash_ecc_errors;
int ecc_inject;
uint32_t ecc_mark(void) { return flash_ecc_errors; }
bool ecc_clean_since(uint32_t mark)
{
    if (ecc_inject) {
        ecc_inject = 0;
        ++flash_ecc_errors;
    }
    return flash_ecc_errors == mark;
}

static void rx(uint16_t id, const uint8_t *d, uint8_t len, uint32_t now) { co_rx(id, d, len, now); }
static frame_t *find_sent(uint16_t id)
{
    for (int i = nsent - 1; i >= 0; --i) if (sent[i].id == id) return &sent[i];
    return NULL;
}

/* ---------- LSS fastscan: simulace mastera (CiA 305) ---------- */
static bool fastscan_ack(uint32_t idn, uint8_t bit, uint8_t sub, uint8_t next, uint32_t now)
{
    uint8_t d[8] = { 0x51, (uint8_t)idn, (uint8_t)(idn >> 8), (uint8_t)(idn >> 16), (uint8_t)(idn >> 24), bit, sub, next };
    nsent = 0;
    rx(COB_LSS_RX, d, 8, now);
    return nsent == 1 && sent[0].id == COB_LSS_TX && sent[0].d[0] == 0x4F;
}

static void test_lss_and_nmt(void)
{
    config_defaults(&cfg, PRODUCT_LIGHT);
    co_init_t init = { PRODUCT_LIGHT, 0xA1B2C3D4u, &cfg };
    nsent = 0;
    co_init(&init, 0);
    co_poll(0);
    CHECK_EQ(nsent, 0);                       /* bez adresy mlčí */
    CHECK_EQ(co_node_id(), NODE_ID_UNCONFIGURED);

    /* fastscan – master zjistí všechna 4 čísla identity bit po bitu */
    CHECK(fastscan_ack(0, 0x80, 0, 0, 1));
    uint32_t id[4];
    for (uint8_t sub = 0; sub < 4; ++sub) {
        uint32_t v = 0;
        for (int bit = 31; bit >= 0; --bit) {
            if (!fastscan_ack(v, (uint8_t)bit, sub, sub, 2)) {
                v |= 1u << bit;
            }
        }
        id[sub] = v;
        uint8_t next = (uint8_t)((sub + 1) & 3);
        CHECK(fastscan_ack(v, 0, sub, next, 3));
    }
    CHECK_EQ(id[0], NR_VENDOR_ID);
    CHECK_EQ(id[1], PRODUCT_LIGHT);
    CHECK_EQ(id[3], 0xA1B2C3D4u);
    CHECK_EQ(co_lss_state(), LSS_CONFIGURATION);

    /* přidělit node-ID 21 a uložit */
    uint8_t cfgid[8] = { 0x11, 21 };
    nsent = 0;
    rx(COB_LSS_RX, cfgid, 8, 4);
    CHECK_EQ(sent[0].d[0], 0x11);
    CHECK_EQ(sent[0].d[1], 0);
    uint8_t store[8] = { 0x17 };
    rx(COB_LSS_RX, store, 8, 5);
    CHECK_EQ(stores, 1);
    CHECK_EQ(cfg.node_id, 21);
    CHECK_EQ(cfg.bitrate, BITRATE_500K);      /* bez LSS 0x13 rychlost zůstává */
    /* aktivace rychlosti bez nastavení nic nepřepne */
    uint8_t act[8] = { 0x15, 10, 0 };
    rx(COB_LSS_RX, act, 8, 5);
    uint32_t sw0 = bitrate_switches;
    co_poll(100);
    CHECK_EQ(bitrate_switches, sw0);
    /* neplatná uložená rychlost -> 500k */
    {
        nr_config_t bad = cfg;
        bad.bitrate = 7;
        config_upgrade(&bad, PRODUCT_LIGHT);
        CHECK_EQ(bad.bitrate, BITRATE_500K);
    }
    uint8_t waiting[8] = { 0x04, 0 };
    rx(COB_LSS_RX, waiting, 8, 6);
    CHECK_EQ(co_node_id(), 21);

    /* boot-up a samostatný start */
    nsent = 0;
    co_poll(10);
    frame_t *boot = find_sent(0x700 + 21);
    CHECK(boot && boot->len == 1 && boot->d[0] == 0);
    CHECK_EQ(co_nmt_state(), NMT_OPERATIONAL);
    nsent = 0;
    co_poll(260);
    frame_t *hb = find_sent(0x700 + 21);
    CHECK(hb && hb->d[0] == NMT_OPERATIONAL);

    /* fastscan už neodpovídá (má adresu) */
    CHECK(!fastscan_ack(0, 0x80, 0, 0, 270));

    /* selective switch + inquire node-ID */
    uint8_t sel[4][8] = { { 0x40 }, { 0x41 }, { 0x42 }, { 0x43 } };
    for (int i = 0; i < 4; ++i) {
        uint32_t v = id[i];
        sel[i][1] = (uint8_t)v; sel[i][2] = (uint8_t)(v >> 8); sel[i][3] = (uint8_t)(v >> 16); sel[i][4] = (uint8_t)(v >> 24);
    }
    nsent = 0;
    for (int i = 0; i < 4; ++i) rx(COB_LSS_RX, sel[i], 8, 280);
    CHECK(nsent == 1 && sent[0].d[0] == 0x44);
    uint8_t inq[8] = { 0x5E };
    nsent = 0;
    rx(COB_LSS_RX, inq, 8, 281);
    CHECK(nsent == 1 && sent[0].d[1] == 21);
    rx(COB_LSS_RX, waiting, 8, 282);
}

static void sdo(uint8_t cmd, uint16_t idx, uint8_t sub, uint32_t val, uint32_t now)
{
    uint8_t d[8] = { cmd, (uint8_t)idx, (uint8_t)(idx >> 8), sub, (uint8_t)val, (uint8_t)(val >> 8), (uint8_t)(val >> 16), (uint8_t)(val >> 24) };
    nsent = 0;
    rx(COB_SDO_RX + 21, d, 8, now);
}

static uint32_t resp_u32(void) { return sent[0].d[4] | sent[0].d[5] << 8 | sent[0].d[6] << 16 | (uint32_t)sent[0].d[7] << 24; }

static void test_sdo(void)
{
    sdo(0x40, 0x1018, 2, 0, 300);
    CHECK(nsent == 1 && sent[0].id == 0x580 + 21 && sent[0].d[0] == 0x43);
    CHECK_EQ(resp_u32(), PRODUCT_LIGHT);

    sdo(0x2B, 0x2000, 2, 30, 301);             /* zápis u16 */
    CHECK_EQ(sent[0].d[0], 0x60);
    CHECK_EQ(cfg.pixel_count, 30);

    sdo(0x2B, 0x2000, 2, 500, 302);            /* mimo rozsah */
    CHECK_EQ(sent[0].d[0], 0x80);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);

    sdo(0x2F, 0x2000, 2, 10, 303);             /* špatná délka */
    CHECK_EQ(resp_u32(), SDO_ABORT_LENGTH);

    sdo(0x40, 0x5555, 0, 0, 304);
    CHECK_EQ(resp_u32(), SDO_ABORT_NO_OBJECT);

    sdo(0x23, 0x2106, 1, 0x11223344u, 305);    /* barva scény 6 */
    CHECK_EQ(cfg.scenes[6].color1, 0x11223344u);
    sdo(0x40, 0x2106, 1, 0, 306);
    CHECK_EQ(resp_u32(), 0x11223344u);

    int before = stores;
    sdo(0x23, 0x1010, 1, 0x65766173u, 307);    /* "save" */
    CHECK_EQ(stores, before + 1);
    CHECK_EQ(sent[0].d[0], 0x60);

    /* hlídání terminálu nejde vypnout: uzel 1–127, timeout 200–10000 ms, HB > 0 */
    uint32_t hbc = cfg.hb_consumer;
    sdo(0x23, 0x1016, 1, (1u << 16) | 0u, 330);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    sdo(0x23, 0x1016, 1, (0u << 16) | 750u, 331);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    sdo(0x23, 0x1016, 1, (128u << 16) | 750u, 332);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    sdo(0x23, 0x1016, 1, (1u << 16) | 20000u, 333);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    CHECK_EQ(cfg.hb_consumer, hbc);
    sdo(0x23, 0x1016, 1, (2u << 16) | 1000u, 334);
    CHECK_EQ(sent[0].d[0], 0x60);
    CHECK_EQ(cfg.hb_consumer, (2u << 16) | 1000u);
    cfg.hb_consumer = hbc;
    sdo(0x2B, 0x1017, 0, 0, 335);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    CHECK_EQ(cfg.hb_producer_ms, 250);
    {   /* uložené nesmysly ze starší verze se opraví */
        nr_config_t bad;
        config_defaults(&bad, PRODUCT_LIGHT);
        bad.hb_consumer = 0;
        bad.hb_producer_ms = 0;
        config_upgrade(&bad, PRODUCT_LIGHT);
        CHECK_EQ(bad.hb_consumer, (1u << 16) | 750u);
        CHECK_EQ(bad.hb_producer_ms, 250);
    }
    sdo(0x23, 0x1010, 1, 0x65766173u, 336);    /* uložit, ať editor začíná bez změn */

    sdo(0x40, 0x2200, 1, 0, 308);              /* objekt tlačítek na majáku neexistuje */
    CHECK_EQ(resp_u32(), SDO_ABORT_NO_OBJECT);

    /* editor: po uložení nic neuloženého, zápis scény = neuložená změna */
    sdo(0x40, 0x2400, 4, 0, 309);
    CHECK_EQ(sent[0].d[4], 0);
    /* popis efektu scény 20 (24 B v šesti u32, :15 převezme najednou) */
    nr_fx_t f = { FX_BOUNCE, 1, 3, 40, 80, 10, 2, 0, 2000, 0x1234, { 0x11223344u, 0x55667788u, 0 } };
    uint32_t w[6];
    memcpy(w, &f, sizeof f);
    for (int i = 0; i < 5; ++i) {
        sdo(0x23, 0x2114, (uint8_t)(0x10 + i), w[i], 310);
        CHECK_EQ(sent[0].d[0], 0x60);
    }
    CHECK(config_scene(&cfg, 20)->anim != ANIM_FX);   /* zatím nepřevzato */
    sdo(0x23, 0x2114, 0x15, w[5], 311);
    CHECK_EQ(sent[0].d[0], 0x60);
    CHECK_EQ(config_scene(&cfg, 20)->anim, ANIM_FX);
    CHECK(memcmp(&cfg.fx[20], &f, sizeof f) == 0);
    sdo(0x40, 0x2114, 0x13, 0, 312);
    CHECK_EQ(resp_u32(), w[3]);
    sdo(0x40, 0x2400, 4, 0, 313);
    CHECK_EQ(sent[0].d[4], 1);
    /* neplatný typ efektu */
    w[0] = (w[0] & ~0xFFu) | 99u;
    sdo(0x23, 0x2114, 0x10, w[0], 314);
    sdo(0x23, 0x2114, 0x15, w[5], 315);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    /* střídání bez komunikace */
    sdo(0x23, 0x2400, 5, (1u << 11) | (1u << 20), 316);
    CHECK_EQ(cfg.show_mask, (1u << 11) | (1u << 20));
    sdo(0x2B, 0x2400, 6, 100, 317);
    CHECK_EQ(resp_u32(), SDO_ABORT_RANGE);
    sdo(0x2B, 0x2400, 6, 4000, 318);
    CHECK_EQ(cfg.show_slot_ms, 4000);
    /* scéna 31 existuje, 32 ne; obnova výchozí scény */
    sdo(0x23, 0x211F, 1, 0xABCDEF00u, 319);
    CHECK_EQ(config_scene(&cfg, 31)->color1, 0xABCDEF00u);
    sdo(0x2F, 0x211F, 6, 1, 320);
    CHECK(config_scene(&cfg, 31)->color1 != 0xABCDEF00u);
    sdo(0x40, 0x2120, 1, 0, 321);
    CHECK_EQ(resp_u32(), SDO_ABORT_NO_OBJECT);
    sdo(0x23, 0x1010, 1, 0x65766173u, 322);
    sdo(0x40, 0x2400, 4, 0, 323);
    CHECK_EQ(sent[0].d[4], 0);
    cfg.show_mask = 0;
}

static void test_config_v2_upgrade(void)
{
    /* konfigurace verze 2 (16 scén, bez editoru) se převede a adresa zůstane */
    static uint8_t img[2048];
    nr_config_t d;
    config_defaults(&d, PRODUCT_LIGHT);
    d.node_id = 10;
    d.bitrate = BITRATE_500K;
    d.scenes[3].color1 = 0x01020304u;
    uint32_t v2size = (uint32_t)offsetof(nr_config_t, scenes_hi) + 4u;
    d.version = 2;
    d.size = (uint16_t)v2size;
    memset(img, 0xFF, sizeof img);
    memcpy(img, &d, v2size - 4u);
    uint32_t crc = crc32(img, v2size - 4u);
    memcpy(img + v2size - 4u, &crc, 4);
    CHECK(config_raw_valid(img));
    nr_config_t c;
    memset(&c, 0, sizeof c);
    memcpy(&c, img, v2size);
    CHECK(!config_valid(&c));
    /* dvojitá chyba ECC při čtení stránky: platný obsah se přesto odmítne */
    ecc_inject = 1;
    CHECK(!config_raw_valid(img));
    CHECK(config_raw_valid(img));                  /* bez chyby zase platí */
    config_upgrade(&c, PRODUCT_LIGHT);
    CHECK_EQ(c.version, NR_CONFIG_VERSION);
    CHECK_EQ(c.size, sizeof c);
    CHECK_EQ(c.node_id, 10);
    CHECK_EQ(c.scenes[3].color1, 0x01020304u);
    CHECK_EQ(config_scene(&c, 20)->anim, ANIM_WAVE);
    CHECK_EQ(c.fx[5].type, FX_RUN);
    CHECK_EQ(c.show_slot_ms, 6000);
    c.crc = config_crc(&c);
    CHECK(config_valid(&c));
}

static void test_editor_render(void)
{
    nr_config_t c;
    config_defaults(&c, PRODUCT_LIGHT);
    c.role = ROLE_BEACON;
    c.pixel_count = 9;
    c.lit_pixels = 0;
    led_init(&c, 0);
    px_t f[LED_MAX_PIXELS];
    /* efekt z editoru = přesně fx_render (náhled na panelu) */
    fx_t fx = { FX_FILL, 0, 2, 50, 100, 5, 2, 0, 1600, 0, { RGBW(255, 0, 100, 0), RGBW(0, 0, 0, 255), 0 } };
    c.fx[17] = fx;
    config_scene(&c, 17)->anim = ANIM_FX;
    led_set_preview(17, 0, 1000);
    for (uint32_t t = 0; t < 8000; t += 53) {
        led_render(f, 1000 + t);
        uint32_t ref[9];
        fx_render(&fx, t, 9, ref);
        for (int i = 0; i < 9; ++i) {
            px_t r = led_color(ref[i]);
            CHECK(f[i].r == r.r && f[i].g == r.g && f[i].b == r.b && f[i].w == r.w);
        }
    }
    /* náhled je nad stavem stroje i nad „bez komunikace“, identifikace je nad ním */
    led_set_scene(SCENE_RUN, 255, false, 9000);
    led_set_override(SCENE_NO_COMM, 9000);
    CHECK_EQ(led_preview(), 17);
    led_set_override(SCENE_IDENTIFY, 9001);
    led_render(f, 9001);
    CHECK(f[0].r == 255 && f[0].g == 255);
    led_set_override(0xFF, 9002);
    c.lit_pixels = 5;
    /* náhled stavové scény respektuje lit_pixels, limit náhledu */
    led_set_preview(SCENE_RUN, 2, 10000);
    led_render(f, 10000);
    CHECK(f[0].g == 0 && f[8].g == 255);
    led_render(f, 11999);
    CHECK_EQ(led_preview(), SCENE_RUN);
    led_render(f, 12001);
    CHECK_EQ(led_preview(), 0xFF);

    /* bez komunikace s maskou: střídání scén s prolnutím */
    c.show_mask = (1u << SCENE_RUN) | (1u << SCENE_MATERIAL);
    c.show_slot_ms = 3000;
    led_set_override(SCENE_NO_COMM, 20000);
    led_render(f, 20000 + 100);
    CHECK(f[0].g == 255 && f[0].b == 0);                /* zelená přes celý maják */
    led_render(f, 20000 + 2400);                        /* prolínání */
    CHECK(f[0].g > 0 && f[0].g < 255);
    led_render(f, 20000 + 3100);
    CHECK(f[4].g == 0 && f[4].b > 0);                   /* modrá dýchá */
    led_render(f, 20000 + 6100);
    CHECK_EQ(f[0].g, 255);                              /* zase první */
}

static void test_heartbeat_and_pdo(void)
{
    uint8_t hb = NMT_OPERATIONAL;
    uint8_t pdo[4] = { 2, 200, 0, 0 };
    rpdos = 0;
    co_poll(400);
    CHECK(!co_comm_ok());
    rx(0x701, &hb, 1, 410);
    co_poll(411);
    CHECK(co_comm_ok());
    CHECK(last_comm);
    rx(0x200 + 21, pdo, 4, 412);
    CHECK_EQ(rpdos, 1);
    CHECK_EQ(last_rpdo[0], 2);

    rx(0x080, NULL, 0, 420);
    CHECK_EQ(syncs, 1);

    nsent = 0;
    co_poll(410 + 760);                         /* timeout 750 ms */
    CHECK(!co_comm_ok());
    frame_t *em = find_sent(0x080 + 21);
    CHECK(em && em->d[0] == 0x30 && em->d[1] == 0x81);

    /* NMT stop -> RPDO se ignoruje */
    uint8_t stop[2] = { 0x02, 21 };
    rx(0x000, stop, 2, 1200);
    rx(0x200 + 21, pdo, 4, 1201);
    CHECK_EQ(rpdos, 1);
    uint8_t start[2] = { 0x01, 0 };
    rx(0x000, start, 2, 1202);
    rx(0x200 + 21, pdo, 4, 1203);
    CHECK_EQ(rpdos, 2);

    uint8_t tp[6] = { 1, 2, 3, 4, 5, 6 };
    nsent = 0;
    CHECK(co_tpdo(1, tp, 6));
    CHECK(nsent == 1 && sent[0].id == 0x180 + 21 && sent[0].len == 6);
}

static void test_led_engine(void)
{
    nr_config_t c;
    config_defaults(&c, PRODUCT_LIGHT);
    c.pixel_count = 10;
    c.max_brightness = 255;
    px_t f[LED_MAX_PIXELS];
    led_init(&c, 0);
    led_set_scene(SCENE_RUN, 255, false, 0);
    CHECK_EQ(led_render(f, 5), 10);
    CHECK(f[0].g == 255 && f[0].r == 0 && f[9].g == 255);

    led_set_scene(SCENE_RUN, 128, false, 10);    /* jas */
    led_render(f, 10);
    CHECK_EQ(f[3].g, 128);

    c.max_brightness = 128;                       /* strop */
    led_set_scene(SCENE_RUN, 255, false, 20);
    led_render(f, 20);
    CHECK_EQ(f[3].g, 128);
    c.max_brightness = 255;

    led_set_scene(SCENE_FAULT, 255, false, 100);  /* blikání 800 ms, 50 % */
    led_render(f, 100 + 100);
    CHECK_EQ(f[0].r, 255);
    led_render(f, 100 + 500);
    CHECK_EQ(f[0].r, 0);

    /* SYNC: po změně scény čeká animace na další SYNC */
    led_on_sync(1000);
    led_set_scene(SCENE_ESTOP, 255, false, 1050);  /* 300 ms blikání */
    led_render(f, 1150);
    CHECK_EQ(f[0].r, 255);                         /* fáze 0 drží */
    led_on_sync(1100);
    led_render(f, 1100 + 200);                     /* 200 ms po startu = druhá půlka */
    CHECK_EQ(f[0].r, 0);

    /* přepsání při ztrátě komunikace */
    led_set_override(SCENE_NO_COMM, 2000);
    CHECK_EQ(led_current_scene(), SCENE_NO_COMM);
    /* bez komunikace: vždy aspoň 2 patra na plno, střídají se efekty i barvy,
     * nikdy zelená ani žlutá (G = 0), i na 50 px dlouhém modulu */
    c.pixel_count = 50;
    led_render(f, 2000 + 1100);                    /* SYNC už nechodí -> start */
    uint32_t t0 = 2000 + 1100;
    uint32_t colors_seen = 0;
    for (uint32_t dt = 0; dt < 40000; dt += 37) {
        led_render(f, t0 + dt);
        int full = 0;
        for (int i = 0; i < 9; ++i) {
            uint8_t mx = f[i].r > f[i].b ? f[i].r : f[i].b;
            full += mx == 255;
            CHECK_EQ(f[i].g, 0);
            CHECK(f[i].b > 0);                     /* podklad svítí na všech patrech */
            CHECK_EQ(f[i + 9].b, f[i].b);          /* opakuje se po 9 px */
            if (mx == 255) colors_seen |= 1u << (f[i].w ? 2 : f[i].r == 255 ? 1 : 0);
        }
        CHECK(full >= 2);
    }
    CHECK_EQ(colors_seen, 7u);                     /* fialová, purpurová, levandulová */
    /* plynulost: mezi snímky po 20 ms se žádný kanál nezmění skokem */
    {
        px_t prevf[LED_MAX_PIXELS];
        int maxd = 0;
        led_render(prevf, t0);
        for (uint32_t dt = 20; dt < 40000; dt += 20) {
            led_render(f, t0 + dt);
            for (int i = 0; i < 9; ++i) {
                int d[4] = { f[i].r - prevf[i].r, f[i].g - prevf[i].g, f[i].b - prevf[i].b, f[i].w - prevf[i].w };
                for (int k = 0; k < 4; ++k) if (abs(d[k]) > maxd) maxd = abs(d[k]);
                prevf[i] = f[i];
            }
        }
        printf("max změna kanálu za 20 ms: %d\n", maxd);
        CHECK(maxd <= 60);
    }
    c.pixel_count = 10;
    led_set_override(0xFF, 2001);
    CHECK_EQ(led_current_scene(), SCENE_ESTOP);

    /* běžící světlo: právě 3 px svítí */
    led_set_scene(SCENE_HOMING, 255, false, 3000);
    led_render(f, 3000);
    int lit = 0;
    for (int i = 0; i < 10; ++i) lit += f[i].w == 255;
    CHECK_EQ(lit, 3);

    /* maják: svítí jen horních 5 z 9 pater, i běžící světlo zůstane nahoře */
    c.role = ROLE_BEACON;
    c.pixel_count = 9;
    c.lit_pixels = 5;
    led_set_scene(SCENE_RUN, 255, false, 4000);
    CHECK_EQ(led_render(f, 4000), 9);
    CHECK(f[3].g == 0 && f[4].g == 255 && f[8].g == 255);
    led_set_scene(SCENE_HOMING, 255, false, 4100);
    for (uint32_t t = 4100; t < 5600; t += 50) {
        led_render(f, t);
        for (int i = 0; i < 4; ++i) CHECK_EQ(f[i].w, 0);
    }
    led_set_override(SCENE_NO_COMM, 5700);        /* bez komunikace svítí všech 9 pater */
    led_render(f, 5700);
    for (int i = 0; i < 9; ++i) CHECK(f[i].b > 0);
    int fullb = 0;
    for (int i = 0; i < 9; ++i) fullb += f[i].b == 255;
    CHECK(fullb >= 2);                            /* maják bez stropu jasu */
    led_set_override(0xFF, 5800);
    c.role = ROLE_STRIP;                          /* pásek parametr ignoruje */
    led_set_scene(SCENE_RUN, 255, false, 6000);
    led_render(f, 6000);
    CHECK_EQ(f[0].g, 255);

    /* proudový strop: 50 px RGB bílé se ztlumí pod rozpočet, 9 px ne */
    c.pixel_count = 50;
    c.max_brightness = 255;
    led_set_scene(14, 255, false, 7000);
    led_render(f, 7000);
    uint32_t sum = 0;
    for (int i = 0; i < 50; ++i) sum += f[i].r + f[i].g + f[i].b + f[i].w;
    CHECK(sum <= LED_POWER_BUDGET);
    CHECK(f[0].r > 200);
    c.pixel_count = 9;
    led_render(f, 7020);
    CHECK_EQ(f[0].r, 255);
}

static void test_ws_encode(void)
{
    static uint8_t slots[WS_MAX_SLOTS];
    px_t p = { 0x80, 0x01, 0x00, 0xFF };
    uint32_t n = ws_encode(slots, &p, 1, PIXEL_RGBW, 0x0123);
    CHECK_EQ(n, 32 + WS_RESET_SLOTS + 1);
    CHECK_EQ(slots[0], WS_ONE_TICKS);              /* R MSB */
    CHECK_EQ(slots[1], WS_ZERO_TICKS);
    CHECK_EQ(slots[15], WS_ONE_TICKS);             /* G LSB */
    CHECK_EQ(slots[24], WS_ONE_TICKS);             /* W */
    CHECK_EQ(slots[32], 0);
    n = ws_encode(slots, &p, 1, PIXEL_RGB, 0x1023); /* GRB */
    CHECK_EQ(n, 24 + WS_RESET_SLOTS + 1);
    CHECK_EQ(slots[7], WS_ONE_TICKS);              /* G LSB první */
    CHECK_EQ(slots[8], WS_ONE_TICKS);              /* R MSB */
}

static void test_color_order(void)
{
    nr_config_t c;
    config_defaults(&c, PRODUCT_LIGHT);
    CHECK_EQ(c.color_order, 0x3012);
    /* W,R,G,B na drátě: fialová R160 B255 -> bajty W=0, R=160, G=0, B=255 */
    px_t p = { 160, 0, 255, 0 };
    uint8_t slots[32 * 4 + WS_RESET_SLOTS + 1];
    ws_encode(slots, &p, 1, PIXEL_RGBW, c.color_order);
    CHECK_EQ(slots[0], WS_ZERO_TICKS);          /* W bajt 0 */
    CHECK_EQ(slots[8], WS_ONE_TICKS);           /* R 160 = 1010 0000 */
    CHECK_EQ(slots[9], WS_ZERO_TICKS);
    CHECK_EQ(slots[16], WS_ZERO_TICKS);         /* G 0 */
    CHECK_EQ(slots[24], WS_ONE_TICKS);          /* B 255 */
    c.color_order = 0x0123;
    config_upgrade(&c, PRODUCT_LIGHT);
    CHECK_EQ(c.color_order, 0x3012);
    config_defaults(&c, PRODUCT_TOUCH);
    config_upgrade(&c, PRODUCT_TOUCH);
    CHECK_EQ(c.color_order, 0x1023);
}

static void test_buttons(void)
{
    btn_state_t b;
    btn_init(&b, 0x08, 0);                         /* IN4 držen od startu */
    CHECK(!btn_update(&b, 0x08, 1000, 20, 800));
    CHECK_EQ(b.hold, 0);                           /* bez držení */
    CHECK_EQ(b.edges[3], 0);

    btn_update(&b, 0x09, 1001, 20, 800);           /* IN1 stisk, zákmit */
    btn_update(&b, 0x08, 1005, 20, 800);
    btn_update(&b, 0x09, 1008, 20, 800);
    CHECK_EQ(b.stable & 1, 0);
    CHECK(btn_update(&b, 0x09, 1028, 20, 800));
    CHECK_EQ(b.stable & 1, 1);
    CHECK_EQ(b.edges[0], 1);
    CHECK(btn_update(&b, 0x09, 1028 + 800, 20, 800));
    CHECK_EQ(b.hold, 1);
    btn_update(&b, 0x08, 2000, 20, 800);
    CHECK(btn_update(&b, 0x08, 2020, 20, 800));
    CHECK_EQ(b.hold, 0);
    uint8_t t[6];
    btn_tpdo(&b, t);
    CHECK(t[0] == 0x08 && t[1] == 1 && t[4] == 0 && t[5] == 0);

    CHECK_EQ(lamp_duty(LAMP_ON, 0, 100), 1000);
    CHECK_EQ(lamp_duty(LAMP_ON, 0, 50), 500);
    CHECK_EQ(lamp_duty(LAMP_BLINK_SLOW, 600, 100), 0);
    CHECK_EQ(lamp_duty(LAMP_OFF, 0, 100), 0);

    /* místní reakce: IN1 tlačítko, IN2 vypínač, IN3 vypínač, IN4 dálkově */
    uint8_t modes = (BTN_MODE_MOMENTARY << 0) | (BTN_MODE_TOGGLE << 2) | (BTN_MODE_TOGGLE << 4);
    CHECK_EQ(sw_mask(modes), 0x06);
    btn_state_t k;
    btn_init(&k, 0x02, 0);                         /* IN2 držen při startu: nepřepne */
    sw_state_t sw;
    sw_init(&sw, &k);
    CHECK(!sw_update(&sw, &k, modes, true));
    CHECK_EQ(sw.state, 0);                         /* po zapnutí vše vypnuto */
    btn_update(&k, 0x00, 100, 20, 800);
    btn_update(&k, 0x00, 120, 20, 800);
    btn_update(&k, 0x03, 200, 20, 800);            /* stisk IN1 a IN2 */
    btn_update(&k, 0x03, 220, 20, 800);
    CHECK(sw_update(&sw, &k, modes, true));
    CHECK_EQ(sw.state, 0x02);
    CHECK_EQ(lamp_effective(modes, 0, &k, &sw, LAMP_OFF), LAMP_ON);   /* svítí při stisku */
    CHECK_EQ(lamp_effective(modes, 1, &k, &sw, LAMP_OFF), LAMP_ON);   /* vypínač zapnut */
    CHECK_EQ(lamp_effective(modes, 2, &k, &sw, LAMP_BLINK_SLOW), LAMP_BLINK_SLOW);
    CHECK_EQ(lamp_effective(modes, 3, &k, &sw, LAMP_BREATHE), LAMP_BREATHE);
    btn_update(&k, 0x00, 300, 20, 800);
    btn_update(&k, 0x00, 320, 20, 800);
    CHECK(!sw_update(&sw, &k, modes, true));
    CHECK_EQ(lamp_effective(modes, 0, &k, &sw, LAMP_BLINK_FAST), LAMP_BLINK_FAST);  /* puštěno */
    CHECK_EQ(sw.state, 0x02);                      /* vypínač drží */
    btn_update(&k, 0x02, 400, 20, 800);            /* druhý stisk IN2 vypne */
    btn_update(&k, 0x02, 420, 20, 800);
    CHECK(sw_update(&sw, &k, modes, true));
    CHECK_EQ(sw.state, 0);
    btn_update(&k, 0x00, 500, 20, 800);
    btn_update(&k, 0x00, 520, 20, 800);
    btn_update(&k, 0x04, 600, 20, 800);            /* bez komunikace stisk jen spotřebovat */
    btn_update(&k, 0x04, 620, 20, 800);
    CHECK(!sw_update(&sw, &k, modes, false));
    CHECK_EQ(sw.state, 0);
    /* nastavení z RPDO2: jen vypínače v masce, IN1/IN4 ignorovat */
    CHECK(sw_set(&sw, modes, 0x0F, 0x0F));
    CHECK_EQ(sw.state, 0x06);
    CHECK(sw_set(&sw, modes, 0x04, 0x00));
    CHECK_EQ(sw.state, 0x02);
    CHECK(!sw_set(&sw, modes, 0x01, 0x01));
}

static void test_touch(void)
{
    uint16_t r[8] = { 0 };
    r[0] = 200;
    CHECK_EQ(touch_angle10(r, 60), 0);
    r[1] = 200;
    int a = touch_angle10(r, 60);
    CHECK(a > 0 && a < 450);
    r[0] = 0; r[1] = 0; r[7] = 200; r[0] = 200;
    a = touch_angle10(r, 60);
    CHECK(a > 3150 && a < 3600);

    touch_cfg_t tc = { 60, 24, 400 };
    touch_state_t s;
    touch_init(&s);
    uint16_t z[8] = { 0 };
    touch_update(&s, z, 0, 0, false, 0, &tc);
    touch_update(&s, z, 0, 0, false, 600, &tc);   /* klid po startu */
    CHECK_EQ(s.flags, 0);

    /* otočení o celou otáčku po směru hodin = +24 kroků */
    uint32_t t = 1000;
    for (int step = 0; step <= 96; ++step) {       /* 96 vzorků po 3,75° */
        int pos10 = (step * 75 / 2) % 3600;
        int seg = pos10 / 450, frac = pos10 % 450;
        uint16_t d[8] = { 0 };
        d[seg] = (uint16_t)(300 - frac * 300 / 450 + 50);
        d[(seg + 1) % 8] = (uint16_t)(frac * 300 / 450 + 50);
        touch_update(&s, d, 0, 0, false, t, &tc);
        t += 20;
    }
    CHECK(s.flags & TF_RING);
    if (!(s.steps >= 23 && s.steps <= 25)) fprintf(stderr, "steps=%d angle=%d\n", s.steps, s.angle);
    CHECK(s.steps >= 23 && s.steps <= 25);
    touch_update(&s, z, 0, 0, false, t, &tc);
    CHECK_EQ(s.angle, TOUCH_NO_ANGLE);

    /* ťuknutí na střed */
    uint8_t taps = s.taps;
    touch_update(&s, z, 300, 0, false, t + 20, &tc);
    CHECK(s.flags & TF_CENTER);
    touch_update(&s, z, 0, 0, false, t + 200, &tc);
    CHECK_EQ(s.taps, (uint8_t)(taps + 1));

    /* voda na GUARD blokuje, po uvolnění 500 ms klid */
    touch_update(&s, z, 300, 300, false, t + 300, &tc);
    CHECK(s.flags & TF_WATER);
    CHECK(!(s.flags & TF_CENTER));
    touch_update(&s, z, 300, 0, false, t + 400, &tc);
    CHECK(!(s.flags & TF_CENTER));                 /* stále blokováno */
    touch_update(&s, z, 0, 0, false, t + 500, &tc);
    touch_update(&s, z, 0, 0, false, t + 1100, &tc);
    CHECK_EQ(s.flags, 0);
    CHECK_EQ(s.taps, (uint8_t)(taps + 1));         /* blokovaný dotyk není ťuknutí */
}

static void test_cy8(void)
{
    CHECK_EQ(crc16_ccitt("123456789", 9, 0xFFFF), 0x29B1);
    uint8_t c[128];
    memset(c, 0, sizeof c);
    c[0x02] = 0xFF;
    c[0x4F] = 0x01;
    cy8_patch_config(c);
    CHECK_EQ(c[0x00] | c[0x01] << 8, 0x555F);
    CHECK_EQ(c[0x02], 0);
    CHECK_EQ(c[0x4F], 0x02);                       /* GUARD zap., SHIELD vyp. */
    CHECK_EQ(c[0x7E] | c[0x7F] << 8, cy8_config_crc(c));
}

int main(void)
{
    test_lss_and_nmt();
    test_sdo();
    test_heartbeat_and_pdo();
    test_led_engine();
    test_ws_encode();
    test_config_v2_upgrade();
    test_editor_render();
    test_color_order();
    test_buttons();
    test_touch();
    test_cy8();
    extern void test_boot(void);
    test_boot();
    printf("%d kontrol, %d selhalo\n", test_checks, test_failures);
    return test_failures ? 1 : 0;
}
