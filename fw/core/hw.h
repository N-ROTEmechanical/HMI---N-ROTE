/* Nízkoúrovňové služby STM32G0B1 (bez HAL, jen CMSIS). */
#ifndef NR_HW_H
#define NR_HW_H
#include <stdbool.h>
#include <stdint.h>
#include "stm32g0b1xx.h"

#define CORE_HZ 64000000u

extern volatile uint32_t hw_ms;

void hw_clock_init(void);           /* HSI16 -> PLL 64 MHz, SysTick 1 ms */
void hw_watchdog_start(uint16_t ms); /* IWDG, jde zavolat znovu s jiným časem */
static inline void hw_watchdog_kick(void) { IWDG->KR = 0xAAAA; }
static inline uint32_t hw_now(void) { return hw_ms; }
uint32_t hw_serial(void);           /* CRC32 z 96bit UID */
void hw_reset(void);
void hw_delay_ms(uint32_t ms);
/* Zapne tlačítko BOOT (pin BOOT0) pro opakované nahrávání přes USB DFU. */
void hw_enable_boot_pin(void);

void gpio_output(GPIO_TypeDef *port, unsigned pin);
void gpio_input(GPIO_TypeDef *port, unsigned pin, unsigned pull);   /* 0 nic, 1 up, 2 down */
void gpio_alt(GPIO_TypeDef *port, unsigned pin, unsigned af, bool open_drain);
static inline void gpio_set(GPIO_TypeDef *port, unsigned pin, bool on)
{
    port->BSRR = on ? (1u << pin) : (1u << (pin + 16u));
}

#endif
