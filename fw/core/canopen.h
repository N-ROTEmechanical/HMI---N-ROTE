/*
 * Minimální CANopen slave (CiA 301 + LSS CiA 305) pro moduly N-ROTE.
 *
 * Kompatibilní na drátě s CANopenNode / python-canopen. Vlastní implementace
 * místo CANopenNode, protože desky běží bez HAL a potřebujeme jen:
 * NMT slave, heartbeat producent + konzument (reTerminal), SYNC, EMCY,
 * SDO server (expedited), 2 RPDO + 1 TPDO s pevným mapováním a LSS slave
 * (switch global/selective, configure node-ID/bit timing, store, inquire, fastscan).
 *
 * Modul je hardwarově nezávislý (testuje se na PC v tests/). Platforma dodává
 * funkce co_hw_* a co_hook_* níže.
 */
#ifndef NR_CANOPEN_H
#define NR_CANOPEN_H
#include <stdbool.h>
#include <stdint.h>
#include "config.h"

enum { NMT_INIT = 0x00, NMT_STOPPED = 0x04, NMT_OPERATIONAL = 0x05, NMT_PREOP = 0x7F };
enum { LSS_WAITING = 0, LSS_CONFIGURATION = 1 };

#define COB_NMT     0x000u
#define COB_SYNC    0x080u
#define COB_EMCY    0x080u
#define COB_TPDO1   0x180u
#define COB_RPDO1   0x200u
#define COB_RPDO2   0x300u
#define COB_SDO_TX  0x580u
#define COB_SDO_RX  0x600u
#define COB_HB      0x700u
#define COB_LSS_TX  0x7E4u   /* slave -> master */
#define COB_LSS_RX  0x7E5u   /* master -> slave */

/* EMCY kódy používané moduly */
#define EMCY_RESET          0x0000u
#define EMCY_GENERIC        0x1000u
#define EMCY_VOLTAGE        0x3100u
#define EMCY_DEVICE_HW      0x5000u   /* např. chyba dotykového čipu */
#define EMCY_CONFIG         0x6100u
#define EMCY_CAN_PASSIVE    0x8120u
#define EMCY_HB_LOST        0x8130u
#define EMCY_BUS_OFF_RECOV  0x8140u

/* SDO abort kódy */
#define SDO_ABORT_CMD        0x05040001u
#define SDO_ABORT_UNSUPP     0x06010000u
#define SDO_ABORT_WRITEONLY  0x06010001u
#define SDO_ABORT_READONLY   0x06010002u
#define SDO_ABORT_NO_OBJECT  0x06020000u
#define SDO_ABORT_LENGTH     0x06070010u
#define SDO_ABORT_NO_SUB     0x06090011u
#define SDO_ABORT_RANGE      0x06090030u
#define SDO_ABORT_GENERAL    0x08000000u
#define SDO_ABORT_STORE      0x08000020u

typedef struct {
    uint8_t product;
    uint32_t serial;
    nr_config_t *cfg;
} co_init_t;

void co_init(const co_init_t *init, uint32_t now);
void co_rx(uint16_t id, const uint8_t *data, uint8_t len, uint32_t now);
void co_poll(uint32_t now);
void co_set_bus_state(bool bus_off, bool error_passive, uint32_t now);

bool co_tpdo(uint8_t n, const uint8_t *data, uint8_t len);
void co_emcy(uint16_t code, const uint8_t mfr[5]);

uint8_t co_node_id(void);
uint8_t co_nmt_state(void);
uint8_t co_lss_state(void);
bool co_master_alive(void);
bool co_config_dirty(void);           /* 2400:04 */
bool co_comm_ok(void);            /* operational + heartbeat reTerminalu + sběrnice OK */
uint32_t co_sync_count(void);
uint8_t co_error_register(void);

/* OD (od.c) */
uint32_t od_read(uint16_t index, uint8_t sub, uint32_t *value, uint8_t *size);
uint32_t od_write(uint16_t index, uint8_t sub, uint32_t value, uint8_t size);

/* --- dodává platforma --- */
bool co_hw_send(uint16_t id, const uint8_t *data, uint8_t len);
void co_hw_set_bitrate(uint8_t bitrate);
void co_hook_reset_node(void);
bool co_hook_store(void);               /* uloží cfg do flash */
void co_hook_restore_defaults(void);    /* cfg = výchozí (bez uložení) */
void co_hook_rpdo(uint8_t n, const uint8_t *data, uint8_t len, uint32_t now);
void co_hook_sync(uint32_t now);
void co_hook_comm(bool ok, uint32_t now);
/* aplikační objekty 0x2002 (stav) a 0x2F00 (identifikace) */
uint32_t co_hook_od_read(uint16_t index, uint8_t sub, uint32_t *value, uint8_t *size);
uint32_t co_hook_od_write(uint16_t index, uint8_t sub, uint32_t value, uint8_t size);

#endif
