#include "diag.h"
#include "app.h"
#include "canopen.h"
#include "hw.h"
#include "image.h"
#include "led_engine.h"
#include "nvm.h"
#include "ws2812.h"

extern nr_config_t g_cfg;
static uint32_t reset_flags;
static uint8_t written;

void diag_boot(void)
{
    reset_flags = MAILBOX->reset_flags;    /* příznaky přečetl a smazal zavaděč */
}

void diag_poll(uint32_t now)
{
    if (written || now < 3000u) {
        return;
    }
    written = 1;
    const diag_t *old = (const diag_t *)DIAG_ADDR;
    diag_t d = { 0 };
    d.magic = DIAG_MAGIC;
    d.boot_count = old->magic == DIAG_MAGIC ? old->boot_count + 1u : 1u;
    d.reset_flags = reset_flags;
    d.optr = FLASH->OPTR;
    d.rcc_cfgr = RCC->CFGR;
    d.uptime_ms = now;
    d.frames_started = ws_stats.started;
    d.frames_done = ws_stats.done;
    d.dma_errors = ws_stats.dma_errors;
    d.dma_timeouts = ws_stats.timeouts;
    d.last_slots = ws_stats.last_slots;
    /* ~30 ms vzorkovat datový pin (snímek se posílá každých 20 ms) */
    uint32_t hi = 0, n = 0, start = hw_now();
    while (hw_now() - start < 30u) {
        for (unsigned i = 0; i < 64u; ++i) {
            hi += (GPIOA->IDR & 1u);
            ++n;
        }
        (void)ws_busy();
        hw_watchdog_kick();
    }
    d.pa0_samples = n;
    d.pa0_high = hi;
    d.gpioa_moder_afrl = ((GPIOA->MODER & 3u) << 16) | (GPIOA->AFR[0] & 0xFu);
    d.state = (co_comm_ok() ? 1u : 0u) | ((uint32_t)co_nmt_state() << 8)
            | ((uint32_t)co_node_id() << 16) | ((uint32_t)led_current_scene() << 24);
    d.cfg = (uint32_t)g_cfg.pixel_count | ((uint32_t)g_cfg.pixel_type << 16)
          | ((uint32_t)g_cfg.max_brightness << 24);
    uint64_t buf[(sizeof d + 7u) / 8u];
    __builtin_memcpy(buf, &d, sizeof d);
    (void)nvm_write_page(DIAG_PAGE, buf, sizeof buf);
}
