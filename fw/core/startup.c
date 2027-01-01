#include <stdint.h>
#include "stm32g0b1xx.h"
#include "ecc.h"

extern uint32_t _sidata, _sdata, _edata, _sbss, _ebss, _estack;
int main(void);
uint32_t SystemCoreClock = 16000000u;

void Reset_Handler(void);
void Default_Handler(void);
void NMI_Handler(void);
void SysTick_Handler(void);
void HardFault_Handler(void) __attribute__((weak, alias("Default_Handler")));
void fdcan_isr(void) __attribute__((weak, alias("Default_Handler")));
extern void (*const vector_table[16 + 32])(void);

void Reset_Handler(void)
{
    /*
     * Spuštěno skokem ze zavaděče (dfu-util :leave) místo resetu: na adrese 0
     * zůstává namapovaná systémová paměť (přerušení by šla do ROM) a hodiny
     * nastavené zavaděčem. Udělat čistý reset, po něm se startuje z flash.
     */
    RCC->APBENR2 |= RCC_APBENR2_SYSCFGEN;
    (void)RCC->APBENR2;
    if ((SYSCFG->CFGR1 & SYSCFG_CFGR1_MEM_MODE) != 0u) {
        NVIC_SystemReset();
    }
    SCB->VTOR = (uint32_t)vector_table;    /* zavaděč 0x08000000, aplikace 0x08004000 */
    uint32_t *src = &_sidata;
    for (uint32_t *dst = &_sdata; dst < &_edata;) {
        *dst++ = *src++;
    }
    for (uint32_t *dst = &_sbss; dst < &_ebss;) {
        *dst++ = 0;
    }
    main();
    for (;;) {
    }
}

volatile uint32_t flash_ecc_errors;

/* NMI: dvojitá chyba ECC ve flash se jen zaznamená (viz ecc.h), jiné NMI = restart watchdogem. */
void NMI_Handler(void)
{
    uint32_t e1 = FLASH->ECCR, e2 = FLASH->ECC2R;
    if ((e1 | e2) & FLASH_ECCR_ECCD) {
        if (e1 & FLASH_ECCR_ECCD) {
            FLASH->ECCR = FLASH_ECCR_ECCD;      /* rc_w1 */
        }
        if (e2 & FLASH_ECCR_ECCD) {
            FLASH->ECC2R = FLASH_ECCR_ECCD;
        }
        ++flash_ecc_errors;
        return;
    }
    for (;;) {
    }
}

void Default_Handler(void)
{
    for (;;) {
        /* watchdog provede reset */
    }
}

#pragma GCC diagnostic ignored "-Woverride-init"
__attribute__((section(".isr_vector"), used))
void (*const vector_table[16 + 32])(void) = {
    [2 ... 47] = Default_Handler,      /* GCC rozsah: vše ostatní -> Default */
    [0] = (void (*)(void))(&_estack),
    [1] = Reset_Handler,
    [2] = NMI_Handler,             /* NMI: chyba ECC flash */
    [3] = HardFault_Handler,
    [11] = Default_Handler,        /* SVC */
    [14] = Default_Handler,        /* PendSV */
    [15] = SysTick_Handler,
    [16 + TIM16_FDCAN_IT0_IRQn] = fdcan_isr,
};
