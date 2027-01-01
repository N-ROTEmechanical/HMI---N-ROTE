/*
 * Dvojitá chyba ECC ve flash (např. výpadek napájení při zápisu či mazání)
 * vyvolá NMI. NMI_Handler (startup.c) příznak smaže, zvýší flash_ecc_errors
 * a vrátí se; čtení pak pokračuje s vadnými daty. Kontrola konfigurace
 * a obrazu FW (CRC přes celý obsah) proto stránku s chybou ECC odmítne
 * a použije se druhá kopie, místo nekonečných restartů.
 */
#ifndef NR_ECC_H
#define NR_ECC_H
#include <stdbool.h>
#include <stdint.h>

extern volatile uint32_t flash_ecc_errors;

#ifdef HOST_TEST
/* testy: náhrada čtení, které narazí na chybu ECC */
uint32_t ecc_mark(void);
bool ecc_clean_since(uint32_t mark);
#else
static inline uint32_t ecc_mark(void) { return flash_ecc_errors; }
static inline bool ecc_clean_since(uint32_t mark) { return flash_ecc_errors == mark; }
#endif

#endif
