/*
 * Zavaděč CAN modulů N-ROTE (prvních 16 kB flash).
 *
 * Po resetu:
 *  1. aplikace požádala o aktualizaci -> přijímat nový FW po CAN,
 *  2. aplikace je poškozená, v odkladišti je celý platný FW -> doinstalovat ho,
 *  3. aplikace je platná a nepadá -> spustit ji,
 *  4. jinak zůstat na CANu a čekat na nový FW.
 *
 * Nový FW jde nejdřív do odkladiště. Aplikace se přepíše, až když je celý
 * a souhlasí CRC. Výpadek napájení v kterékoli chvíli proto modul nevyřadí.
 * Zavaděč sám sebe nikdy nepřepisuje. Jeho nová verze jde jen přes USB (ROM STM32).
 */
#include "boot_proto.h"
#include "config.h"
#include "fdcan.h"
#include "flash.h"
#include "hw.h"
#include "image.h"
#include "nvm.h"
#include "pinout.h"

#define APP   ((const void *)IMAGE_APP_ADDR)
#define STAGE ((const void *)IMAGE_STAGE_ADDR)

bool boot_hw_send(uint16_t id, const uint8_t *d, uint8_t len) { return fdcan_send(id, d, len); }
bool boot_hw_stage_erase(uint32_t offset) { return flash_erase_page(IMAGE_STAGE_ADDR + offset); }
bool boot_hw_stage_write(uint32_t offset, const uint8_t d[8]) { return flash_program(IMAGE_STAGE_ADDR + offset, d, 8); }

/* Zkopíruje odkladiště do aplikace. První stránka (vektory a hlavička) se zapíše
 * až nakonec, takže nedokončená kopie nikdy nevypadá jako platná aplikace. */
static bool install(void)
{
    uint32_t size = image_header(STAGE)->size;
    if (!flash_erase_page(IMAGE_APP_ADDR)) {
        return false;
    }
    for (uint32_t off = IMAGE_PAGE; off < size; off += IMAGE_PAGE) {
        uint32_t n = size - off < IMAGE_PAGE ? size - off : IMAGE_PAGE;
        if (!flash_erase_page(IMAGE_APP_ADDR + off)
            || !flash_program(IMAGE_APP_ADDR + off, (const uint8_t *)STAGE + off, n)) {
            return false;
        }
    }
    uint32_t first = size < IMAGE_PAGE ? size : IMAGE_PAGE;
    return flash_program(IMAGE_APP_ADDR, STAGE, first) && image_valid(APP, NR_PRODUCT);
}

__attribute__((noreturn)) static void start_app(uint32_t fails)
{
    mailbox_set(MAILBOX_CMD_NONE, fails);
    hw_watchdog_start(4000);        /* hlídá i start aplikace, ta si čas zkrátí na 1 s */
    const uint32_t *vec = APP;
    SCB->VTOR = IMAGE_APP_ADDR;
    __DSB();
    __asm volatile("msr msp, %0\n bx %1\n" : : "r"(vec[0]), "r"(vec[1]));
    __builtin_unreachable();
}

static uint8_t decide(uint32_t *fails)
{
    uint32_t flags = RCC->CSR;
    RCC->CSR |= RCC_CSR_RMVF;
    bool known = mailbox_ok();
    uint32_t cmd = known ? MAILBOX->cmd : MAILBOX_CMD_NONE;
    /* počítají se jen restarty watchdogem, ne vypnutí, tlačítko RESET ani příkaz */
    *fails = known && (flags & RCC_CSR_IWDGRSTF) ? MAILBOX->fails + 1u : 0u;
    MAILBOX->reset_flags = flags;
    mailbox_set(MAILBOX_CMD_NONE, *fails);

    if (cmd == MAILBOX_CMD_UPDATE) {
        return BOOT_WHY_REQUEST;
    }
    if (!image_valid(APP, NR_PRODUCT)) {
        if (!image_valid(STAGE, NR_PRODUCT)) {
            return BOOT_WHY_NO_APP;
        }
        if (!install()) {
            return BOOT_WHY_INSTALL;
        }
        *fails = 0;
    }
    if (*fails >= IMAGE_MAX_FAILS) {
        return BOOT_WHY_CRASH;
    }
    start_app(*fails);
}

int main(void)
{
#ifndef NR_KEEP_BOOT_SEL
    hw_enable_boot_pin();
#endif
    uint32_t fails;
    uint8_t why = decide(&fails);

    hw_clock_init();
    hw_watchdog_start(2000);
#if NR_PRODUCT != 2
    gpio_set(PIN_LED_DATA_PORT, PIN_LED_DATA, false);       /* LED: klid na datech, žádné náhodné barvy */
    gpio_output(PIN_LED_DATA_PORT, PIN_LED_DATA);
#endif
    uint8_t node = NODE_ID_UNCONFIGURED, bitrate = BITRATE_500K;
    (void)nvm_load_address(&node, &bitrate);
    bool on_bus = node >= 1 && node <= 127;                 /* bez adresy zbývá jen USB */
    if (on_bus) {
        boot_init_t init = { node, NR_PRODUCT, why, hw_serial(), APP, STAGE };
        fdcan_init(bitrate);
        boot_init(&init, hw_now());
    }
    for (;;) {
        uint32_t now = hw_now();
        if (on_bus) {
            fdcan_poll(now);
            can_frame_t f;
            while (fdcan_receive(&f)) {
                boot_rx(f.id, f.data, f.len, now);
            }
            boot_action_t a = boot_poll(now);
            if (a == BOOT_ACT_INSTALL) {
                (void)install();        /* po resetu se případně dokončí z odkladiště */
            }
            if (a != BOOT_ACT_NONE) {
                mailbox_set(MAILBOX_CMD_NONE, 0);
                hw_reset();
            }
        } else if (now >= 30000u && image_valid(APP, NR_PRODUCT)) {
            hw_reset();
        }
        hw_watchdog_kick();
        __WFI();
    }
}
