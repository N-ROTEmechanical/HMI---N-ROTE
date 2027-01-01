#include "flash.h"
#include <string.h>
#include "hw.h"
#include "image.h"

#define SR_ERRORS (FLASH_SR_OPERR | FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR \
                 | FLASH_SR_SIZERR | FLASH_SR_PGSERR | FLASH_SR_MISERR | FLASH_SR_FASTERR)

static void flash_wait(void)
{
    while (FLASH->SR & FLASH_SR_BSY1) {
    }
}

static bool writable(uint32_t addr, uint32_t len)
{
    return addr >= IMAGE_APP_ADDR && addr < IMAGE_FLASH_END && len <= IMAGE_FLASH_END - addr;
}

static void unlock(void)
{
    flash_wait();
    if (FLASH->CR & FLASH_CR_LOCK) {
        FLASH->KEYR = 0x45670123u;
        FLASH->KEYR = 0xCDEF89ABu;
    }
    FLASH->SR = SR_ERRORS | FLASH_SR_EOP;
}

bool flash_erase_page(uint32_t addr)
{
    if (!writable(addr, IMAGE_PAGE)) {
        return false;
    }
    addr &= ~(IMAGE_PAGE - 1u);
    __disable_irq();
    hw_watchdog_kick();
    unlock();
    FLASH->CR = FLASH_CR_PER | (((addr - FLASH_BASE) / IMAGE_PAGE) << FLASH_CR_PNB_Pos);
    FLASH->CR |= FLASH_CR_STRT;
    flash_wait();
    bool ok = (FLASH->SR & SR_ERRORS) == 0;
    FLASH->CR = FLASH_CR_LOCK;
    hw_watchdog_kick();
    __enable_irq();
    for (uint32_t i = 0; ok && i < IMAGE_PAGE; i += 4u) {
        ok = *(volatile const uint32_t *)(addr + i) == 0xFFFFFFFFu;
    }
    return ok;
}

bool flash_program(uint32_t addr, const void *data, uint32_t len)
{
    if (!writable(addr, len) || (addr & 7u) || (len & 7u)) {
        return false;
    }
    const uint8_t *src = data;
    bool ok = true;
    __disable_irq();
    unlock();
    FLASH->CR = FLASH_CR_PG;
    for (uint32_t i = 0; ok && i < len; i += 8u) {
        uint32_t w[2];
        memcpy(w, src + i, 8);
        *(volatile uint32_t *)(addr + i) = w[0];
        *(volatile uint32_t *)(addr + i + 4u) = w[1];
        flash_wait();
        ok = (FLASH->SR & SR_ERRORS) == 0;
        hw_watchdog_kick();
    }
    FLASH->CR = FLASH_CR_LOCK;
    __enable_irq();
    return ok;
}
