/* Výstup pro adresovatelné LED (WS2812B RGB, WS2814F RGBW) přes TIM2_CH1 + DMA. */
#ifndef NR_WS2812_H
#define NR_WS2812_H
#include <stdbool.h>
#include <stdint.h>
#include "led_engine.h"

typedef struct {
    uint32_t started, done, dma_errors, timeouts, last_slots;
} ws_stats_t;
extern ws_stats_t ws_stats;     /* diagnostika (DIAG build) */

void ws_init(void);
bool ws_busy(void);
/* Zahájí odeslání snímku, vrací false když běží předchozí. */
bool ws_show(const px_t *px, uint16_t n, uint8_t pixel_type, uint16_t order);
/* Převede pixely na sloty (sdíleno s testy). Vrací počet slotů včetně resetu. */
uint32_t ws_encode(uint8_t *slots, const px_t *px, uint16_t n, uint8_t pixel_type, uint16_t order);

#define WS_BIT_TICKS   80u    /* 1,25 us při 64 MHz (T0L <= 1 us pro WS2814) */
#define WS_ZERO_TICKS  20u    /* 0,31 us */
#define WS_ONE_TICKS   44u    /* 0,69 us */
#define WS_RESET_SLOTS 240u   /* ~315 us nízká úroveň (WS2812B-V5 i WS2814 >= 280 us) */
#define WS_MAX_SLOTS   (LED_MAX_PIXELS * 32u + WS_RESET_SLOTS + 1u)

#endif
