/* Rozhraní mezi jádrem (core) a aplikací desky (apps/light|button|touch). */
#ifndef NR_APP_H
#define NR_APP_H
#include <stdbool.h>
#include <stdint.h>
#include "config.h"

extern const uint8_t app_product;

void app_init(nr_config_t *cfg, uint32_t now);
void app_poll(uint32_t now, bool comm_ok);
void app_rpdo(uint8_t n, const uint8_t *data, uint8_t len, uint32_t now);
void app_sync(uint32_t now);
void app_comm(bool ok, uint32_t now);
void app_identify(uint16_t seconds, uint32_t now);
/* Před přechodem do zavaděče: zhasnout LED, vypnout výstupy. */
void app_shutdown(void);
/* 0x2002: živý stav aplikace (jen čtení) */
uint32_t app_od_status(uint8_t sub, uint32_t *value, uint8_t *size);
/* 2400:01 náhled scény z editoru (0xFF = konec); moduly bez LED nic nedělají. */
void app_preview(uint8_t scene, uint16_t timeout_s, uint32_t now);
uint8_t app_preview_scene(void);
/* CAN-button 2210:01: stav vypínačů (ostatní moduly 0 / nic) */
uint8_t app_switch_state(void);
bool app_switch_set(uint8_t mask, uint8_t values);

#endif
