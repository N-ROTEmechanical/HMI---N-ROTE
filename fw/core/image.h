/*
 * Obraz aplikace a rozdělení flash. Smlouva mezi zavaděčem, aplikací
 * a tools/fw_image.py. Zavaděč se přes CAN nemění, proto se nesmí měnit ani toto.
 *
 * Obraz: tabulka vektorů (0xC0 B), hlavička, kód, poslední 4 B = CRC32 všeho před nimi.
 * Velikost je násobek 8 (zápis flash po 64 bitech).
 */
#ifndef NR_IMAGE_H
#define NR_IMAGE_H
#include <stdbool.h>
#include <stdint.h>

#define IMAGE_PAGE          0x800u
#define IMAGE_APP_ADDR      0x08004000u
#define IMAGE_STAGE_ADDR    0x08011000u
#define IMAGE_SLOT_SIZE     0xD000u        /* 52 kB */
#define IMAGE_FLASH_END     0x08020000u

#define IMAGE_HEADER_OFFSET 0xC0u
#define IMAGE_MAGIC         0x5746524Eu    /* "NRFW" */
#define IMAGE_HEADER_VERSION 1u

typedef struct {
    uint32_t magic;
    uint32_t size;              /* celý obraz včetně CRC */
    uint32_t version;           /* (major << 16) | minor */
    uint32_t build;             /* prvních 8 číslic git commitu */
    uint8_t header_version;
    uint8_t product;            /* PRODUCT_*, doplní fw_image.py */
    uint8_t reserved[6];
} image_header_t;

static inline const image_header_t *image_header(const void *image)
{
    return (const image_header_t *)((const uint8_t *)image + IMAGE_HEADER_OFFSET);
}

/* CRC zapsané na konci obrazu, ke kterému patří hlavička. */
static inline uint32_t image_crc(const image_header_t *h)
{
    const uint8_t *image = (const uint8_t *)h - IMAGE_HEADER_OFFSET;
    return *(const uint32_t *)(const void *)(image + h->size - 4u);
}

/* Platný obraz pro danou desku (vektory, hlavička, typ desky, CRC). */
bool image_valid(const void *image, uint8_t product);

/* --- schránka v posledních 32 B RAM, přežije reset (ne vypnutí) --- */
#define MAILBOX_MAGIC       0x4E524D42u
#define MAILBOX_CMD_NONE    0u
#define MAILBOX_CMD_UPDATE  1u             /* aplikace žádá o nahrání nového FW */
#define IMAGE_MAX_FAILS     3u             /* tolik restartů watchdogem po sobě = vadný FW */
#define IMAGE_HEALTHY_MS    10000u         /* po této době běhu se počítadlo nuluje */

typedef struct {
    uint32_t magic;
    uint32_t cmd;
    uint32_t fails;
    uint32_t check;             /* ~(cmd ^ fails) */
    uint32_t reset_flags;       /* RCC->CSR při startu */
} mailbox_t;

#ifndef HOST_TEST
#define MAILBOX ((volatile mailbox_t *)0x20023FE0u)

static inline void mailbox_set(uint32_t cmd, uint32_t fails)
{
    MAILBOX->magic = MAILBOX_MAGIC;
    MAILBOX->cmd = cmd;
    MAILBOX->fails = fails;
    MAILBOX->check = ~(cmd ^ fails);
}

static inline bool mailbox_ok(void)
{
    return MAILBOX->magic == MAILBOX_MAGIC && MAILBOX->check == ~(MAILBOX->cmd ^ MAILBOX->fails);
}
#endif
#endif
