#ifndef NR_CY8CMBR3116_H
#define NR_CY8CMBR3116_H
#include <stdbool.h>
#include <stdint.h>

#define CY8_ADDR            0x37u
#define CY8_SENSOR_EN       0x00u
#define CY8_FSS_EN          0x02u
#define CY8_SPO_CFG         0x4Cu
#define CY8_DEVICE_CFG2     0x4Fu
#define CY8_CONFIG_CRC      0x7Eu
#define CY8_CTRL_CMD        0x86u
#define CY8_CTRL_CMD_STATUS 0x88u
#define CY8_FAMILY_ID       0x8Fu
#define CY8_CALC_CRC        0x94u
#define CY8_BUTTON_STAT     0xAAu
#define CY8_DIFF_COUNT0     0xBAu

#define CY8_CMD_SAVE_CHECK_CRC 0x02u
#define CY8_CMD_SW_RESET       0xFFu
#define CY8_CFG2_GUARD_EN      0x02u
#define CY8_CFG2_SHIELD_EN     0x01u

typedef struct {
    uint16_t buttons;        /* BUTTON_STAT, bit = CSx */
    uint16_t diff[16];       /* DIFFERENCE_COUNT_SENSORx */
} cy8_data_t;

/* Načte konfiguraci čipu, upraví ji pro kolečko N-ROTE a případně uloží (CRC).
 * Vrací false při chybě komunikace nebo uložení. */
bool cy8_configure(void);
bool cy8_read(cy8_data_t *d);
/* Výpočet CRC konfigurace (CRC-16/CCITT, 0xFFFF, bajty 0x00..0x7D) */
uint16_t cy8_config_crc(const uint8_t cfg[128]);
/* Úprava 128B konfigurace (sdílené s testy). */
void cy8_patch_config(uint8_t cfg[128]);

#endif
