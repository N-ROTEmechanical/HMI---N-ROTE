/* Logika tlačítek a kontrolek bez hardwaru (testuje se na PC). */
#ifndef NR_BUTTON_LOGIC_H
#define NR_BUTTON_LOGIC_H
#include <stdbool.h>
#include <stdint.h>

enum { LAMP_OFF = 0, LAMP_ON = 1, LAMP_BLINK_SLOW = 2, LAMP_BLINK_FAST = 3, LAMP_BREATHE = 4 };

typedef struct {
    uint8_t sample;          /* poslední surový vzorek */
    uint8_t stable;          /* odrušený stav, bit = sepnuto */
    uint8_t hold;            /* bit = drženo déle než práh */
    uint8_t boot_held;       /* bit = drženo už při startu (bez stisku/držení) */
    uint8_t edges[4];        /* čítače stisků (rolující) */
    uint32_t changed_at[4];
    uint32_t pressed_at[4];
} btn_state_t;

/* Výchozí stav = aktuální vstupy. Tlačítko držené při startu se nepočítá jako stisk. */
void btn_init(btn_state_t *s, uint8_t raw, uint32_t now);
/* Vrací true, pokud se změnil stav nebo příznak držení. */
bool btn_update(btn_state_t *s, uint8_t raw, uint32_t now, uint8_t debounce_ms, uint16_t hold_ms);
/* TPDO1: [stav, čítač1..4, držení] */
void btn_tpdo(const btn_state_t *s, uint8_t out[6]);
/* Střída kontrolky 0..1000 promile pro daný režim a čas */
uint16_t lamp_duty(uint8_t mode, uint32_t now, uint8_t max_pct);

#endif
