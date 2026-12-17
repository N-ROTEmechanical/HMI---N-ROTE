#ifndef NR_I2C_H
#define NR_I2C_H
#include <stdbool.h>
#include <stdint.h>
void i2c_init(void);
/* Zápis registru + dat / čtení od registru. Blokující s časovým limitem. */
bool i2c_write(uint8_t addr, uint8_t reg, const uint8_t *data, uint8_t len);
bool i2c_read(uint8_t addr, uint8_t reg, uint8_t *data, uint8_t len);
#endif
