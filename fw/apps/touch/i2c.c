/* I2C1 na PB6/PB7, 100 kHz, polling. */
#include "i2c.h"
#include "hw.h"
#include "pinout.h"

#define TIMEOUT_MS 5u

void i2c_init(void)
{
    RCC->APBENR1 |= RCC_APBENR1_I2C1EN;
    (void)RCC->APBENR1;
    RCC->APBRSTR1 |= RCC_APBRSTR1_I2C1RST;
    RCC->APBRSTR1 &= ~RCC_APBRSTR1_I2C1RST;
    gpio_alt(PIN_I2C_SCL_PORT, PIN_I2C_SCL, AF_I2C1, true);
    gpio_alt(PIN_I2C_SDA_PORT, PIN_I2C_SDA, AF_I2C1, true);
    I2C1->CR1 = 0;
    /* 64 MHz: PRESC=15 (250 ns), SCLL=19 (5 us), SCLH=15 (4 us), SDADEL=2, SCLDEL=4 -> ~100 kHz */
    I2C1->TIMINGR = (15u << 28) | (4u << 20) | (2u << 16) | (15u << 8) | 19u;
    I2C1->CR1 = I2C_CR1_PE;
}

static bool wait_flag(uint32_t flag, uint32_t start)
{
    while (!(I2C1->ISR & flag)) {
        if (I2C1->ISR & (I2C_ISR_NACKF | I2C_ISR_BERR | I2C_ISR_ARLO)) {
            return false;
        }
        if (hw_now() - start > TIMEOUT_MS) {
            return false;
        }
    }
    return true;
}

static void recover(void)
{
    if (I2C1->ISR & I2C_ISR_BUSY) {
        I2C1->CR2 |= I2C_CR2_STOP;
    }
    I2C1->ICR = I2C_ICR_NACKCF | I2C_ICR_STOPCF | I2C_ICR_BERRCF | I2C_ICR_ARLOCF;
    I2C1->CR1 &= ~I2C_CR1_PE;
    (void)I2C1->CR1;
    I2C1->CR1 |= I2C_CR1_PE;
}

bool i2c_write(uint8_t addr, uint8_t reg, const uint8_t *data, uint8_t len)
{
    uint32_t start = hw_now();
    I2C1->ICR = I2C_ICR_NACKCF | I2C_ICR_STOPCF;
    I2C1->CR2 = ((uint32_t)addr << 1) | ((uint32_t)(len + 1u) << I2C_CR2_NBYTES_Pos)
              | I2C_CR2_AUTOEND | I2C_CR2_START;
    if (!wait_flag(I2C_ISR_TXIS, start)) {
        recover();
        return false;
    }
    I2C1->TXDR = reg;
    for (uint8_t i = 0; i < len; ++i) {
        if (!wait_flag(I2C_ISR_TXIS, start)) {
            recover();
            return false;
        }
        I2C1->TXDR = data[i];
    }
    if (!wait_flag(I2C_ISR_STOPF, start)) {
        recover();
        return false;
    }
    I2C1->ICR = I2C_ICR_STOPCF;
    return true;
}

bool i2c_read(uint8_t addr, uint8_t reg, uint8_t *data, uint8_t len)
{
    uint32_t start = hw_now();
    I2C1->ICR = I2C_ICR_NACKCF | I2C_ICR_STOPCF;
    I2C1->CR2 = ((uint32_t)addr << 1) | (1u << I2C_CR2_NBYTES_Pos) | I2C_CR2_START;
    if (!wait_flag(I2C_ISR_TXIS, start)) {
        recover();
        return false;
    }
    I2C1->TXDR = reg;
    if (!wait_flag(I2C_ISR_TC, start)) {
        recover();
        return false;
    }
    I2C1->CR2 = ((uint32_t)addr << 1) | I2C_CR2_RD_WRN | ((uint32_t)len << I2C_CR2_NBYTES_Pos)
              | I2C_CR2_AUTOEND | I2C_CR2_START;
    for (uint8_t i = 0; i < len; ++i) {
        if (!wait_flag(I2C_ISR_RXNE, start)) {
            recover();
            return false;
        }
        data[i] = (uint8_t)I2C1->RXDR;
    }
    if (!wait_flag(I2C_ISR_STOPF, start)) {
        recover();
        return false;
    }
    I2C1->ICR = I2C_ICR_STOPCF;
    return true;
}
