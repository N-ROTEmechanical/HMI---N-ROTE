#include "nvm.h"
#include <string.h>
#include "flash.h"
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

/* Nejnovější stránka; any = i konfigurace jiné verze FW (platí jen hlavička a adresa). */
static int newest(bool any)
{
    const nr_config_t *a = page_cfg(PAGE_A), *b = page_cfg(PAGE_B);
    bool va = any ? config_raw_valid(a) : config_valid(a);
    bool vb = any ? config_raw_valid(b) : config_valid(b);
    if (va && vb) {
        return (int32_t)(a->sequence - b->sequence) >= 0 ? (int)PAGE_A : (int)PAGE_B;
    }
    return va ? (int)PAGE_A : vb ? (int)PAGE_B : -1;
}

bool nvm_load(nr_config_t *c)
{
    int p = newest(true);
    if (p < 0) {
        return false;
    }
    const nr_config_t *f = page_cfg((unsigned)p);
    /* verze 2 se převede (config_upgrade), jiné neznámé verze ne */
    if (!(f->version == NR_CONFIG_VERSION && f->size == sizeof *c)
        && !(f->version == 2u && f->size < sizeof *c)) {
        return false;
    }
    memset(c, 0, sizeof *c);
    memcpy(c, f, f->size);
    return true;
}

bool nvm_load_address(uint8_t *node_id, uint8_t *bitrate)
{
    int p = newest(true);
    if (p < 0) {
        return false;
    }
    *node_id = page_cfg((unsigned)p)->node_id;
    *bitrate = page_cfg((unsigned)p)->bitrate;
    return true;
}

bool nvm_write_page(unsigned page, const uint64_t *data, uint32_t len)
{
    uint32_t addr = PAGE_ADDR(page);
    return flash_erase_page(addr) && flash_program(addr, data, len);
}

bool nvm_save(nr_config_t *c)
{
    int cur = newest(true);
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
