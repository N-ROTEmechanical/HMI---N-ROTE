/* Testy zavaděče: protokol proti skutečnému klientovi (client/), chybné soubory, výpadky. */
#include <string.h>
#include "boot_proto.h"
#include "canopen.h"
#include "config.h"
#include "crc.h"
#include "image.h"
#include "nrote_fw_client.h"
#include "rate_scan.h"
#include "test.h"

#define NODE 10u
#define SIZE 9000u              /* víc než 4 stránky, není násobek stránky */

static _Alignas(8) uint8_t app[IMAGE_SLOT_SIZE], stage[IMAGE_SLOT_SIZE], file[SIZE], older[SIZE];
static uint32_t now;
static bool running_app;        /* true = v modulu běží aplikace, false = zavaděč */
static uint8_t resp[8];
static bool have_resp;
static int lose_after;          /* po tolika požadavcích ztratit odpověď (0 = nikdy) */
static int flash_fail_at;       /* zápis flash na tomto offsetu selže (-1 = ne) */

static void make_image(uint8_t *img, uint32_t size, uint8_t product, uint8_t fill)
{
    memset(img, fill, size);
    uint32_t vec[2] = { 0x20023FE0u, IMAGE_APP_ADDR + 0x201u };
    memcpy(img, vec, sizeof vec);
    image_header_t h = { IMAGE_MAGIC, size, 1, 0x1234, IMAGE_HEADER_VERSION, product, { 0 } };
    memcpy(img + IMAGE_HEADER_OFFSET, &h, sizeof h);
    uint32_t crc = crc32(img, size - 4u);
    memcpy(img + size - 4u, &crc, 4);
}

bool boot_hw_send(uint16_t id, const uint8_t *d, uint8_t len)
{
    if (id == COB_SDO_TX + NODE && len == 8) {
        memcpy(resp, d, 8);
        have_resp = true;
    }
    return true;
}
bool boot_hw_stage_erase(uint32_t off) { memset(stage + off, 0xFF, IMAGE_PAGE); return true; }
bool boot_hw_stage_write(uint32_t off, const uint8_t d[8])
{
    for (unsigned i = 0; i < 8; ++i) {
        CHECK_EQ(stage[off + i], 0xFF);         /* flash jde zapsat jen po smazání */
    }
    memcpy(stage + off, d, 8);
    return flash_fail_at < 0 || off != (uint32_t)flash_fail_at;
}

static void enter_boot(uint8_t why)
{
    boot_init_t in = { NODE, PRODUCT_LIGHT, why, 0xCAFE, app, stage };
    running_app = false;
    boot_init(&in, now);
}

static void step(void)
{
    if (running_app) {
        return;
    }
    boot_action_t a = boot_poll(now);
    if (a == BOOT_ACT_INSTALL) {
        memcpy(app, stage, IMAGE_SLOT_SIZE);
    }
    if (a != BOOT_ACT_NONE) {
        running_app = image_valid(app, PRODUCT_LIGHT);
        if (!running_app) {
            enter_boot(BOOT_WHY_NO_APP);
        }
    }
}

/* modul s běžící aplikací: jen to, co z ní klient potřebuje */
static void app_rx(const uint8_t *d)
{
    memset(resp, 0, 8);
    memcpy(resp + 1, d + 1, 3);
    have_resp = true;
    uint16_t idx = (uint16_t)(d[1] | d[2] << 8);
    if ((d[0] >> 5) == 1 && idx == 0x1F51) {
        resp[0] = 0x60;
        enter_boot(BOOT_WHY_REQUEST);
        return;
    }
    uint32_t v = idx == 0x1018 ? PRODUCT_LIGHT : idx == 0x1F51 ? 1 : image_crc(image_header(app));
    resp[0] = 0x43;
    memcpy(resp + 4, &v, 4);
}

static bool c_send(void *ctx, uint16_t id, const uint8_t *d, uint8_t len)
{
    (void)ctx;
    have_resp = false;
    if (id == COB_SDO_RX + NODE) {
        if (running_app) {
            app_rx(d);
        } else {
            boot_rx(id, d, len, now);
        }
        if (lose_after && --lose_after == 0) {
            have_resp = false;
        }
    }
    return true;
}
static bool c_recv(void *ctx, uint16_t id, uint8_t d[8], uint32_t ms)
{
    (void)ctx; (void)id;
    if (!have_resp) {
        now += ms;
        step();
        return false;
    }
    now++;
    memcpy(d, resp, 8);
    have_resp = false;
    step();
    return true;
}
static void c_delay(void *ctx, uint32_t ms)
{
    (void)ctx;
    while (ms--) {
        ++now;
        step();
    }
}
static const nrfw_io_t io = { 0, c_send, c_recv, c_delay, 0 };

static void setup(void)
{
    now = 1000;
    lose_after = 0;
    flash_fail_at = -1;
    memset(app, 0xFF, sizeof app);
    memset(stage, 0xFF, sizeof stage);
    make_image(older, SIZE, PRODUCT_LIGHT, 0x11);
    make_image(file, SIZE, PRODUCT_LIGHT, 0x22);
    memcpy(app, older, SIZE);
    running_app = true;
}

static uint32_t raw_sdo(const uint8_t d[8])     /* 0 = OK, jinak abort */
{
    have_resp = false;
    boot_rx(COB_SDO_RX + NODE, d, 8, now);
    CHECK(have_resp);
    uint32_t code;
    memcpy(&code, resp + 4, 4);
    return resp[0] == 0x80 ? code : 0;
}

/* Sběrnice s rychlostí bus; lone = jediný master, bez ACK rámec nejde přijmout. */
static uint8_t scan_run(uint8_t stored, int bus, bool lone, uint32_t ms, bool *active_elsewhere)
{
    rate_scan_t s;
    rate_scan_init(&s, stored, 0);
    for (uint32_t t = 0; t < ms; ++t) {
        bool talk = bus >= 0 && t % 100u == 0;
        bool ok = talk && s.bitrate == bus && !(lone && s.listen_only);
        (void)rate_scan_poll(&s, ok, bus >= 0 && s.bitrate != bus, t);
        if (s.scanning && !s.listen_only && s.bitrate != bus) {
            *active_elsewhere = true;
        }
    }
    return s.locked && !s.listen_only ? s.bitrate : 0xFF;
}

static void test_rate_scan(void)
{
    static const uint8_t all[4] = { BITRATE_1000K, BITRATE_500K, BITRATE_250K, BITRATE_125K };
    for (unsigned a = 0; a < 4; ++a) {
        for (unsigned b = 0; b < 4; ++b) {
            bool noisy = false;
            CHECK_EQ(scan_run(all[a], all[b], false, 5000, &noisy), all[b]);
            CHECK(!noisy);                      /* živou sběrnici hledání neruší */
            CHECK_EQ(scan_run(all[a], all[b], true, 6000, &noisy), all[b]);
        }
    }
    bool noisy = false;
    CHECK_EQ(scan_run(BITRATE_500K, -1, false, 60000, &noisy), 0xFF);   /* ticho: nic nehledat */
    CHECK(!noisy);
}

void test_boot(void);
void test_boot(void)
{
    test_rate_scan();
    /* běžná aktualizace */
    setup();
    CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_OK);
    CHECK(running_app && memcmp(app, file, SIZE) == 0);
    /* dvojitá chyba ECC při kontrole obrazu = obraz neplatný, žádný pád */
    {
        extern int ecc_inject;
        CHECK(image_valid(app, PRODUCT_LIGHT));
        ecc_inject = 1;
        CHECK(!image_valid(app, PRODUCT_LIGHT));
        CHECK(image_valid(app, PRODUCT_LIGHT));
    }

    /* ztracená odpověď uprostřed: klient začne znovu a dokončí */
    for (int k = 5; k < 1300; k += 97) {
        setup();
        lose_after = k;
        CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_OK);
        CHECK(memcmp(app, file, SIZE) == 0);
    }

    /* chyba flash: aplikace zůstane původní a modul se do ní vrátí */
    setup();
    flash_fail_at = 4096;
    CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_TRANSFER);
    c_delay(0, 100);
    CHECK(running_app && memcmp(app, older, SIZE) == 0);

    /* přerušený přenos: po 30 s bez SDO zpět do původní aplikace */
    setup();
    enter_boot(BOOT_WHY_REQUEST);
    uint8_t start[8] = { 0x21, 0x50, 0x1F, 1, SIZE & 0xFF, SIZE >> 8, 0, 0 };
    uint8_t seg[8] = { 0 };
    CHECK_EQ(raw_sdo(start), 0);
    memcpy(seg + 1, file, 7);
    CHECK_EQ(raw_sdo(seg), 0);
    c_delay(0, 29000);
    CHECK(!running_app);
    c_delay(0, 2000);
    CHECK(running_app && memcmp(app, older, SIZE) == 0);

    /* bez platné aplikace čeká v zavaděči neomezeně */
    setup();
    memset(app, 0xFF, SIZE);
    enter_boot(BOOT_WHY_NO_APP);
    c_delay(0, 100000);
    CHECK(!running_app);
    uint8_t go[8] = { 0x2F, 0x51, 0x1F, 1, 1, 0, 0, 0 };
    CHECK_EQ(raw_sdo(go), 0x08000022);          /* není co spustit */
    CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_OK);

    /* jiný typ desky a poškozený soubor klient odmítne */
    setup();
    make_image(file, SIZE, PRODUCT_BUTTON, 0x33);
    CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_WRONG_PRODUCT);
    file[500] ^= 1;
    CHECK_EQ(nrfw_update(&io, NODE, file, SIZE), NRFW_BAD_FILE);
    CHECK(running_app);

    /* a zavaděč je odmítne i bez spolupráce klienta */
    for (int bad = 0; bad < 2; ++bad) {
        setup();
        enter_boot(BOOT_WHY_REQUEST);
        make_image(file, SIZE, bad ? PRODUCT_LIGHT : PRODUCT_TOUCH, 0x44);
        if (bad) {
            file[700] ^= 0x80;
        }
        CHECK_EQ(raw_sdo(start), 0);
        uint32_t err = 0;
        uint8_t t = 0;
        for (uint32_t off = 0; off < SIZE && !err; off += 7) {
            uint32_t n = SIZE - off < 7 ? SIZE - off : 7;
            memset(seg, 0, 8);
            seg[0] = (uint8_t)(t << 4 | (7 - n) << 1 | (off + n == SIZE));
            memcpy(seg + 1, file + off, n);
            err = raw_sdo(seg);
            t ^= 1;
        }
        CHECK_EQ(err, SDO_ABORT_STORE);
        CHECK_EQ(raw_sdo(go), 0);               /* spustí se původní aplikace */
        c_delay(0, 50);
        CHECK(running_app && memcmp(app, older, SIZE) == 0);
    }

    /* chyby protokolu */
    setup();
    enter_boot(BOOT_WHY_REQUEST);
    seg[0] = 0;
    CHECK_EQ(raw_sdo(seg), SDO_ABORT_CMD);      /* segment bez zahájení */
    CHECK_EQ(raw_sdo(start), 0);
    seg[0] = 0x10;
    CHECK_EQ(raw_sdo(seg), 0x05030000);         /* špatný toggle */
    uint8_t big[8] = { 0x21, 0x50, 0x1F, 1, 0x08, 0xD0, 0, 0 };
    CHECK_EQ(raw_sdo(big), SDO_ABORT_LENGTH);   /* nad 52 kB */
    CHECK_EQ(raw_sdo(start), 0);
    seg[0] = 0x01;
    CHECK_EQ(raw_sdo(seg), SDO_ABORT_LENGTH);   /* předčasný konec */

    /* adresa z konfigurace jiné verze FW */
    union { uint32_t w[512]; uint8_t b[2048]; } page;
    memset(&page, 0xFF, sizeof page);
    uint32_t hdr[4] = { NR_CONFIG_MAGIC, 9u | 40u << 16, 5, 33u | 2u << 8 };
    memcpy(page.b, hdr, 16);
    uint32_t crc = crc32(page.b, 36);
    memcpy(page.b + 36, &crc, 4);
    CHECK(config_raw_valid(&page));
    CHECK(!config_valid((const nr_config_t *)&page));
    CHECK_EQ(((const nr_config_t *)&page)->node_id, 33);
    page.b[20] ^= 1;
    CHECK(!config_raw_valid(&page));
}
