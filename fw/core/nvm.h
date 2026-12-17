#ifndef NR_NVM_H
#define NR_NVM_H
#include <stdbool.h>
#include "config.h"
/* Konfigurace ve dvou stránkách flash (ping-pong, sekvenční číslo + CRC32). */
bool nvm_load(nr_config_t *c);
bool nvm_save(nr_config_t *c);
#endif
