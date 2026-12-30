#include "boot_proto.h"
#include <string.h>
#include "canopen.h"
#include "image.h"

#define HB_MS            250u
#define ACTION_DELAY_MS  20u        /* ať stihne odejít odpověď na SDO */
#define IDLE_MS          30000u     /* bez SDO se vrátit do platné aplikace */

#define ABORT_TOGGLE     0x05030000u
#define ABORT_DEV_STATE  0x08000022u

static struct {
    boot_init_t in;
    bool app_ok;
    uint8_t status;
    bool receiving;
    uint8_t toggle;
    uint32_t size, got;         /* bajty obrazu: celkem, přijato */
    uint8_t buf[8];
    uint32_t last_hb, last_sdo, action_at;
    bool booted;
    boot_action_t action;
} bl;

static uint32_t get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void put_u32(uint8_t *p, uint32_t v)
{
    for (unsigned i = 0; i < 4; ++i) {
        p[i] = (uint8_t)(v >> (8u * i));
    }
}

void boot_init(const boot_init_t *init, uint32_t now)
{
    memset(&bl, 0, sizeof bl);
    bl.in = *init;
    bl.app_ok = image_valid(init->app, init->product);
    bl.last_sdo = now;
}

static void reply(const uint8_t *r)
{
    (void)boot_hw_send((uint16_t)(COB_SDO_TX + bl.in.node_id), r, 8);
}

static void abort_sdo(uint16_t index, uint8_t sub, uint32_t code)
{
    uint8_t r[8] = { 0x80, (uint8_t)index, (uint8_t)(index >> 8), sub, 0, 0, 0, 0 };
    put_u32(&r[4], code);
    bl.receiving = false;
    reply(r);
}

static uint32_t read_od(uint16_t index, uint8_t sub, uint32_t *v, uint8_t *size)
{
    const image_header_t *h = image_header(bl.in.app);
    *size = 4;
    switch (((uint32_t)index << 8) | sub) {
    case 0x100000: *v = 0; return 0;
    case 0x100100: *v = 0; *size = 1; return 0;
    case 0x101800: *v = 4; *size = 1; return 0;
    case 0x101801: *v = NR_VENDOR_ID; return 0;
    case 0x101802: *v = bl.in.product; return 0;
    case 0x101803: *v = bl.app_ok ? h->version : 0; return 0;
    case 0x101804: *v = bl.in.serial; return 0;
    case 0x1F5101: *v = 0; *size = 1; return 0;             /* 0 = aplikace stojí, běží zavaděč */
    case 0x1F5601: *v = bl.app_ok ? image_crc(h) : 0; return 0;
    case 0x1F5701: *v = bl.status; return 0;
    case 0x2F1001: *v = BOOT_PROTO_VERSION; *size = 1; return 0;
    case 0x2F1002: *v = IMAGE_SLOT_SIZE; return 0;
    case 0x2F1003: *v = bl.in.why; *size = 1; return 0;
    default: return SDO_ABORT_NO_OBJECT;
    }
}

/* Další bajty obrazu do odkladiště. Stránka se maže, až když je potřeba. */
static bool store(const uint8_t *d, uint32_t n)
{
    for (uint32_t i = 0; i < n; ++i) {
        bl.buf[bl.got & 7u] = d[i];
        if ((bl.got & 7u) == 7u) {
            uint32_t at = bl.got & ~7u;
            if ((at % IMAGE_PAGE == 0 && !boot_hw_stage_erase(at)) || !boot_hw_stage_write(at, bl.buf)) {
                return false;
            }
        }
        ++bl.got;
    }
    return true;
}

static void segment(const uint8_t *d)
{
    uint8_t toggle = (d[0] >> 4) & 1u;
    uint32_t n = 7u - ((d[0] >> 1) & 7u);
    bool last = (d[0] & 1u) != 0;
    if (!bl.receiving) {
        abort_sdo(0x1F50, 1, SDO_ABORT_CMD);
        return;
    }
    if (toggle != bl.toggle) {
        abort_sdo(0x1F50, 1, ABORT_TOGGLE);
        return;
    }
    if (n > bl.size - bl.got || last != (bl.got + n == bl.size)) {
        abort_sdo(0x1F50, 1, SDO_ABORT_LENGTH);
        return;
    }
    if (!store(d + 1, n)) {
        bl.status = BOOT_ST_FLASH_ERROR;
        abort_sdo(0x1F50, 1, SDO_ABORT_STORE);
        return;
    }
    if (last) {
        bl.receiving = false;
        if (image_header(bl.in.stage)->size != bl.size || !image_valid(bl.in.stage, bl.in.product)) {
            bl.status = BOOT_ST_BAD_IMAGE;
            abort_sdo(0x1F50, 1, SDO_ABORT_STORE);
            return;
        }
        bl.status = BOOT_ST_READY;
    }
    uint8_t r[8] = { (uint8_t)(0x20u | (toggle << 4)), 0, 0, 0, 0, 0, 0, 0 };
    bl.toggle ^= 1u;
    reply(r);
}

static void schedule(boot_action_t a, uint32_t now)
{
    bl.action = a;
    bl.action_at = now;
}

static void initiate_download(const uint8_t *d, uint16_t index, uint8_t sub, uint32_t now)
{
    uint8_t r[8] = { 0x60, d[1], d[2], sub, 0, 0, 0, 0 };
    bool expedited = (d[0] & 2u) != 0;
    if (index == 0x1F50 && sub == 1) {
        uint32_t size = get_u32(&d[4]);
        if (expedited || !(d[0] & 1u)) {
            abort_sdo(index, sub, SDO_ABORT_UNSUPP);
            return;
        }
        if (size < IMAGE_HEADER_OFFSET || size > IMAGE_SLOT_SIZE || (size & 7u)) {
            abort_sdo(index, sub, SDO_ABORT_LENGTH);
            return;
        }
        bl.receiving = true;
        bl.toggle = 0;
        bl.size = size;
        bl.got = 0;
        bl.status = BOOT_ST_RECEIVING;
        reply(r);
    } else if (index == 0x1F51 && sub == 1 && expedited) {
        if (d[4] == 0) {
            reply(r);                               /* už stojíme */
        } else if (d[4] != 1) {
            abort_sdo(index, sub, SDO_ABORT_RANGE);
        } else if (bl.status == BOOT_ST_READY) {
            schedule(BOOT_ACT_INSTALL, now);
            reply(r);
        } else if (bl.app_ok) {
            schedule(BOOT_ACT_RESET, now);
            reply(r);
        } else {
            abort_sdo(index, sub, ABORT_DEV_STATE);
        }
    } else {
        abort_sdo(index, sub, SDO_ABORT_NO_OBJECT);
    }
}

void boot_rx(uint16_t id, const uint8_t *d, uint8_t len, uint32_t now)
{
    if (bl.action != BOOT_ACT_NONE) {
        return;
    }
    if (id == COB_NMT && len == 2 && (d[1] == 0 || d[1] == bl.in.node_id) && (d[0] == 0x81 || d[0] == 0x82)) {
        if (!bl.receiving) {
            schedule(BOOT_ACT_RESET, now);
        }
        return;
    }
    if (id != COB_SDO_RX + bl.in.node_id || len != 8) {
        return;
    }
    bl.last_sdo = now;
    uint16_t index = (uint16_t)(d[1] | (d[2] << 8));
    uint8_t sub = d[3];
    switch (d[0] >> 5) {
    case 0:
        segment(d);
        break;
    case 1:
        initiate_download(d, index, sub, now);
        break;
    case 2: {
        uint8_t r[8] = { 0, d[1], d[2], sub, 0, 0, 0, 0 };
        uint32_t v = 0;
        uint8_t size;
        uint32_t err = read_od(index, sub, &v, &size);
        if (err) {
            r[0] = 0x80;
            put_u32(&r[4], err);
        } else {
            r[0] = (uint8_t)(0x43u | ((4u - size) << 2));
            put_u32(&r[4], v);
        }
        reply(r);                                   /* čtení neruší běžící nahrávání */
        break;
    }
    case 4:
        bl.receiving = false;                       /* master přenos zrušil */
        break;
    default:
        abort_sdo(index, sub, SDO_ABORT_CMD);
        break;
    }
}

boot_action_t boot_poll(uint32_t now)
{
    if (bl.action != BOOT_ACT_NONE) {
        return now - bl.action_at >= ACTION_DELAY_MS ? bl.action : BOOT_ACT_NONE;
    }
    if (!bl.booted || now - bl.last_hb >= HB_MS) {
        uint8_t st = bl.booted ? NMT_PREOP : 0;
        if (boot_hw_send((uint16_t)(COB_HB + bl.in.node_id), &st, 1)) {
            bl.booted = true;
        }
        bl.last_hb = now;
    }
    if (bl.app_ok && now - bl.last_sdo >= IDLE_MS) {
        return BOOT_ACT_RESET;                      /* nikdo nic nechce, zpět do aplikace */
    }
    return BOOT_ACT_NONE;
}
