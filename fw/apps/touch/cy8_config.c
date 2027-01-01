#include "cy8cmbr3116.h"
#include "crc.h"
#include "pinout.h"

/* Zapnuté senzory: 8 segmentů, střed, GUARD (CS2). Nepoužité CS5,7,9,11,13 jsou na GND. */
#define SENSOR_MASK ((1u << 0) | (1u << 1) | (1u << 2) | (1u << 3) | (1u << 4) | (1u << 6) \
                     | (1u << 8) | (1u << 10) | (1u << 12) | (1u << 14))

uint16_t cy8_config_crc(const uint8_t cfg[128])
{
    return crc16_ccitt(cfg, 126, 0xFFFFu);
}

void cy8_patch_config(uint8_t cfg[128])
{
    cfg[CY8_SENSOR_EN] = (uint8_t)SENSOR_MASK;
    cfg[CY8_SENSOR_EN + 1] = (uint8_t)(SENSOR_MASK >> 8);
    /* FSS (potlačení sousedů) musí být vypnuté – úhel počítáme ze sousedních segmentů */
    cfg[CY8_FSS_EN] = 0;
    cfg[CY8_FSS_EN + 1] = 0;
    /* GUARD = E10 na CS2. SHIELD (CS15/SH) zatím nezapínáme: kódování SPO_CFG
     * pro SH je potřeba ověřit v EZ-Click na prototypu (viz README). */
    cfg[CY8_DEVICE_CFG2] = (uint8_t)((cfg[CY8_DEVICE_CFG2] | CY8_CFG2_GUARD_EN) & ~CY8_CFG2_SHIELD_EN);
    uint16_t crc = cy8_config_crc(cfg);
    cfg[CY8_CONFIG_CRC] = (uint8_t)crc;
    cfg[CY8_CONFIG_CRC + 1] = (uint8_t)(crc >> 8);
}
