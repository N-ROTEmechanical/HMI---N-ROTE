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
    /* nejdřív zpět na HSI16: PLL nejde vypnout, dokud z něj běží jádro */
    RCC->CR |= RCC_CR_HSION;
    while (!(RCC->CR & RCC_CR_HSIRDY)) {
    }
    RCC->CFGR &= ~RCC_CFGR_SW;
    while ((RCC->CFGR & RCC_CFGR_SWS) != 0u) {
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

void hw_watchdog_start(uint16_t ms)
{
    IWDG->KR = 0xCCCC;
    IWDG->KR = 0x5555;
    IWDG->PR = 3;          /* 32 kHz / 32 = 1 kHz */
    IWDG->RLR = ms;        /* nejvýš 4095 */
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

/*
 * Z výroby má STM32G0 nBOOT_SEL = 1: pin BOOT0 se ignoruje a do zavaděče (USB DFU)
 * se dostane jen prázdný čip. Po prvním nahrání přes USB by tlačítko BOOT nefungovalo.
 * Proto FW při startu jednou přepne nBOOT_SEL = 0 (BOOT0 = stav pinu PA14, legacy).
 * Ostatní bity option bytes (RDP, BOR, ...) zůstávají beze změny.
 * Zápis option bytes končí resetem (OBL_LAUNCH), ten zároveň smaže příznak
 * „prázdná flash“, takže se pak spouští aplikace.
 */
void hw_enable_boot_pin(void)
{
    uint32_t optr = FLASH->OPTR;
    if (!(optr & FLASH_OPTR_nBOOT_SEL)) {
        return;
    }
    if ((optr & FLASH_OPTR_RDP) != 0xAAu) {
        return;                 /* při aktivní ochraně čtení nic neměnit */
    }
    if (RCC->CSR & RCC_CSR_OBLRSTF) {
        RCC->CSR |= RCC_CSR_RMVF;
        return;                 /* zápis už proběhl a nevzal se: nezacyklit resety */
    }
    __disable_irq();
    while (FLASH->SR & FLASH_SR_BSY1) {
    }
    if (FLASH->CR & FLASH_CR_LOCK) {
        FLASH->KEYR = 0x45670123u;
        FLASH->KEYR = 0xCDEF89ABu;
    }
    if (FLASH->CR & FLASH_CR_OPTLOCK) {
        FLASH->OPTKEYR = 0x08192A3Bu;
        FLASH->OPTKEYR = 0x4C5D6E7Fu;
    }
    FLASH->SR = FLASH->SR;      /* smazat chybové příznaky */
    FLASH->OPTR = optr & ~FLASH_OPTR_nBOOT_SEL;
    FLASH->CR |= FLASH_CR_OPTSTRT;
    while (FLASH->SR & FLASH_SR_BSY1) {
    }
    FLASH->CR |= FLASH_CR_OBL_LAUNCH;   /* načte option bytes a resetuje čip */
    for (;;) {
    }
}
