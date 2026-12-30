#ifndef NR_NVM_H
#define NR_NVM_H
#include <stdbool.h>
#include "config.h"
/* Konfigurace ve dvou stránkách flash (ping-pong, sekvenční číslo + CRC32). */
bool nvm_load(nr_config_t *c);
/* Adresa a rychlost z nejnovější konfigurace, i když ji uložila jiná verze FW.
 * Po aktualizaci přes CAN tak modul nikdy nepřijde o adresu. */
bool nvm_load_address(uint8_t *node_id, uint8_t *bitrate);
bool nvm_save(nr_config_t *c);
/* Smaže stránku a zapíše len bajtů (násobek 8). */
bool nvm_write_page(unsigned page, const uint64_t *data, uint32_t len);

#endif
