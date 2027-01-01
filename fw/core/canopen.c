#include "canopen.h"
#include <string.h>

#define NMT_START   0x01u
#define NMT_STOP    0x02u
#define NMT_PREOPC  0x80u
#define NMT_RESETN  0x81u
#define NMT_RESETC  0x82u

#define LSS_SWITCH_GLOBAL      0x04u
#define LSS_CFG_NODE_ID        0x11u
#define LSS_CFG_BIT_TIMING     0x13u
#define LSS_ACTIVATE_BIT_TIMING 0x15u
#define LSS_STORE              0x17u
#define LSS_SEL_VENDOR         0x40u
#define LSS_SEL_PRODUCT        0x41u
#define LSS_SEL_REVISION       0x42u
#define LSS_SEL_SERIAL         0x43u
#define LSS_SEL_RESPONSE       0x44u
#define LSS_FASTSCAN           0x51u
#define LSS_FASTSCAN_ACK       0x4Fu
#define LSS_INQ_VENDOR         0x5Au
#define LSS_INQ_PRODUCT        0x5Bu
#define LSS_INQ_REVISION       0x5Cu
#define LSS_INQ_SERIAL         0x5Du
#define LSS_INQ_NODE_ID        0x5Eu

static struct {
    nr_config_t *cfg;
    uint8_t product;
    uint32_t identity[4];     /* vendor, product, revision, serial */

    uint8_t node_id;          /* aktivní node-ID */
    uint8_t pending_node_id;  /* nastavené přes LSS, aktivuje se při resetu komunikace */
    uint8_t nmt;
    uint8_t lss;
    uint8_t lss_selective;    /* postup switch selective 0..4 */
    uint8_t fastscan_pos;
    uint8_t pending_bitrate;
    bool bitrate_configured;  /* přišlo LSS 0x13, jen pak se rychlost ukládá */
    bool bitrate_switch_pending;
    uint32_t bitrate_switch_at;

    uint32_t last_hb_tx;
    uint32_t master_last;
    bool master_seen;
    bool master_alive;
    uint8_t master_state;

    bool bus_off;
    bool error_passive;
    bool comm_ok;
    bool emcy_hb_active;
    uint8_t error_register;
    uint32_t sync_count;
    bool boot_pending;
    bool dirty;               /* neuložené změny konfigurace (2400:04) */
    uint32_t fx_stage[6];     /* 2100+n:10–14 čekají na :15 */
} co;

static void put_u32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

static uint32_t get_u32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static bool configured(void)
{
    return co.node_id >= 1 && co.node_id <= 127;
}

static void comm_reset(uint32_t now)
{
    co.node_id = co.pending_node_id;
    co.nmt = NMT_PREOP;
    co.master_seen = false;
    co.master_alive = false;
    co.sync_count = 0;
    co.last_hb_tx = now;
    co.boot_pending = configured();
}

void co_init(const co_init_t *init, uint32_t now)
{
    memset(&co, 0, sizeof co);
    co.cfg = init->cfg;
    co.product = init->product;
    co.identity[0] = NR_VENDOR_ID;
    co.identity[1] = init->product;
    co.identity[2] = (FW_VERSION_MAJOR << 16) | FW_VERSION_MINOR;
    co.identity[3] = init->serial;
    co.pending_node_id = co.cfg->node_id;
    co.pending_bitrate = co.cfg->bitrate;
    co.lss = LSS_WAITING;
    comm_reset(now);
}

uint8_t co_node_id(void) { return co.node_id; }
uint8_t co_nmt_state(void) { return co.nmt; }
uint8_t co_lss_state(void) { return co.lss; }
bool co_master_alive(void) { return co.master_alive; }
bool co_comm_ok(void) { return co.comm_ok; }
uint32_t co_sync_count(void) { return co.sync_count; }
uint8_t co_error_register(void) { return co.error_register; }

bool co_tpdo(uint8_t n, const uint8_t *data, uint8_t len)
{
    if (!configured() || co.nmt != NMT_OPERATIONAL || n < 1 || n > 4 || len > 8) {
        return false;
    }
    return co_hw_send((uint16_t)(COB_TPDO1 + 0x100u * (n - 1u) + co.node_id), data, len);
}

void co_emcy(uint16_t code, const uint8_t mfr[5])
{
    if (code == EMCY_RESET) {
        co.error_register = 0;
    } else {
        co.error_register |= 0x01u;
        if ((code & 0xFF00u) == 0x8100u) {
            co.error_register |= 0x10u;
        }
    }
    if (!configured() || co.nmt == NMT_STOPPED) {
        return;
    }
    uint8_t d[8] = { (uint8_t)code, (uint8_t)(code >> 8), co.error_register, 0, 0, 0, 0, 0 };
    if (mfr) {
        memcpy(&d[3], mfr, 5);
    }
    co_hw_send((uint16_t)(COB_EMCY + co.node_id), d, 8);
}

/* ---------------- SDO server (expedited) ---------------- */

static void sdo_abort(uint16_t index, uint8_t sub, uint32_t code)
{
    uint8_t d[8] = { 0x80, (uint8_t)index, (uint8_t)(index >> 8), sub, 0, 0, 0, 0 };
    put_u32(&d[4], code);
    co_hw_send((uint16_t)(COB_SDO_TX + co.node_id), d, 8);
}

static void sdo_rx(const uint8_t *d, uint8_t len)
{
    if (len != 8) {
        return;
    }
    uint8_t ccs = d[0] >> 5;
    uint16_t index = (uint16_t)(d[1] | (d[2] << 8));
    uint8_t sub = d[3];
    uint8_t r[8] = { 0, d[1], d[2], sub, 0, 0, 0, 0 };

    if (ccs == 2) {                     /* initiate upload */
        uint32_t value = 0;
        uint8_t size = 0;
        uint32_t abort = od_read(index, sub, &value, &size);
        if (abort) {
            sdo_abort(index, sub, abort);
            return;
        }
        r[0] = (uint8_t)(0x43u | ((4u - size) << 2));   /* scs=2, e=1, s=1 */
        put_u32(&r[4], value);
        co_hw_send((uint16_t)(COB_SDO_TX + co.node_id), r, 8);
    } else if (ccs == 1) {              /* initiate download */
        bool expedited = (d[0] & 0x02u) != 0;
        bool size_ind = (d[0] & 0x01u) != 0;
        if (!expedited) {
            sdo_abort(index, sub, SDO_ABORT_UNSUPP);
            return;
        }
        uint8_t size = size_ind ? (uint8_t)(4u - ((d[0] >> 2) & 3u)) : 0;
        uint32_t abort = od_write(index, sub, get_u32(&d[4]), size);
        if (abort) {
            sdo_abort(index, sub, abort);
            return;
        }
        r[0] = 0x60;
        co_hw_send((uint16_t)(COB_SDO_TX + co.node_id), r, 8);
    } else if (ccs == 4) {
        /* abort od klienta – nic */
    } else {
        sdo_abort(index, sub, SDO_ABORT_CMD);
    }
}

/* ---------------- LSS slave ---------------- */

static void lss_send(const uint8_t *d)
{
    co_hw_send(COB_LSS_TX, d, 8);
}

static void lss_reply2(uint8_t cs, uint8_t err)
{
    uint8_t d[8] = { cs, err, 0, 0, 0, 0, 0, 0 };
    lss_send(d);
}

static void lss_rx(const uint8_t *d, uint8_t len, uint32_t now)
{
    if (len != 8) {
        return;
    }
    uint8_t cs = d[0];
    switch (cs) {
    case LSS_SWITCH_GLOBAL:
        if (d[1] == 1) {
            co.lss = LSS_CONFIGURATION;
        } else if (d[1] == 0) {
            co.lss = LSS_WAITING;
            co.lss_selective = 0;
            if (co.pending_node_id != co.node_id) {
                comm_reset(now);        /* nové node-ID se aktivuje resetem komunikace */
            }
        }
        return;
    case LSS_SEL_VENDOR: case LSS_SEL_PRODUCT: case LSS_SEL_REVISION: case LSS_SEL_SERIAL: {
        uint8_t step = (uint8_t)(cs - LSS_SEL_VENDOR);
        if (co.lss != LSS_WAITING) {
            return;
        }
        if (step == co.lss_selective && get_u32(&d[1]) == co.identity[step]) {
            co.lss_selective++;
            if (co.lss_selective == 4) {
                co.lss_selective = 0;
                co.lss = LSS_CONFIGURATION;
                lss_reply2(LSS_SEL_RESPONSE, 0);
            }
        } else {
            co.lss_selective = 0;
        }
        return;
    }
    case LSS_FASTSCAN: {
        if (co.lss != LSS_WAITING) {
            return;
        }
        uint32_t id_number = get_u32(&d[1]);
        uint8_t bit_check = d[5], lss_sub = d[6], lss_next = d[7];
        bool ack = false;
        if (bit_check == 0x80u) {
            co.fastscan_pos = 0;
            ack = !configured();        /* fastscan jen pro moduly bez adresy */
        } else if (bit_check <= 31u && lss_sub <= 3u && lss_next <= 3u && !configured()
                   && co.fastscan_pos == lss_sub) {
            uint32_t mask = 0xFFFFFFFFu << bit_check;
            if (((co.identity[lss_sub] ^ id_number) & mask) == 0) {
                ack = true;
                if (bit_check == 0) {
                    if (lss_next < lss_sub) {
                        co.lss = LSS_CONFIGURATION;
                    }
                    co.fastscan_pos = lss_next;
                }
            }
        }
        if (ack) {
            lss_reply2(LSS_FASTSCAN_ACK, 0);
        }
        return;
    }
    default:
        break;
    }

    if (co.lss != LSS_CONFIGURATION) {
        return;
    }
    switch (cs) {
    case LSS_CFG_NODE_ID:
        if ((d[1] >= 1 && d[1] <= 127) || d[1] == NODE_ID_UNCONFIGURED) {
            co.pending_node_id = d[1];
            lss_reply2(cs, 0);
        } else {
            lss_reply2(cs, 1);
        }
        break;
    case LSS_CFG_BIT_TIMING:
        if (d[1] == 0 && (d[2] == BITRATE_500K || d[2] == BITRATE_250K
                          || d[2] == BITRATE_125K || d[2] == BITRATE_1000K)) {
            co.pending_bitrate = d[2];
            co.bitrate_configured = true;
            lss_reply2(cs, 0);
        } else {
            lss_reply2(cs, 1);
        }
        break;
    case LSS_ACTIVATE_BIT_TIMING: {
        uint16_t delay = (uint16_t)(d[1] | (d[2] << 8));
        co.bitrate_switch_pending = true;
        co.bitrate_switch_at = now + 2u * delay;
        break;
    }
    case LSS_STORE: {
        uint8_t old_id = co.cfg->node_id, old_br = co.cfg->bitrate;
        co.cfg->node_id = co.pending_node_id;
        /* rychlost jen když ji master opravdu nastavil (LSS 0x13) */
        if (co.bitrate_configured) {
            co.cfg->bitrate = co.pending_bitrate;
        }
        bool ok = co_hook_store();
        if (!ok) {
            co.cfg->node_id = old_id;
            co.cfg->bitrate = old_br;
        }
        lss_reply2(cs, ok ? 0 : 2);
        break;
    }
    case LSS_INQ_VENDOR: case LSS_INQ_PRODUCT: case LSS_INQ_REVISION: case LSS_INQ_SERIAL: {
        uint8_t r[8] = { cs, 0, 0, 0, 0, 0, 0, 0 };
        put_u32(&r[1], co.identity[cs - LSS_INQ_VENDOR]);
        lss_send(r);
        break;
    }
    case LSS_INQ_NODE_ID:
        lss_reply2(cs, co.node_id);
        break;
    default:
        break;
    }
}

/* ---------------- příjem ---------------- */

void co_rx(uint16_t id, const uint8_t *d, uint8_t len, uint32_t now)
{
    if (id == COB_LSS_RX) {
        lss_rx(d, len, now);
        return;
    }
    if (!configured()) {
        return;
    }
    if (id == COB_NMT) {
        if (len != 2 || (d[1] != 0 && d[1] != co.node_id)) {
            return;
        }
        switch (d[0]) {
        case NMT_START:  co.nmt = NMT_OPERATIONAL; break;
        case NMT_STOP:   co.nmt = NMT_STOPPED; break;
        case NMT_PREOPC: co.nmt = NMT_PREOP; break;
        case NMT_RESETN: co_hook_reset_node(); break;
        case NMT_RESETC: comm_reset(now); break;
        default: break;
        }
        return;
    }
    if (id == COB_SYNC && len == 0) {
        co.sync_count++;
        if (co.nmt == NMT_OPERATIONAL || co.nmt == NMT_PREOP) {
            co_hook_sync(now);
        }
        return;
    }
    uint8_t hb_node = (uint8_t)(co.cfg->hb_consumer >> 16);
    if (hb_node && id == COB_HB + hb_node && len == 1) {
        co.master_last = now;
        co.master_seen = true;
        co.master_state = d[0];
        return;
    }
    if (co.nmt == NMT_STOPPED) {
        return;
    }
    if (id == COB_SDO_RX + co.node_id) {
        sdo_rx(d, len);
        return;
    }
    if (co.nmt == NMT_OPERATIONAL) {
        if (id == COB_RPDO1 + co.node_id) {
            co_hook_rpdo(1, d, len, now);
        } else if (id == COB_RPDO2 + co.node_id) {
            co_hook_rpdo(2, d, len, now);
        }
    }
}

void co_set_bus_state(bool bus_off, bool error_passive, uint32_t now)
{
    (void)now;
    if (co.bus_off && !bus_off) {
        co_emcy(EMCY_BUS_OFF_RECOV, 0);
    }
    if (!co.error_passive && error_passive && !bus_off) {
        co_emcy(EMCY_CAN_PASSIVE, 0);
    }
    co.bus_off = bus_off;
    co.error_passive = error_passive;
}

void co_poll(uint32_t now)
{
    if (co.bitrate_switch_pending && (int32_t)(now - co.bitrate_switch_at) >= 0) {
        co.bitrate_switch_pending = false;
        if (co.bitrate_configured) {    /* aktivace bez nastavení: zůstat na současné */
            co_hw_set_bitrate(co.pending_bitrate);
        }
    }
    if (!configured()) {
        if (co.comm_ok) {
            co.comm_ok = false;
            co_hook_comm(false, now);
        }
        return;
    }
    if (co.boot_pending) {
        uint8_t zero = 0;
        if (co_hw_send((uint16_t)(COB_HB + co.node_id), &zero, 1)) {
            co.boot_pending = false;
            co.last_hb_tx = now;
            /* Samostatný start (jako 0x1F80 bit 2): moduly nečekají na NMT start,
             * výstupy stejně odjistí až heartbeat reTerminalu. */
            co.nmt = NMT_OPERATIONAL;
        }
        return;
    }
    if (co.cfg->hb_producer_ms && now - co.last_hb_tx >= co.cfg->hb_producer_ms) {
        uint8_t st = co.nmt;
        if (co_hw_send((uint16_t)(COB_HB + co.node_id), &st, 1)) {
            co.last_hb_tx = now;
        }
    }

    uint16_t timeout = (uint16_t)co.cfg->hb_consumer;
    bool alive = co.master_seen && (timeout == 0 || now - co.master_last < timeout);
    if (co.master_alive && !alive) {
        co.emcy_hb_active = true;
        co_emcy(EMCY_HB_LOST, 0);
    } else if (!co.master_alive && alive && co.emcy_hb_active) {
        co.emcy_hb_active = false;
        co_emcy(EMCY_RESET, 0);
    }
    co.master_alive = alive;

    bool ok = alive && co.nmt == NMT_OPERATIONAL && !co.bus_off;
    if (ok != co.comm_ok) {
        co.comm_ok = ok;
        co_hook_comm(ok, now);
    }
}

/* ---------------- objektový slovník ---------------- */

static uint32_t rd(uint32_t *value, uint8_t *size, uint32_t v, uint8_t s)
{
    *value = v;
    *size = s;
    return 0;
}

static uint32_t scene_read(uint8_t n, uint8_t sub, uint32_t *value, uint8_t *size)
{
    const nr_scene_t *s = config_scene_c(co.cfg, n);
    const uint32_t *fx = (const uint32_t *)(const void *)&co.cfg->fx[n];
    switch (sub) {
    case 0: return rd(value, size, 0x15, 1);
    case 1: return rd(value, size, s->color1, 4);
    case 2: return rd(value, size, s->color2, 4);
    case 3: return rd(value, size, s->anim, 1);
    case 4: return rd(value, size, s->period_ms, 2);
    case 5: return rd(value, size, s->param, 1);
    case 6: return rd(value, size, 0, 1);
    case 0x10: case 0x11: case 0x12: case 0x13: case 0x14: case 0x15:
        return rd(value, size, fx[sub - 0x10], 4);
    default: return SDO_ABORT_NO_SUB;
    }
}

static uint32_t scene_write(uint8_t n, uint8_t sub, uint32_t v)
{
    nr_scene_t *s = config_scene(co.cfg, n);
    switch (sub) {
    case 1: s->color1 = v; return 0;
    case 2: s->color2 = v; return 0;
    case 3: if (v >= ANIM_COUNT && v != ANIM_FX) return SDO_ABORT_RANGE; s->anim = (uint8_t)v; return 0;
    case 4: if (v < 50 || v > 60000) return SDO_ABORT_RANGE; s->period_ms = (uint16_t)v; return 0;
    case 5: if (v > 255) return SDO_ABORT_RANGE; s->param = (uint8_t)v; return 0;
    case 6:
        if (v != 1) return SDO_ABORT_RANGE;
        config_default_scene(co.cfg, co.product, n);
        return 0;
    case 0x10: case 0x11: case 0x12: case 0x13: case 0x14:
        co.fx_stage[sub - 0x10] = v;
        return 0;
    case 0x15: {
        /* poslední slovo: převzít celý popis najednou a přepnout scénu na efekt z editoru */
        co.fx_stage[5] = v;
        nr_fx_t f;
        memcpy(&f, co.fx_stage, sizeof f);
        if (f.type >= FX_TYPES) return SDO_ABORT_RANGE;
        co.cfg->fx[n] = f;
        s->anim = ANIM_FX;
        return 0;
    }
    case 0: return SDO_ABORT_READONLY;
    default: return SDO_ABORT_NO_SUB;
    }
}

static bool has_leds(void) { return co.product == PRODUCT_LIGHT || co.product == PRODUCT_TOUCH; }

uint32_t od_read(uint16_t index, uint8_t sub, uint32_t *value, uint8_t *size)
{
    nr_config_t *c = co.cfg;
    switch (index) {
    case 0x1000: return sub == 0 ? rd(value, size, 0, 4) : SDO_ABORT_NO_SUB;
    case 0x1001: return sub == 0 ? rd(value, size, co.error_register, 1) : SDO_ABORT_NO_SUB;
    case 0x1010:
    case 0x1011:
        if (sub == 0) return rd(value, size, 1, 1);
        if (sub == 1) return rd(value, size, 1, 4);
        return SDO_ABORT_NO_SUB;
    case 0x1016:
        if (sub == 0) return rd(value, size, 1, 1);
        if (sub == 1) return rd(value, size, c->hb_consumer, 4);
        return SDO_ABORT_NO_SUB;
    case 0x1017: return sub == 0 ? rd(value, size, c->hb_producer_ms, 2) : SDO_ABORT_NO_SUB;
    case 0x1018:
        if (sub == 0) return rd(value, size, 4, 1);
        if (sub <= 4) return rd(value, size, co.identity[sub - 1], 4);
        return SDO_ABORT_NO_SUB;
    case 0x2000:
        switch (sub) {
        case 0: return rd(value, size, 7, 1);
        case 1: return rd(value, size, c->role, 1);
        case 2: return rd(value, size, c->pixel_count, 2);
        case 3: return rd(value, size, c->pixel_type, 1);
        case 4: return rd(value, size, c->color_order, 2);
        case 5: return rd(value, size, c->max_brightness, 1);
        case 6: return rd(value, size, c->lost_scene, 1);
        case 7: return rd(value, size, c->lit_pixels, 1);
        default: return SDO_ABORT_NO_SUB;
        }
    case 0x2200:
        if (co.product != PRODUCT_BUTTON) return SDO_ABORT_NO_OBJECT;
        switch (sub) {
        case 0: return rd(value, size, 9, 1);
        case 5: case 6: case 7: case 8:
            return rd(value, size, (c->btn_modes >> (2u * (sub - 5u))) & 3u, 1);
        case 9: return rd(value, size, c->btn_toggle_keep, 1);
        case 1: return rd(value, size, c->debounce_ms, 1);
        case 2: return rd(value, size, c->hold_ms, 2);
        case 3: return rd(value, size, c->lamp_max_pct, 1);
        case 4: return rd(value, size, c->tpdo_period_ms, 2);
        default: return SDO_ABORT_NO_SUB;
        }
    case 0x2300:
        if (co.product != PRODUCT_TOUCH) return SDO_ABORT_NO_OBJECT;
        switch (sub) {
        case 0: return rd(value, size, 8, 1);
        case 1: return rd(value, size, c->touch_threshold, 2);
        case 2: return rd(value, size, c->steps_per_rev, 1);
        case 3: return rd(value, size, c->led_feedback, 1);
        case 4: return rd(value, size, c->led_reverse, 1);
        case 5: return rd(value, size, c->led_offset, 1);
        case 6: return rd(value, size, c->tpdo_period_ms, 2);
        case 7: return rd(value, size, c->tpdo_inhibit_ms, 2);
        case 8: return rd(value, size, c->tap_max_ms, 2);
        default: return SDO_ABORT_NO_SUB;
        }
    default:
        if (index >= 0x2100 && index < 0x2100 + NR_SCENES) {
            return has_leds() ? scene_read((uint8_t)(index - 0x2100), sub, value, size) : SDO_ABORT_NO_OBJECT;
        }
        if (index == 0x2400) {
            if (!has_leds()) return SDO_ABORT_NO_OBJECT;
            switch (sub) {
            case 0: return rd(value, size, 6, 1);
            case 4: return rd(value, size, co.dirty ? 1u : 0u, 1);
            case 5: return rd(value, size, c->show_mask, 4);
            case 6: return rd(value, size, c->show_slot_ms, 2);
            case 1: case 2: case 3: return co_hook_od_read(index, sub, value, size);
            default: return SDO_ABORT_NO_SUB;
            }
        }
        if (index == 0x2210 && co.product != PRODUCT_BUTTON) {
            return SDO_ABORT_NO_OBJECT;
        }
        if (index == 0x2001 || index == 0x2002 || index == 0x2210 || index == 0x2F00 || index == 0x1F51 || index == 0x1F56) {
            return co_hook_od_read(index, sub, value, size);
        }
        return SDO_ABORT_NO_OBJECT;
    }
}

static uint32_t check_range(uint32_t v, uint32_t lo, uint32_t hi)
{
    return (v < lo || v > hi) ? SDO_ABORT_RANGE : 0;
}

static uint32_t od_write_inner(uint16_t index, uint8_t sub, uint32_t v, uint8_t size)
{
    nr_config_t *c = co.cfg;
    uint32_t cur = 0;
    uint8_t cur_size = 0;
    uint32_t abort = od_read(index, sub, &cur, &cur_size);
    if (abort) {
        return abort;
    }
    if (size && size != cur_size) {
        return SDO_ABORT_LENGTH;
    }
    switch (index) {
    case 0x1010:
        if (sub != 1) return SDO_ABORT_READONLY;
        if (v != 0x65766173u) return SDO_ABORT_STORE;           /* "save" */
        return co_hook_store() ? 0 : SDO_ABORT_STORE;
    case 0x1011:
        if (sub != 1) return SDO_ABORT_READONLY;
        if (v != 0x64616F6Cu) return SDO_ABORT_STORE;           /* "load" */
        co_hook_restore_defaults();
        return 0;
    case 0x1016:
        if (sub != 1) return SDO_ABORT_READONLY;
        /* uzel 1–127, timeout 200–10000 ms: 0 by ztrátu terminálu nikdy nepoznal */
        if ((v >> 24) != 0 || ((v >> 16) & 0xFFu) < 1u || ((v >> 16) & 0xFFu) > 127u
            || (v & 0xFFFFu) < 200u || (v & 0xFFFFu) > 10000u) {
            return SDO_ABORT_RANGE;
        }
        c->hb_consumer = v;
        return 0;
    case 0x1017:
        if ((abort = check_range(v, 50, 10000))) return abort;
        c->hb_producer_ms = (uint16_t)v;
        return 0;
    case 0x2000:
        switch (sub) {
        case 1: if ((abort = check_range(v, 0, 2))) return abort; c->role = (uint8_t)v; return 0;
        case 2: if ((abort = check_range(v, 1, 150))) return abort; c->pixel_count = (uint16_t)v; return 0;
        case 3: if ((abort = check_range(v, 0, 1))) return abort; c->pixel_type = (uint8_t)v; return 0;
        case 4: c->color_order = (uint16_t)v; return 0;
        case 5: c->max_brightness = (uint8_t)v; return 0;
        case 6: if ((abort = check_range(v, 0, NR_SCENES - 1))) return abort; c->lost_scene = (uint8_t)v; return 0;
        case 7: if ((abort = check_range(v, 0, 150))) return abort; c->lit_pixels = (uint8_t)v; return 0;
        default: return SDO_ABORT_READONLY;
        }
    case 0x2200:
        switch (sub) {
        case 1: if ((abort = check_range(v, 1, 200))) return abort; c->debounce_ms = (uint8_t)v; return 0;
        case 2: if ((abort = check_range(v, 100, 10000))) return abort; c->hold_ms = (uint16_t)v; return 0;
        case 3: if ((abort = check_range(v, 0, 100))) return abort; c->lamp_max_pct = (uint8_t)v; return 0;
        case 4: if ((abort = check_range(v, 20, 10000))) return abort; c->tpdo_period_ms = (uint16_t)v; return 0;
        case 5: case 6: case 7: case 8: {
            if ((abort = check_range(v, 0, 2))) return abort;
            unsigned sh = 2u * (sub - 5u);
            c->btn_modes = (uint8_t)((c->btn_modes & ~(3u << sh)) | (v << sh));
            return 0;
        }
        case 9: if ((abort = check_range(v, 0, 1))) return abort; c->btn_toggle_keep = (uint8_t)v; return 0;
        default: return SDO_ABORT_READONLY;
        }
    case 0x2300:
        switch (sub) {
        case 1: if ((abort = check_range(v, 10, 10000))) return abort; c->touch_threshold = (uint16_t)v; return 0;
        case 2: if ((abort = check_range(v, 4, 120))) return abort; c->steps_per_rev = (uint8_t)v; return 0;
        case 3: c->led_feedback = v ? 1 : 0; return 0;
        case 4: c->led_reverse = v ? 1 : 0; return 0;
        case 5: if ((abort = check_range(v, 0, 149))) return abort; c->led_offset = (uint8_t)v; return 0;
        case 6: if ((abort = check_range(v, 20, 10000))) return abort; c->tpdo_period_ms = (uint16_t)v; return 0;
        case 7: if ((abort = check_range(v, 0, 1000))) return abort; c->tpdo_inhibit_ms = (uint16_t)v; return 0;
        case 8: if ((abort = check_range(v, 50, 2000))) return abort; c->tap_max_ms = (uint16_t)v; return 0;
        default: return SDO_ABORT_READONLY;
        }
    default:
        if (index >= 0x2100 && index < 0x2100 + NR_SCENES) {
            return scene_write((uint8_t)(index - 0x2100), sub, v);
        }
        if (index == 0x2400) {
            switch (sub) {
            case 5: c->show_mask = v; return 0;
            case 6: if ((abort = check_range(v, 500, 60000))) return abort; c->show_slot_ms = (uint16_t)v; return 0;
            case 1: case 2: case 3: return co_hook_od_write(index, sub, v, size);
            default: return SDO_ABORT_READONLY;
            }
        }
        if (index == 0x2001 || index == 0x2002 || index == 0x2210 || index == 0x2F00 || index == 0x1F51 || index == 0x1F56) {
            return co_hook_od_write(index, sub, v, size);
        }
        return SDO_ABORT_READONLY;
    }
}

static bool is_config_object(uint16_t index, uint8_t sub)
{
    if (index == 0x1016 || index == 0x1017 || index == 0x2000 || index == 0x2200 || index == 0x2300) {
        return true;
    }
    if (index >= 0x2100 && index < 0x2100 + NR_SCENES) {
        return sub != 0x10 && sub != 0x11 && sub != 0x12 && sub != 0x13 && sub != 0x14;
    }
    return index == 0x2400 && (sub == 5 || sub == 6);
}

uint32_t od_write(uint16_t index, uint8_t sub, uint32_t v, uint8_t size)
{
    uint32_t abort = od_write_inner(index, sub, v, size);
    if (abort == 0) {
        if (is_config_object(index, sub)) {
            co.dirty = true;
        } else if ((index == 0x1010 && sub == 1) || (index == 0x2400 && sub == 3)) {
            co.dirty = false;            /* uloženo / zahozeno */
        } else if (index == 0x1011 && sub == 1) {
            co.dirty = true;             /* výchozí hodnoty v RAM, ještě neuložené */
        }
    }
    return abort;
}

bool co_config_dirty(void) { return co.dirty; }
