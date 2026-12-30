/*
 * TIM2 běží s periodou jednoho bitu, DMA při každém update přepíše CCR1
 * (preload) další hodnotou střídy. Bajtový buffer -> 32bit zápis do CCR1.
 * Ocas z nul drží linku v nule (reset/latch).
 */
#include "ws2812.h"
#include "hw.h"
#include "pinout.h"

#define DMAMUX_REQ_TIM2_UP 31u

static uint8_t slots[WS_MAX_SLOTS];
static bool running;
ws_stats_t ws_stats;
static uint32_t started;

void ws_init(void)
{
    RCC->APBENR1 |= RCC_APBENR1_TIM2EN;
    RCC->AHBENR |= RCC_AHBENR_DMA1EN;
    (void)RCC->AHBENR;
    TIM2->CR1 = 0;
    TIM2->PSC = 0;
    TIM2->ARR = WS_BIT_TICKS - 1u;
    TIM2->CCR1 = 0;
    TIM2->CCMR1 = (6u << TIM_CCMR1_OC1M_Pos) | TIM_CCMR1_OC1PE;   /* PWM1, preload */
    TIM2->CCER = TIM_CCER_CC1E;
    TIM2->CR1 = TIM_CR1_ARPE;
    TIM2->EGR = TIM_EGR_UG;
    DMAMUX1_Channel0->CCR = DMAMUX_REQ_TIM2_UP;
    gpio_alt(PIN_LED_DATA_PORT, PIN_LED_DATA, AF_TIM2_CH1, false);
    TIM2->CR1 |= TIM_CR1_CEN;
}

bool ws_busy(void)
{
    if (!running) {
        return false;
    }
    uint32_t isr = DMA1->ISR;
    if ((isr & (DMA_ISR_TCIF1 | DMA_ISR_TEIF1)) || hw_now() - started > 20u) {
        if (isr & DMA_ISR_TEIF1) {
            ++ws_stats.dma_errors;
        } else if (isr & DMA_ISR_TCIF1) {
            ++ws_stats.done;
        } else {
            ++ws_stats.timeouts;
        }
        TIM2->DIER = 0;
        DMA1_Channel1->CCR = 0;
        DMA1->IFCR = DMA_IFCR_CGIF1;
        TIM2->CCR1 = 0;
        running = false;
    }
    return running;
}

bool ws_show(const px_t *px, uint16_t n, uint8_t pixel_type, uint16_t order)
{
    if (ws_busy()) {
        return false;
    }
    if (n > LED_MAX_PIXELS) {
        n = LED_MAX_PIXELS;
    }
    uint32_t count = ws_encode(slots, px, n, pixel_type, order);
    DMA1_Channel1->CCR = 0;
    DMA1_Channel1->CPAR = (uint32_t)(uintptr_t)&TIM2->CCR1;
    DMA1_Channel1->CMAR = (uint32_t)(uintptr_t)slots;
    DMA1_Channel1->CNDTR = count;
    __DMB();
    /*
     * paměť 8 bit -> periferie 32 bit (DMA doplní nuly). Pozor: 16bit zápis
     * do 32bit TIM2->CCR1 se na APB zrcadlí do horní půlky (0x00140014),
     * výstup by pak byl celý snímek trvale v 1.
     */
    DMA1_Channel1->CCR = DMA_CCR_MINC | DMA_CCR_DIR | DMA_CCR_PSIZE_1 | DMA_CCR_PL_1 | DMA_CCR_EN;
    TIM2->DIER = TIM_DIER_UDE;
    running = true;
    ++ws_stats.started;
    ws_stats.last_slots = count;
    started = hw_now();
    return true;
}
