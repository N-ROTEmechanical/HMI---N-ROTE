#ifndef NR_FLASH_H
#define NR_FLASH_H
#include <stdbool.h>
#include <stdint.h>
/*
 * Zápis do interní flash. Stránku zavaděče odmítne, takže ji nemůže přepsat
 * ani chyba v aplikaci. Verze 128 kB má jedinou banku (stránky 0-63, BKER = 0).
 */
bool flash_erase_page(uint32_t addr);       /* smaže a ověří, že je prázdná */
bool flash_program(uint32_t addr, const void *data, uint32_t len);   /* násobek 8 B, zarovnaná adresa */
#endif
