/* Společný LED engine: scény a animace běží v modulu, po CAN chodí jen číslo scény. */
#ifndef NR_LED_ENGINE_H
#define NR_LED_ENGINE_H
#include <stdbool.h>
#include <stdint.h>
#include "config.h"

#define LED_MAX_PIXELS 150u
/*
 * Proudový strop snímku: součet všech kanálů (0..255) přes všechny pixely.
 * Nad ním se celý snímek úměrně ztlumí. 32000 = 50 px plné RGBW bílé na 63 %
 * (dřívější strop 160), krátký maják (9 pater) tak svítí vždy na plno.
 */
#define LED_POWER_BUDGET 32000u

typedef struct { uint8_t r, g, b, w; } px_t;

void led_init(const nr_config_t *cfg, uint32_t now);
/* Nová scéna z RPDO. Stejná scéna animaci nerestartuje (pokud není restart). */
void led_set_scene(uint8_t scene, uint8_t brightness, bool restart, uint32_t now);
/* Lokální přepsání (ztráta komunikace / identifikace). 0xFF = bez přepsání. */
void led_set_override(uint8_t scene, uint32_t now);
void led_on_sync(uint32_t now);
uint8_t led_current_scene(void);
/* Náhled scény z editoru přes vše kromě identifikace, 0xFF = konec. Po timeout_s
 * od posledního nastavení sám skončí (0 = bez limitu). */
void led_set_preview(uint8_t scene, uint16_t timeout_s, uint32_t now);
uint8_t led_preview(void);
/* Spočítá snímek do out[0..n-1], vrací počet pixelů. */
uint16_t led_render(px_t *out, uint32_t now);

/* Pomocné (i pro testy) */
px_t led_color(uint32_t rgbw);
px_t led_mix(px_t a, px_t b, uint8_t t);      /* t=0 -> a, 255 -> b */
px_t led_scale(px_t a, uint8_t k);

#endif
