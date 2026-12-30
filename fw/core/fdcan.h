#ifndef NR_FDCAN_H
#define NR_FDCAN_H
#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint16_t id;
    uint8_t len;
    uint8_t data[8];
} can_frame_t;

bool fdcan_init(uint8_t bitrate);          /* klasický CAN 2.0A, BITRATE_* */
/* Rychlost, na které přišel první platný rámec, jinak 0xFF. Špatně uloženou
 * rychlost si řadič opraví sám (viz rate_scan.h). */
uint8_t fdcan_found_bitrate(void);
bool fdcan_send(uint16_t id, const uint8_t *data, uint8_t len);
bool fdcan_receive(can_frame_t *f);         /* ze SW fronty plněné v přerušení */
void fdcan_poll(uint32_t now);              /* vysílací fronta, obnova z bus-off */
bool fdcan_bus_off(void);
bool fdcan_error_passive(void);
uint8_t fdcan_tec(void);
uint8_t fdcan_rec(void);
uint32_t fdcan_rx_overruns(void);
uint32_t fdcan_bus_off_count(void);

#endif
