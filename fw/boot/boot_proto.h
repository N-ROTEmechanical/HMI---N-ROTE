/*
 * Protokol zavaděče po CAN: SDO server s objekty podle CiA 302
 * (0x1F50 program, 0x1F51 řízení, 0x1F56 CRC, 0x1F57 stav).
 * Nezávislý na hardwaru, testuje se na PC.
 */
#ifndef NR_BOOT_PROTO_H
#define NR_BOOT_PROTO_H
#include <stdbool.h>
#include <stdint.h>

#define BOOT_PROTO_VERSION 1u

/* Proč modul zůstal v zavaděči (0x2F10:03). */
enum { BOOT_WHY_REQUEST = 0, BOOT_WHY_NO_APP = 1, BOOT_WHY_CRASH = 2, BOOT_WHY_INSTALL = 3 };
/* Stav posledního nahrávání (0x1F57:01). */
enum { BOOT_ST_IDLE = 0, BOOT_ST_RECEIVING = 1, BOOT_ST_READY = 2, BOOT_ST_BAD_IMAGE = 3, BOOT_ST_FLASH_ERROR = 4 };
/* Co má provést hlavní smyčka. */
typedef enum { BOOT_ACT_NONE, BOOT_ACT_INSTALL, BOOT_ACT_RESET } boot_action_t;

typedef struct {
    uint8_t node_id;
    uint8_t product;
    uint8_t why;
    uint32_t serial;
    const void *app;            /* slot aplikace */
    const void *stage;          /* odkladiště */
} boot_init_t;

void boot_init(const boot_init_t *init, uint32_t now);
void boot_rx(uint16_t id, const uint8_t *d, uint8_t len, uint32_t now);
boot_action_t boot_poll(uint32_t now);

/* dodává platforma; offset je od začátku odkladiště */
bool boot_hw_send(uint16_t id, const uint8_t *d, uint8_t len);
bool boot_hw_stage_erase(uint32_t offset);
bool boot_hw_stage_write(uint32_t offset, const uint8_t d[8]);
#endif
