#include "nrote_fw_client.h"
#include <string.h>

#define SDO_TIMEOUT_MS 1000u
#define HDR 0xC0u

static uint32_t rd32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint32_t crc32_ieee(const uint8_t *p, size_t len)
{
    uint32_t crc = 0xFFFFFFFFu;
    while (len--) {
        crc ^= *p++;
        for (unsigned i = 0; i < 8; ++i) {
            crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
        }
    }
    return ~crc;
}

bool nrfw_parse(const uint8_t *image, size_t len, nrfw_info_t *info)
{
    if (len < HDR + 32u || (len & 7u) || rd32(image + HDR) != 0x5746524Eu || rd32(image + HDR + 4) != len
        || image[HDR + 16] != 1u || rd32(image + len - 4u) != crc32_ieee(image, len - 4u)) {
        return false;
    }
    if (info) {
        info->size = (uint32_t)len;
        info->version = rd32(image + HDR + 8);
        info->build = rd32(image + HDR + 12);
        info->product = image[HDR + 17];
        info->crc = rd32(image + len - 4u);
    }
    return true;
}

/* Požadavek a odpověď. abort = 0 a návrat false: modul neodpověděl. */
static bool sdo(const nrfw_io_t *io, uint8_t node, const uint8_t req[8], uint8_t resp[8], uint32_t *abort)
{
    uint32_t dummy;
    if (!abort) {
        abort = &dummy;
    }
    *abort = 0;
    if (!io->send(io->ctx, (uint16_t)(0x600u + node), req, 8)
        || !io->recv(io->ctx, (uint16_t)(0x580u + node), resp, SDO_TIMEOUT_MS)) {
        return false;
    }
    if (resp[0] == 0x80u) {
        *abort = rd32(resp + 4);
        return false;
    }
    return true;
}

bool nrfw_sdo_read(const nrfw_io_t *io, uint8_t node, uint16_t index, uint8_t sub, uint32_t *value, uint32_t *abort)
{
    uint8_t req[8] = { 0x40, (uint8_t)index, (uint8_t)(index >> 8), sub, 0, 0, 0, 0 }, r[8];
    if (!sdo(io, node, req, r, abort) || (r[0] & 0xE0u) != 0x40u || r[1] != req[1] || r[2] != req[2] || r[3] != sub) {
        return false;
    }
    unsigned size = 4u - ((r[0] >> 2) & 3u);
    *value = rd32(r + 4) & (0xFFFFFFFFu >> (8u * (4u - size)));
    return true;
}

static bool control(const nrfw_io_t *io, uint8_t node, uint8_t cmd)
{
    uint8_t req[8] = { 0x2F, 0x51, 0x1F, 1, cmd, 0, 0, 0 }, r[8];
    return sdo(io, node, req, r, 0) && r[0] == 0x60u;
}

/* Čeká, až 0x1F51:01 vrátí 0 (zavaděč) nebo 1 (aplikace). */
static bool wait_state(const nrfw_io_t *io, uint8_t node, uint32_t want, unsigned tries)
{
    while (tries--) {
        uint32_t v;
        io->delay_ms(io->ctx, 200);
        if (nrfw_sdo_read(io, node, 0x1F51, 1, &v, 0) && v == want) {
            return true;
        }
    }
    return false;
}

static bool transfer(const nrfw_io_t *io, uint8_t node, const uint8_t *image, uint32_t len)
{
    uint8_t req[8] = { 0x21, 0x50, 0x1F, 1, (uint8_t)len, (uint8_t)(len >> 8), (uint8_t)(len >> 16), 0 }, r[8];
    if (!sdo(io, node, req, r, 0) || r[0] != 0x60u) {
        return false;
    }
    uint8_t toggle = 0;
    for (uint32_t off = 0; off < len;) {
        uint32_t n = len - off < 7u ? len - off : 7u;
        memset(req, 0, sizeof req);
        req[0] = (uint8_t)((toggle << 4) | ((7u - n) << 1) | (off + n == len ? 1u : 0u));
        memcpy(req + 1, image + off, n);
        if (!sdo(io, node, req, r, 0) || r[0] != (uint8_t)(0x20u | (toggle << 4))) {
            return false;
        }
        toggle ^= 1u;
        off += n;
        if (io->progress) {
            io->progress(io->ctx, off, len);
        }
    }
    return true;
}

nrfw_result_t nrfw_update(const nrfw_io_t *io, uint8_t node, const uint8_t *image, size_t len)
{
    nrfw_info_t info;
    uint32_t v = 0, abort = 0;
    if (!nrfw_parse(image, len, &info)) {
        return NRFW_BAD_FILE;
    }
    if (!nrfw_sdo_read(io, node, 0x1018, 2, &v, 0)) {
        return NRFW_NO_MODULE;
    }
    if (v != info.product) {
        return NRFW_WRONG_PRODUCT;
    }
    if (!nrfw_sdo_read(io, node, 0x1F51, 1, &v, &abort)) {
        return abort ? NRFW_NO_BOOTLOADER : NRFW_NO_MODULE;
    }
    if (v == 1u && (!control(io, node, 0) || !wait_state(io, node, 0, 40))) {
        return NRFW_TRANSFER;
    }
    bool ok = false;
    for (unsigned i = 0; i < 3u && !ok; ++i) {
        if (i) {
            io->delay_ms(io->ctx, 300);
        }
        ok = transfer(io, node, image, info.size);
    }
    if (!ok) {
        (void)control(io, node, 1);         /* zpět do původního FW */
        return NRFW_TRANSFER;
    }
    if (!control(io, node, 1) || !wait_state(io, node, 1, 50)) {
        return NRFW_NOT_RUNNING;
    }
    /* nový FW musí běžet i po chvíli (nepadá do watchdogu) */
    io->delay_ms(io->ctx, 2000);
    if (!nrfw_sdo_read(io, node, 0x1F56, 1, &v, 0) || v != info.crc
        || !nrfw_sdo_read(io, node, 0x1F51, 1, &v, 0) || v != 1u) {
        return NRFW_NOT_RUNNING;
    }
    return NRFW_OK;
}
