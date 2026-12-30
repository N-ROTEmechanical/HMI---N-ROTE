#include "nvm.h"
#include <string.h>
#include "hw.h"

#define PAGE_SIZE   2048u
#define PAGE_A      62u
#define PAGE_B      63u
#define PAGE_ADDR(p) (FLASH_BASE + (p) * PAGE_SIZE)

_Static_assert(sizeof(nr_config_t) <= PAGE_SIZE, "config too large");

static const nr_config_t *page_cfg(unsigned page)
{
    return (const nr_config_t *)PAGE_ADDR(page);
}

static int newest(void)
{
    const nr_config_t *a = page_cfg(PAGE_A), *b = page_cfg(PAGE_B);
    bool va = config_valid(a), vb = config_valid(b);
    if (va && vb) {
        return (int32_t)(a->sequence - b->sequence) >= 0 ? (int)PAGE_A : (int)PAGE_B;
    }
    return va ? (int)PAGE_A : vb ? (int)PAGE_B : -1;
}

bool nvm_load(nr_config_t *c)
{
    int p = newest();
    if (p < 0) {
        return false;
    }
    memcpy(c, page_cfg((unsigned)p), sizeof *c);
    return true;
}

static void flash_wait(void)
{
    while (FLASH->SR & FLASH_SR_BSY1) {
    }
}

bool nvm_write_page(unsigned page, const uint64_t *data, uint32_t len)
{

    __disable_irq();
    hw_watchdog_kick();
    flash_wait();
    if (FLASH->CR & FLASH_CR_LOCK) {
        FLASH->KEYR = 0x45670123u;
        FLASH->KEYR = 0xCDEF89ABu;
    }
    FLASH->SR = FLASH_SR_OPERR | FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR
              | FLASH_SR_SIZERR | FLASH_SR_PGSERR | FLASH_SR_MISERR | FLASH_SR_FASTERR | FLASH_SR_EOP;
    FLASH->CR = FLASH_CR_PER | (page << FLASH_CR_PNB_Pos);
    FLASH->CR |= FLASH_CR_STRT;
    flash_wait();
    FLASH->CR = 0;
    bool ok = (FLASH->SR & (FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR | FLASH_SR_PGSERR)) == 0;

    volatile uint32_t *dst = (volatile uint32_t *)PAGE_ADDR(page);
    const uint32_t *src = (const uint32_t *)data;
    FLASH->CR = FLASH_CR_PG;
    for (unsigned i = 0; ok && i < len / 4u; i += 2u) {
        dst[i] = src[i];
        dst[i + 1u] = src[i + 1u];
        flash_wait();
        if (FLASH->SR & (FLASH_SR_PROGERR | FLASH_SR_WRPERR | FLASH_SR_PGAERR | FLASH_SR_SIZERR | FLASH_SR_PGSERR)) {
            ok = false;
        }
        hw_watchdog_kick();
    }
    FLASH->CR = FLASH_CR_LOCK;
    __enable_irq();
    return ok;
}

bool nvm_save(nr_config_t *c)
{
    int cur = newest();
    unsigned page = cur == (int)PAGE_A ? PAGE_B : PAGE_A;
    c->sequence = cur >= 0 ? page_cfg((unsigned)cur)->sequence + 1u : 1u;
    c->magic = NR_CONFIG_MAGIC;
    c->version = NR_CONFIG_VERSION;
    c->size = (uint16_t)sizeof *c;
    c->crc = config_crc(c);

    uint64_t buf[(sizeof(nr_config_t) + 7u) / 8u];
    memset(buf, 0xFF, sizeof buf);
    memcpy(buf, c, sizeof *c);
    bool ok = nvm_write_page(page, buf, sizeof buf);
    return ok && config_valid(page_cfg(page));
}
