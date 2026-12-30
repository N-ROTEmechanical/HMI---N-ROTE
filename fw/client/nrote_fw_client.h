/*
 * Nahrání FW do CAN modulu N-ROTE – klient pro libovolný master (ESP32, Linux, ...).
 * Čisté C99 bez závislostí. Platforma dodá tři funkce. Volání blokuje asi 3-10 s,
 * na ESP32 ho tedy pouštět ve vlastní úloze.
 * Protokol: docs/can-update.md
 */
#ifndef NROTE_FW_CLIENT_H
#define NROTE_FW_CLIENT_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    void *ctx;
    /* pošle standardní datový rámec; počká, když je vysílací fronta plná */
    bool (*send)(void *ctx, uint16_t id, const uint8_t *data, uint8_t len);
    /* vrátí další rámec s ID "id" (délka 8) do timeout_ms, ostatní rámce přeskočí nebo předá jinam */
    bool (*recv)(void *ctx, uint16_t id, uint8_t data[8], uint32_t timeout_ms);
    void (*delay_ms)(void *ctx, uint32_t ms);
    void (*progress)(void *ctx, uint32_t done, uint32_t total);   /* může být NULL */
} nrfw_io_t;

typedef enum {
    NRFW_OK = 0,
    NRFW_BAD_FILE,          /* soubor není platný .nfw */
    NRFW_NO_MODULE,         /* modul neodpovídá */
    NRFW_NO_BOOTLOADER,     /* starý FW bez zavaděče: jednou nahrát přes USB */
    NRFW_WRONG_PRODUCT,     /* FW je pro jiný typ desky, nic se nezměnilo */
    NRFW_TRANSFER,          /* přenos se nepovedl; původní FW v modulu zůstal */
    NRFW_NOT_RUNNING        /* nahráno, ale nový FW nenaběhl */
} nrfw_result_t;

typedef struct {
    uint32_t product, version, build, size, crc;
} nrfw_info_t;

/* Ověří soubor .nfw včetně CRC. info může být NULL. */
bool nrfw_parse(const uint8_t *image, size_t len, nrfw_info_t *info);
/* Celá aktualizace jednoho modulu. Přerušenou lze kdykoli spustit znovu. */
nrfw_result_t nrfw_update(const nrfw_io_t *io, uint8_t node, const uint8_t *image, size_t len);
/* Čtení čísla z objektového slovníku. abort (může být NULL) = SDO abort kód, 0 = bez odpovědi. */
bool nrfw_sdo_read(const nrfw_io_t *io, uint8_t node, uint16_t index, uint8_t sub, uint32_t *value, uint32_t *abort);

#ifdef __cplusplus
}
#endif
#endif
