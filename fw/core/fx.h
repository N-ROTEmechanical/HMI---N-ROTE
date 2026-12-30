#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
enum { FX_SOLID, FX_BREATHE, FX_BLINK, FX_RUN, FX_BOUNCE, FX_FILL, FX_HALVES, FX_TYPES };
typedef struct {
    uint8_t type, dir, width, smooth, bright, base, colors, reserved;
    uint16_t period, uses;
    uint32_t color[3];
} fx_t;
void fx_render(const fx_t *f, uint32_t t, uint8_t n, uint32_t *out);
#ifdef __cplusplus
}
#endif
