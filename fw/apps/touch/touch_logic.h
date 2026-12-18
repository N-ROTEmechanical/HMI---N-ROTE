/* Vyhodnocení dotykového kolečka (8 prokládaných segmentů + střed + GUARD) bez HW. */
#ifndef NR_TOUCH_LOGIC_H
#define NR_TOUCH_LOGIC_H
#include <stdbool.h>
#include <stdint.h>

#define TOUCH_NO_ANGLE 0xFFFFu

enum {
    TF_RING = 0x01,      /* prst na segmentech, úhel platí */
    TF_CENTER = 0x02,    /* prst na středu E5 */
    TF_WATER = 0x04,     /* blokace: GUARD prstenec / voda, čeká se na uvolnění */
    TF_FAULT = 0x08,     /* chyba snímače (I2C, konfigurace) */
};

typedef struct {
    uint16_t threshold;
    uint8_t steps_per_rev;
    uint16_t tap_max_ms;
} touch_cfg_t;

typedef struct {
    uint16_t angle;          /* 0..359 nebo TOUCH_NO_ANGLE */
    uint8_t flags;
    int8_t steps;            /* kumulativní čítač kroků (rolující) */
    uint8_t taps;            /* čítač ťuknutí na střed (rolující) */
    /* interní */
    uint16_t angle10;        /* úhel v desetinách stupně */
    int16_t accum10;
    bool ring_active, center_active, rotated, blocked;
    uint32_t center_since, quiet_since;
} touch_state_t;

void touch_init(touch_state_t *s);
/* Úhel v desetinách stupně (0..3599) z 8 rozdílových čítačů, -1 = bez dotyku. */
int touch_angle10(const uint16_t ring[8], uint16_t threshold);
/* Vrací true, pokud se změnil stav pro TPDO. */
bool touch_update(touch_state_t *s, const uint16_t ring[8], uint16_t center, uint16_t guard,
                  bool fault, uint32_t now, const touch_cfg_t *cfg);
/* TPDO1: [úhel lo, úhel hi, příznaky, kroky, ťuknutí] */
void touch_tpdo(const touch_state_t *s, uint8_t out[5]);

#endif
