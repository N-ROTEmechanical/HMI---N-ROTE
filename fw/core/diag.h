/*
 * Diagnostický záznam (jen build DIAG=1, nrote-light-diag.bin).
 * 3 s po startu zapíše stav do flash stránky 61 (0x0801E800, 64 B),
 * jde přečíst přes USB DFU:  dfu-util -a 0 -s 0x0801E800:64 -U diag.bin
 * a dekódovat:  tools/diag_decode.py diag.bin
 */
#ifndef NR_DIAG_H
#define NR_DIAG_H
#include <stdint.h>

#define DIAG_PAGE   61u
#define DIAG_ADDR   0x0801E800u
#define DIAG_MAGIC  0x47414944u   /* "DIAG" */

typedef struct {
    uint32_t magic;
    uint32_t boot_count;      /* předchozí + 1 */
    uint32_t reset_flags;     /* RCC->CSR při startu */
    uint32_t optr;
    uint32_t rcc_cfgr;        /* SWS: zdroj hodin */
    uint32_t uptime_ms;
    uint32_t frames_started;
    uint32_t frames_done;
    uint32_t dma_errors;
    uint32_t dma_timeouts;
    uint32_t last_slots;
    uint32_t pa0_samples;     /* vzorky PA0 během ~30 ms */
    uint32_t pa0_high;        /* z toho v 1 */
    uint32_t gpioa_moder_afrl;/* MODER[1:0] PA0 << 16 | AFSEL0 */
    uint32_t state;           /* comm | nmt<<8 | node<<16 | scene<<24 */
    uint32_t cfg;             /* pixel_count | type<<16 | max_brightness<<24 */
} diag_t;

void diag_boot(void);
void diag_poll(uint32_t now);

#endif
