#include "hw.h"
#include "crc.h"

volatile uint32_t hw_ms;

void SysTick_Handler(void)
{
    ++hw_ms;
}

void hw_clock_init(void)
{
    /* Flash: 2 wait states pro 64 MHz, prefetch + cache */
    FLASH->ACR = (FLASH->ACR & ~FLASH_ACR_LATENCY) | FLASH_ACR_LATENCY_1 | FLASH_ACR_PRFTEN | FLASH_ACR_ICEN;
    while ((FLASH->ACR & FLASH_ACR_LATENCY) != FLASH_ACR_LATENCY_1) {
    }
    /* PLL: HSI16 /1 *8 = 128 MHz VCO, R /2 = 64 MHz */
    RCC->CR &= ~RCC_CR_PLLON;
    while (RCC->CR & RCC_CR_PLLRDY) {
    }
    RCC->PLLCFGR = RCC_PLLCFGR_PLLSRC_HSI
                 | (0u << RCC_PLLCFGR_PLLM_Pos)
                 | (8u << RCC_PLLCFGR_PLLN_Pos)
                 | (1u << RCC_PLLCFGR_PLLR_Pos)
                 | RCC_PLLCFGR_PLLREN;
    RCC->CR |= RCC_CR_PLLON;
    while (!(RCC->CR & RCC_CR_PLLRDY)) {
    }
    RCC->CFGR = (RCC->CFGR & ~RCC_CFGR_SW) | (2u << RCC_CFGR_SW_Pos);
    while ((RCC->CFGR & RCC_CFGR_SWS) != (2u << RCC_CFGR_SWS_Pos)) {
    }
    SystemCoreClock = CORE_HZ;
    SysTick_Config(CORE_HZ / 1000u);
    NVIC_SetPriority(SysTick_IRQn, 0);
    RCC->IOPENR |= RCC_IOPENR_GPIOAEN | RCC_IOPENR_GPIOBEN | RCC_IOPENR_GPIOCEN;
    (void)RCC->IOPENR;
}

void hw_watchdog_start(void)
{
    IWDG->KR = 0xCCCC;
    IWDG->KR = 0x5555;
    IWDG->PR = 3;          /* 32 kHz / 32 = 1 kHz */
    IWDG->RLR = 1000;      /* ~1 s */
    while (IWDG->SR != 0) {
    }
    IWDG->KR = 0xAAAA;
}

uint32_t hw_serial(void)
{
    return crc32((const void *)UID_BASE, 12);
}

void hw_reset(void)
{
    NVIC_SystemReset();
}

void hw_delay_ms(uint32_t ms)
{
    uint32_t start = hw_ms;
    while (hw_ms - start < ms) {
        hw_watchdog_kick();
    }
}

static void set_mode(GPIO_TypeDef *port, unsigned pin, unsigned mode)
{
    port->MODER = (port->MODER & ~(3u << (2u * pin))) | (mode << (2u * pin));
}

void gpio_output(GPIO_TypeDef *port, unsigned pin)
{
    port->OTYPER &= ~(1u << pin);
    set_mode(port, pin, 1);
}

void gpio_input(GPIO_TypeDef *port, unsigned pin, unsigned pull)
{
    port->PUPDR = (port->PUPDR & ~(3u << (2u * pin))) | (pull << (2u * pin));
    set_mode(port, pin, 0);
}

void gpio_alt(GPIO_TypeDef *port, unsigned pin, unsigned af, bool open_drain)
{
    unsigned shift = 4u * (pin % 8u);
    port->AFR[pin / 8u] = (port->AFR[pin / 8u] & ~(15u << shift)) | (af << shift);
    if (open_drain) {
        port->OTYPER |= 1u << pin;
    } else {
        port->OTYPER &= ~(1u << pin);
    }
    port->OSPEEDR |= 3u << (2u * pin);
    set_mode(port, pin, 2);
}
