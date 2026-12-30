#!/usr/bin/env python3
"""Dekóduje diagnostický záznam z nrote-light-diag.bin.
Čtení:  dfu-util -a 0 -s 0x0801E800:64 -U diag.bin   (deska v režimu BOOT+RESET)
"""
import struct, sys

F = ("magic boot_count reset_flags optr rcc_cfgr uptime_ms frames_started frames_done "
     "dma_errors dma_timeouts last_slots pa0_samples pa0_high gpioa_moder_afrl state cfg").split()

def main(path):
    raw = open(path, "rb").read()[:64]
    d = dict(zip(F, struct.unpack("<16I", raw)))
    if d["magic"] != 0x47414944:
        print("Záznam chybí (FW nedoběhl do 3 s po startu, nebo není DIAG verze).")
        return 1
    rf = d["reset_flags"]
    flags = [n for b, n in ((25, "OBL"), (26, "PIN"), (27, "POWER"), (28, "SW"), (29, "IWDG"), (30, "WWDG"), (31, "LPWR")) if rf >> b & 1]
    sws = (d["rcc_cfgr"] >> 3) & 7
    print(f"starty: {d['boot_count']}, reset: {', '.join(flags) or '-'}")
    print(f"nBOOT_SEL={d['optr'] >> 24 & 1}  hodiny={'PLL 64 MHz' if sws == 2 else 'HSI' if sws == 0 else sws}")
    print(f"běh {d['uptime_ms']} ms, snímky LED: spuštěno {d['frames_started']}, dokončeno {d['frames_done']}, "
          f"chyby DMA {d['dma_errors']}, timeouty {d['dma_timeouts']}, slotů {d['last_slots']}")
    hi = d["pa0_high"] / max(d["pa0_samples"], 1)
    mode, af = d["gpioa_moder_afrl"] >> 16, d["gpioa_moder_afrl"] & 15
    print(f"PA0: režim {mode} (2=AF), AF{af} (má být AF2), v 1 {hi*100:.1f} % času ({d['pa0_samples']} vzorků)")
    s, c = d["state"], d["cfg"]
    print(f"komunikace={s & 1} NMT={s >> 8 & 255:#x} uzel={s >> 16 & 255} scéna={s >> 24}")
    print(f"pixelů={c & 0xFFFF} typ={'RGBW' if (c >> 16 & 255) else 'RGB'} max jas={c >> 24}")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "diag.bin"))
