#include "ws2812.h"

uint32_t ws_encode(uint8_t *slots, const px_t *px, uint16_t n, uint8_t pixel_type, uint16_t order)
{
    unsigned channels = pixel_type ? 4u : 3u;
    uint32_t s = 0;
    for (uint16_t i = 0; i < n; ++i) {
        const uint8_t v[4] = { px[i].r, px[i].g, px[i].b, px[i].w };
        for (unsigned ch = 0; ch < channels; ++ch) {
            uint8_t byte = v[(order >> (12u - 4u * ch)) & 3u];
            for (uint8_t bit = 0x80u; bit; bit >>= 1) {
                slots[s++] = (byte & bit) ? WS_ONE_TICKS : WS_ZERO_TICKS;
            }
        }
    }
    for (unsigned i = 0; i <= WS_RESET_SLOTS; ++i) {
        slots[s++] = 0;
    }
    return s;
}
