/*
 * CAN-button: 4 suché kontakty (opto, aktivní v 0) a 4 kontrolky 24 V
 * (TIM3 PWM -> AND s OUTPUT_ARM -> TPS4H160).
 *
 * TPDO1 (0x180+id), 6 B, při změně a každých tpdo_period_ms (100 ms):
 *   [stav vstupů bit0-3, čítač stisků IN1, IN2, IN3, IN4 (rolující), držení bit0-3]
 * RPDO1 (0x200+id), 4 B: režim kontrolky L1..L4
 *   0 vyp, 1 svítí, 2 bliká pomalu (1 Hz), 3 bliká rychle (4 Hz), 4 dýchá
 *
 * OUTPUT_ARM = 1 jen když: NMT operational + živý heartbeat reTerminalu
 * + od navázání komunikace přišlo aspoň jedno RPDO1 (nebo běží identifikace).
 * Jinak ARM = 0 a PWM = 0, kontrolky zhasnou i při chybě FW (HW pull-down).
 */
#include "app.h"
#include "button_logic.h"
#include "canopen.h"
#include "hw.h"
#include "pinout.h"

#define PWM_TOP 5000u           /* 1 MHz / 5000 = 200 Hz (TPS4H160 má pomalé hrany) */

const uint8_t app_product = PRODUCT_BUTTON;

static nr_config_t *cfg;
static btn_state_t btn;
static uint8_t lamp_mode[4];
static bool comm, rpdo_seen, identifying;
static uint32_t identify_until, last_tpdo, last_sample;
static bool tpdo_pending = true;
static sw_state_t sw;
static bool sw_pending = true;

static uint8_t read_inputs(void)
{
    return (uint8_t)((~PIN_BTN_PORT->IDR >> PIN_BTN_FIRST) & 0x0Fu);
}

static void set_armed(bool on)
{
    gpio_set(PIN_ARM_PORT, PIN_ARM, on);
}

void app_init(nr_config_t *c, uint32_t now)
{
    cfg = c;
    set_armed(false);
    gpio_output(PIN_ARM_PORT, PIN_ARM);
    for (unsigned i = 0; i < 4; ++i) {
        gpio_input(PIN_BTN_PORT, PIN_BTN_FIRST + i, 0);   /* pull-up je na DPS u optočlenu */
    }
    RCC->APBENR1 |= RCC_APBENR1_TIM3EN;
    (void)RCC->APBENR1;
    TIM3->PSC = (CORE_HZ / 1000000u) - 1u;
    TIM3->ARR = PWM_TOP - 1u;
    TIM3->CCMR1 = (6u << TIM_CCMR1_OC1M_Pos) | TIM_CCMR1_OC1PE | (6u << TIM_CCMR1_OC2M_Pos) | TIM_CCMR1_OC2PE;
    TIM3->CCMR2 = (6u << TIM_CCMR2_OC3M_Pos) | TIM_CCMR2_OC3PE | (6u << TIM_CCMR2_OC4M_Pos) | TIM_CCMR2_OC4PE;
    TIM3->CCER = TIM_CCER_CC1E | TIM_CCER_CC2E | TIM_CCER_CC3E | TIM_CCER_CC4E;
    TIM3->CCR1 = TIM3->CCR2 = TIM3->CCR3 = TIM3->CCR4 = 0;
    TIM3->EGR = TIM_EGR_UG;
    gpio_alt(PIN_LAMP1_PORT, PIN_LAMP1, AF_TIM3, false);
    gpio_alt(PIN_LAMP2_PORT, PIN_LAMP2, AF_TIM3, false);
    gpio_alt(PIN_LAMP3_PORT, PIN_LAMP3, AF_TIM3, false);
    gpio_alt(PIN_LAMP4_PORT, PIN_LAMP4, AF_TIM3, false);
    TIM3->CR1 = TIM_CR1_ARPE | TIM_CR1_CEN;
    hw_delay_ms(cfg->debounce_ms);
    btn_init(&btn, read_inputs(), now);
    sw_init(&sw, &btn);
}

void app_comm(bool ok, uint32_t now)
{
    (void)now;
    comm = ok;
    rpdo_seen = false;          /* po obnově komunikace čekat na nový povel */
    if (!ok && !cfg->btn_toggle_keep) {
        sw.state = 0;           /* bezpečné: po výpadku vše vypnuto */
    }
    sw_pending = true;
    for (unsigned i = 0; i < 4; ++i) {
        lamp_mode[i] = LAMP_OFF;
    }
    tpdo_pending = true;
}

void app_rpdo(uint8_t n, const uint8_t *d, uint8_t len, uint32_t now)
{
    (void)now;
    if (n == 2 && len >= 2) {   /* [maska, hodnoty] stavu vypínačů */
        if (sw_set(&sw, cfg->btn_modes, d[0], d[1])) {
            sw_pending = true;
        }
        return;
    }
    if (n != 1 || len < 4) {
        return;
    }
    for (unsigned i = 0; i < 4; ++i) {
        lamp_mode[i] = d[i] <= LAMP_BREATHE ? d[i] : LAMP_OFF;
    }
    rpdo_seen = true;
}

void app_sync(uint32_t now)
{
    (void)now;
}

void app_identify(uint16_t seconds, uint32_t now)
{
    identifying = seconds != 0;
    identify_until = now + seconds * 1000u;
}

void app_poll(uint32_t now, bool comm_ok)
{
    (void)comm_ok;
    if (identifying && (int32_t)(now - identify_until) >= 0) {
        identifying = false;
    }
    if (now != last_sample) {
        last_sample = now;
        if (btn_update(&btn, read_inputs(), now, cfg->debounce_ms, cfg->hold_ms)) {
            tpdo_pending = true;
        }
        if (sw_update(&sw, &btn, cfg->btn_modes, comm || cfg->btn_toggle_keep)) {
            sw_pending = true;
        }
    }
    if (tpdo_pending || now - last_tpdo >= cfg->tpdo_period_ms) {
        uint8_t d[6];
        btn_tpdo(&btn, d);
        bool sent = co_tpdo(1, d, 6);
        uint8_t d2[2] = { sw.state, sw_mask(cfg->btn_modes) };
        if (sent && co_tpdo(2, d2, 2)) {
            sw_pending = false;
        }
        if (sent) {
            tpdo_pending = false;
            last_tpdo = now;
        } else if (!comm) {
            last_tpdo = now;
        }
    } else if (sw_pending) {
        uint8_t d2[2] = { sw.state, sw_mask(cfg->btn_modes) };
        if (co_tpdo(2, d2, 2)) {
            sw_pending = false;
        }
    }

    /* Kontrolky z RPDO1 jen se živou komunikací; místní reakce (stisk, vypínač) vždy. */
    bool remote_ok = comm && (rpdo_seen || identifying);
    bool armed = remote_ok;
    volatile uint32_t *ccr[4] = { &TIM3->CCR1, &TIM3->CCR2, &TIM3->CCR3, &TIM3->CCR4 };
    for (unsigned i = 0; i < 4; ++i) {
        uint8_t remote = identifying ? LAMP_BLINK_FAST : remote_ok ? lamp_mode[i] : LAMP_OFF;
        uint8_t mode = identifying ? remote : lamp_effective(cfg->btn_modes, i, &btn, &sw, remote);
        if (mode != remote) {
            armed = true;
        }
        uint32_t duty = lamp_duty(mode, now, cfg->lamp_max_pct);
        *ccr[i] = duty * PWM_TOP / 1000u;
    }
    if (!armed) {
        *ccr[0] = *ccr[1] = *ccr[2] = *ccr[3] = 0;
    }
    set_armed(armed);
}

void app_shutdown(void)
{
    set_armed(false);
}

uint32_t app_od_status(uint8_t sub, uint32_t *value, uint8_t *size)
{
    *size = 1;
    switch (sub) {
    case 0: *value = 4; return 0;
    case 1: *value = btn.stable; return 0;
    case 2: *value = (uint32_t)lamp_mode[0] | (uint32_t)lamp_mode[1] << 8
                   | (uint32_t)lamp_mode[2] << 16 | (uint32_t)lamp_mode[3] << 24; *size = 4; return 0;
    case 3: *value = (GPIOC->ODR >> PIN_ARM) & 1u; return 0;
    case 4: *value = sw.state; return 0;
    default: return SDO_ABORT_NO_SUB;
    }
}

void app_preview(uint8_t scene, uint16_t timeout_s, uint32_t now)
{
    (void)scene; (void)timeout_s; (void)now;
}

uint8_t app_preview_scene(void)
{
    return 0xFF;
}

uint8_t app_switch_state(void) { return sw.state; }

bool app_switch_set(uint8_t mask, uint8_t values)
{
    if (sw_set(&sw, cfg->btn_modes, mask, values)) {
        sw_pending = true;
    }
    return true;
}
