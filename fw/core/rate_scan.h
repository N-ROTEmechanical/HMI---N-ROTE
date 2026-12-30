/*
 * Hledání rychlosti sběrnice, když je v modulu uložená špatná.
 *
 * Spustí se jen tehdy, když modul od startu nepřijal žádný platný rámec a přitom
 * vidí chyby příjmu, tedy na sběrnici někdo mluví jinou rychlostí. Tichá sběrnice
 * nic nespustí. Nejdřív zkusí všechny rychlosti jen poslechem, aby nerušil ostatní.
 * Když nic nenajde, zkusí je i s potvrzováním: osamocený master bez ACK svůj rámec
 * nedokončí a poslechem ho přijmout nejde.
 */
#ifndef NR_RATE_SCAN_H
#define NR_RATE_SCAN_H
#include <stdbool.h>
#include <stdint.h>

#define RATE_SCAN_WAIT_MS  2000u
#define RATE_SCAN_DWELL_MS 300u     /* SYNC chodí po 100 ms, heartbeat po 250 ms */

typedef struct {
    uint8_t stored;         /* rychlost z konfigurace */
    uint8_t bitrate;        /* právě nastavená */
    bool listen_only;
    bool scanning;
    bool locked;            /* přišel platný rámec, dál se nic nehledá */
    uint8_t step;
    uint32_t since;
} rate_scan_t;

void rate_scan_init(rate_scan_t *s, uint8_t stored, uint32_t now);
/* true = přenastavit řadič na s->bitrate a s->listen_only */
bool rate_scan_poll(rate_scan_t *s, bool got_frame, bool rx_errors, uint32_t now);
#endif
