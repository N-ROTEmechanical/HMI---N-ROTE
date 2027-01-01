#include "image.h"
#include "crc.h"
#include "ecc.h"

bool image_valid(const void *image, uint8_t product)
{
    uint32_t m = ecc_mark();
    const image_header_t *h = image_header(image);
    if (h->magic != IMAGE_MAGIC || h->header_version != IMAGE_HEADER_VERSION || h->product != product
        || h->size < IMAGE_HEADER_OFFSET + sizeof *h + 8u || h->size > IMAGE_SLOT_SIZE || (h->size & 7u)) {
        return false;
    }
    /* zásobník v RAM a start uvnitř slotu aplikace (obraz přeložený pro jinou adresu nepustit) */
    const uint32_t *vec = image;
    if ((vec[0] & 0xFFF00000u) != 0x20000000u
        || vec[1] < IMAGE_APP_ADDR || vec[1] >= IMAGE_APP_ADDR + h->size) {
        return false;
    }
    bool ok = image_crc(h) == crc32(image, h->size - 4u);
    return ok && ecc_clean_since(m);     /* chyba ECC kdekoli v obrazu = neplatný */
}
