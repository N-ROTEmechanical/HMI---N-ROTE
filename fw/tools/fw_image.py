#!/usr/bin/env python3
"""Doplní hlavičku a CRC obrazu aplikace (core/image.h) a složí soubory k nahrání.

  fw_image.py seal app.bin --product 1 --build 0015c78a --boot boot.bin --nfw x.nfw --full x.bin
  fw_image.py info x.nfw
"""
import argparse
import struct
import sys
import zlib

HDR, MAGIC, SLOT, APP_OFFSET, APP = 0xC0, 0x5746524E, 0xD000, 0x4000, 0x08004000
PRODUCTS = {1: "light", 2: "button", 3: "touch"}


def parse(img):
    """Vrátí údaje z hlavičky, nebo vyhodí ValueError."""
    if len(img) < HDR + 32 or len(img) % 8 or len(img) > SLOT:
        raise ValueError("špatná velikost souboru")
    magic, size, version, build, hv, product = struct.unpack_from("<IIIIBB", img, HDR)
    if magic != MAGIC or hv != 1:
        raise ValueError("není to FW modulu N-ROTE (.nfw)")
    crc = struct.unpack_from("<I", img, len(img) - 4)[0]
    if size != len(img) or crc != zlib.crc32(img[:-4]):
        raise ValueError("soubor je poškozený (nesouhlasí velikost nebo CRC)")
    return {"size": size, "version": f"{version >> 16}.{version & 0xFFFF}", "build": f"{build:08x}",
            "product": product, "type": PRODUCTS.get(product, "?"), "crc": crc}


def seal(raw, product, build):
    img = bytearray(raw)
    if struct.unpack_from("<I", img, HDR)[0] != MAGIC:
        raise ValueError("v obrazu chybí hlavička")
    img += b"\xff" * (-(len(img) + 4) % 8)
    struct.pack_into("<I", img, HDR + 4, len(img) + 4)
    struct.pack_into("<I", img, HDR + 12, build)
    img[HDR + 17] = product
    img += struct.pack("<I", zlib.crc32(img))
    parse(bytes(img))
    return bytes(img)


def main():
    p = argparse.ArgumentParser()
    s = p.add_subparsers(dest="cmd", required=True)
    a = s.add_parser("seal")
    a.add_argument("app")
    a.add_argument("--product", type=int, required=True)
    a.add_argument("--build", type=lambda x: int(x, 16), required=True)
    a.add_argument("--boot", required=True)
    a.add_argument("--nfw", required=True)
    a.add_argument("--full", required=True)
    i = s.add_parser("info")
    i.add_argument("file")
    args = p.parse_args()
    try:
        if args.cmd == "info":
            print(parse(open(args.file, "rb").read()))
            return
        img = seal(open(args.app, "rb").read(), args.product, args.build)
        boot = open(args.boot, "rb").read()
        if len(boot) > APP_OFFSET:
            raise ValueError("zavaděč je větší než 16 kB")
    except ValueError as e:
        sys.exit(f"{e}")
    open(args.nfw, "wb").write(img)
    open(args.full, "wb").write(boot.ljust(APP_OFFSET, b"\xff") + img)


if __name__ == "__main__":
    main()
