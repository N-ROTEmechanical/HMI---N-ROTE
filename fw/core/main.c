/* Společný main všech CAN modulů N-ROTE. */
#include "app.h"
#include "canopen.h"
#include "fdcan.h"
#include "hw.h"
#include "nvm.h"
#ifdef NR_DIAG
#include "diag.h"
#endif

nr_config_t g_cfg;
static uint32_t boot_ms;

int main(void)
{
#ifdef NR_DIAG
    diag_boot();
#endif
#ifndef NR_KEEP_BOOT_SEL
    hw_enable_boot_pin();
#endif
    hw_clock_init();
    if (!nvm_load(&g_cfg)) {
        config_defaults(&g_cfg, app_product);
    }
    config_upgrade(&g_cfg, app_product);
    uint32_t now = hw_now();
    app_init(&g_cfg, now);
    hw_watchdog_start();
    fdcan_init(g_cfg.bitrate);
    co_init_t init = { app_product, hw_serial(), &g_cfg };
    co_init(&init, now);
    boot_ms = now;

    for (;;) {
        now = hw_now();
        fdcan_poll(now);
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
        case 0: *value = 6; *size = 1; return 0;
        case 1: *value = (hw_now() - boot_ms) / 1000u; return 0;
        case 2: *value = fdcan_tec(); *size = 1; return 0;
        case 3: *value = fdcan_rec(); *size = 1; return 0;
        case 4: *value = fdcan_bus_off_count(); return 0;
        case 5: *value = fdcan_rx_overruns(); return 0;
        case 6: *value = (FW_VERSION_MAJOR << 16) | FW_VERSION_MINOR; return 0;
        default: return SDO_ABORT_NO_SUB;
        }
    }
    if (index == 0x2002) {
        return app_od_status(sub, value, size);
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
    return SDO_ABORT_READONLY;
}
