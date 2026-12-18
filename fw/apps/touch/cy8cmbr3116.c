/*
 * CY8CMBR3116 (CapSense Express) přes I2C, adresa 0x37.
 * Čip v úsporném režimu první transakci NACKne -> opakovat (až 5x).
 * Registry podle Infineon CY8CMBR3xxx Registers TRM a ovladače Zephyr.
 */
#include "cy8cmbr3116.h"
#include <string.h>
#include "hw.h"
#include "i2c.h"

static bool rd(uint8_t reg, uint8_t *d, uint8_t len)
{
    for (unsigned i = 0; i < 5; ++i) {
        if (i2c_read(CY8_ADDR, reg, d, len)) {
            return true;
        }
        hw_delay_ms(1);
    }
    return false;
}

static bool wr(uint8_t reg, const uint8_t *d, uint8_t len)
{
    for (unsigned i = 0; i < 5; ++i) {
        if (i2c_write(CY8_ADDR, reg, d, len)) {
            return true;
        }
        hw_delay_ms(1);
    }
    return false;
}

static bool command(uint8_t cmd, uint32_t timeout_ms)
{
    if (!wr(CY8_CTRL_CMD, &cmd, 1)) {
        return false;
    }
    uint32_t start = hw_now();
    while (hw_now() - start < timeout_ms) {      /* během ukládání čip NACKuje */
        hw_delay_ms(10);
        uint8_t v = 0xFF;
        if (i2c_read(CY8_ADDR, CY8_CTRL_CMD, &v, 1) && v == 0) {
            return true;
        }
    }
    return false;
}

bool cy8_configure(void)
{
    uint8_t cur[128], want[128];
    for (unsigned off = 0; off < 128u; off += 32u) {
        if (!rd((uint8_t)off, &cur[off], 32)) {
            return false;
        }
    }
    memcpy(want, cur, sizeof want);
    cy8_patch_config(want);
    if (memcmp(cur, want, CY8_CONFIG_CRC) == 0) {
        return true;                                /* už nastaveno */
    }
    for (unsigned attempt = 0; attempt < 2u; ++attempt) {
        for (unsigned off = 0; off < 128u; off += 32u) {
            if (!wr((uint8_t)off, &want[off], 32)) {
                return false;
            }
        }
        if (command(CY8_CMD_SAVE_CHECK_CRC, 600)) {
            uint8_t st = 0xFF;
            if (rd(CY8_CTRL_CMD_STATUS, &st, 1) && st == 0) {
                return command(CY8_CMD_SW_RESET, 100);
            }
        }
        /* Nesouhlas CRC: vzít CRC spočtené čipem a zkusit znovu. */
        uint8_t calc[2];
        if (!rd(CY8_CALC_CRC, calc, 2)) {
            return false;
        }
        want[CY8_CONFIG_CRC] = calc[0];
        want[CY8_CONFIG_CRC + 1] = calc[1];
    }
    return false;
}

bool cy8_read(cy8_data_t *d)
{
    uint8_t raw[48];                                /* 0xAA..0xD9 */
    if (!rd(CY8_BUTTON_STAT, raw, sizeof raw)) {
        return false;
    }
    d->buttons = (uint16_t)(raw[0] | (raw[1] << 8));
    for (unsigned i = 0; i < 16u; ++i) {
        unsigned o = (CY8_DIFF_COUNT0 - CY8_BUTTON_STAT) + 2u * i;
        d->diff[i] = (uint16_t)(raw[o] | (raw[o + 1] << 8));
    }
    return true;
}
