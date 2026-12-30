/* Společný main všech CAN modulů N-ROTE. */
#include "app.h"
#include "canopen.h"
#include "fdcan.h"
#include "hw.h"
#include "image.h"
#include "nvm.h"
#ifdef NR_DIAG
#include "diag.h"
#endif

nr_config_t g_cfg;
static uint32_t boot_ms;
static uint16_t preview_timeout_s = 120;
static uint32_t update_at;
static bool update_requested;
static bool rate_checked;

/* Hlavička obrazu pro zavaděč. Velikost, build a CRC doplní tools/fw_image.py. */
__attribute__((section(".fw_header"), used))
const image_header_t fw_header = {
    .magic = IMAGE_MAGIC,
    .size = 0xFFFFFFFFu,
    .version = (FW_VERSION_MAJOR << 16) | FW_VERSION_MINOR,
    .build = 0xFFFFFFFFu,
    .header_version = IMAGE_HEADER_VERSION,
    .reserved = { 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF },
};

/* Číst z flash, ne z fw_header: hodnoty doplněné po překladu by překladač nahradil původními. */
static const image_header_t *installed(void)
{
    return image_header((const void *)IMAGE_APP_ADDR);
}

/* Předá řízení zavaděči, který přijme nový FW po CAN. */
static void enter_bootloader(void)
{
    app_shutdown();
    mailbox_set(MAILBOX_CMD_UPDATE, 0);
    hw_reset();
}

int main(void)
{
#ifdef NR_DIAG
    diag_boot();
#endif
    hw_clock_init();
    if (!nvm_load(&g_cfg)) {
        config_defaults(&g_cfg, app_product);
    }
    (void)nvm_load_address(&g_cfg.node_id, &g_cfg.bitrate);
    config_upgrade(&g_cfg, app_product);
    uint32_t now = hw_now();
    app_init(&g_cfg, now);
    hw_watchdog_start(1000);
    fdcan_init(g_cfg.bitrate);
    co_init_t init = { app_product, hw_serial(), &g_cfg };
    co_init(&init, now);
    boot_ms = now;

    for (;;) {
        now = hw_now();
        fdcan_poll(now);
        uint8_t found = fdcan_found_bitrate();
        if (!rate_checked && found != 0xFFu) {
            rate_checked = true;
            if (found != g_cfg.bitrate) {       /* uložená byla špatně: opravit i pro zavaděč */
                g_cfg.bitrate = found;
                (void)nvm_save(&g_cfg);
            }
        }
        can_frame_t f;
        for (unsigned i = 0; i < 8u && fdcan_receive(&f); ++i) {
            co_rx(f.id, f.data, f.len, now);
        }
        co_set_bus_state(fdcan_bus_off(), fdcan_error_passive(), now);
        co_poll(now);
        app_poll(now, co_comm_ok());
#ifdef NR_DIAG
        diag_poll(now);
#endif
        if (update_requested && now - update_at >= 20u) {
            enter_bootloader();         /* odpověď na SDO už odešla */
        }
        if (now - boot_ms >= IMAGE_HEALTHY_MS && MAILBOX->fails != 0u) {
            mailbox_set(MAILBOX_CMD_NONE, 0);   /* FW běží v pořádku */
        }
        hw_watchdog_kick();
        __WFI();      /* SysTick nebo CAN přerušení probudí do 1 ms */
    }
}

/* --- napojení CANopen jádra na hardware --- */

bool co_hw_send(uint16_t id, const uint8_t *data, uint8_t len)
{
    return fdcan_send(id, data, len);
}

void co_hw_set_bitrate(uint8_t bitrate)
{
    fdcan_init(bitrate);
}

void co_hook_reset_node(void)
{
    hw_reset();
}

bool co_hook_store(void)
{
    return nvm_save(&g_cfg);
}

void co_hook_restore_defaults(void)
{
    uint8_t node = g_cfg.node_id, br = g_cfg.bitrate;
    config_defaults(&g_cfg, app_product);
    g_cfg.node_id = node;       /* adresa a rychlost zůstávají (mění se přes LSS) */
    g_cfg.bitrate = br;
}

void co_hook_rpdo(uint8_t n, const uint8_t *data, uint8_t len, uint32_t now)
{
    app_rpdo(n, data, len, now);
}

void co_hook_sync(uint32_t now)
{
    app_sync(now);
}

void co_hook_comm(bool ok, uint32_t now)
{
    app_comm(ok, now);
}

uint32_t co_hook_od_read(uint16_t index, uint8_t sub, uint32_t *value, uint8_t *size)
{
    if (index == 0x2001) {          /* diagnostika jádra */
        *size = 4;
        switch (sub) {
        case 0: *value = 7; *size = 1; return 0;
        case 1: *value = (hw_now() - boot_ms) / 1000u; return 0;
        case 2: *value = fdcan_tec(); *size = 1; return 0;
        case 3: *value = fdcan_rec(); *size = 1; return 0;
        case 4: *value = fdcan_bus_off_count(); return 0;
        case 5: *value = fdcan_rx_overruns(); return 0;
        case 6: *value = (FW_VERSION_MAJOR << 16) | FW_VERSION_MINOR; return 0;
        case 7: *value = installed()->build; return 0;
        default: return SDO_ABORT_NO_SUB;
        }
    }
    if (index == 0x2002) {
        return app_od_status(sub, value, size);
    }
    if (index == 0x2210) {                      /* CAN-button: stav vypínačů */
        if (sub == 0) { *size = 1; *value = 1; return 0; }
        if (sub != 1) return SDO_ABORT_NO_SUB;
        *size = 1;
        *value = app_switch_state();
        return 0;
    }
    if (index == 0x2400) {                      /* editor efektů */
        *size = sub == 2 ? 2 : 1;
        *value = sub == 1 ? app_preview_scene() : sub == 2 ? preview_timeout_s : 0u;
        return 0;
    }
    if (index == 0x1F51 || index == 0x1F56) {   /* CiA 302: řízení programu, CRC programu */
        *size = 1;
        *value = 1;                             /* 1F51:01 = 1: běží aplikace */
        if (sub > 1) return SDO_ABORT_NO_SUB;
        if (sub == 1 && index == 0x1F56) {
            *size = 4;
            *value = image_crc(installed());
        }
        return 0;
    }
    if (index == 0x2F00) {
        if (sub != 0) return SDO_ABORT_NO_SUB;
        *value = 0;
        *size = 2;
        return 0;
    }
    return SDO_ABORT_NO_OBJECT;
}

uint32_t co_hook_od_write(uint16_t index, uint8_t sub, uint32_t value, uint8_t size)
{
    (void)size;
    if (index == 0x2F00 && sub == 0) {
        app_identify((uint16_t)value, hw_now());
        return 0;
    }
    if (index == 0x2210 && sub == 1) {
        if (value > 0x0F) return SDO_ABORT_RANGE;
        app_switch_set(0x0F, (uint8_t)value);
        return 0;
    }
    if (index == 0x2400) {
        uint32_t now = hw_now();
        switch (sub) {
        case 1:
            if (value >= NR_SCENES && value != 0xFF) return SDO_ABORT_RANGE;
            app_preview((uint8_t)value, preview_timeout_s, now);
            return 0;
        case 2:
            preview_timeout_s = (uint16_t)value;
            if (app_preview_scene() != 0xFF) {
                app_preview(app_preview_scene(), preview_timeout_s, now);
            }
            return 0;
        case 3: {
            if (value != 1) return SDO_ABORT_RANGE;
            uint8_t node = g_cfg.node_id, br = g_cfg.bitrate;   /* adresa a rychlost zůstávají */
            if (!nvm_load(&g_cfg)) {
                config_defaults(&g_cfg, app_product);
            }
            g_cfg.node_id = node;
            g_cfg.bitrate = br;
            config_upgrade(&g_cfg, app_product);
            return 0;
        }
        default: return SDO_ABORT_READONLY;
        }
    }
    if (index == 0x1F51 && sub == 1) {
        if (value != 0) return SDO_ABORT_RANGE;
        update_requested = true;                /* 0 = zastavit aplikaci, přejít do zavaděče */
        update_at = hw_now();
        return 0;
    }
    return SDO_ABORT_READONLY;
}
