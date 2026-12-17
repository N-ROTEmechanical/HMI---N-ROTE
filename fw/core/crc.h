#ifndef NR_CRC_H
#define NR_CRC_H
#include <stddef.h>
#include <stdint.h>
uint32_t crc32(const void *data, size_t len);
uint16_t crc16_ccitt(const void *data, size_t len, uint16_t seed);
#endif
