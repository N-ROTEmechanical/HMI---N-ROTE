#!/usr/bin/env python3
"""Skutečné přeložené obrazy (zavaděč + aplikace) v emulátoru Cortex-M0+ (unicorn).

Emuluje se flash (mazání, zápis jen do smazaného), RCC, FDCAN, IWDG, SysTick a reset.
Proti tomu běží skutečný nástroj tools/nrote_update.py. Napájení jde vypnout při
libovolné operaci s flash. Neověřuje elektriku ani časování.
"""
import math
import os
import random
import struct
import sys
import zlib
from collections import deque
from types import SimpleNamespace

import can
from unicorn import UC_ARCH_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc
from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_MSP, UC_ARM_REG_PC, UC_ARM_REG_PRIMASK, UC_CPU_ARM_CORTEX_M0

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import nrote_update as nu  # noqa: E402
from fw_image import seal  # noqa: E402

FL, APP, STAGE, CFG = 0x08000000, 0x08004000, 0x08011000, 0x0801F000
IRQ_RET = 0x1FFF7F00                    # návratová adresa obsluhy přerušení
SLICE = 3000                            # instrukcí na 1 ms (pro rychlost, ne přesnost)


class Reset(Exception):
    def __init__(self, flags, power=False):
        self.flags, self.power = flags, power


class Board:
    """Jedna deska na sběrnici."""

    def __init__(self, full):
        self.flash = bytearray(full.ljust(0x20000, b"\xff"))
        self.ram = random.randbytes(144 * 1024)
        self.ms = 0
        self.tx = deque()
        self.flash_ops = 0
        self.power_fail_at = None
        self.resets = 0
        self.bus_brp, self.lone = 8, True   # 500 kbit/s, na sběrnici jen master a tento modul
        self.optr = 0xDEFFFEAA          # nBOOT_SEL = 0, RDP úroveň 0
        self.start(0)

    # ---------------------------------------------------------------- start a reset
    def start(self, flags):
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
        uc.mem_map(FL, 0x20000)
        uc.mem_write(FL, bytes(self.flash))
        uc.mem_map(0x20000000, 144 * 1024)
        uc.mem_write(0x20000000, bytes(self.ram))
        uc.mem_map(0x1FFF7000, 0x1000)
        uc.mem_write(0x1FFF7590, b"N-ROTE-emu12")
        self.regs = {}
        self.csr = flags
        self.fifo, self.exc, self.wdg = deque(), None, None
        self.stopped = None
        for base, size in ((0x40000000, 0x30000), (0x50000000, 0x2000), (0xE000E000, 0x1000)):
            uc.mmio_map(base, size, self._rd, base, self._wr, base)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._flash_write, begin=FL, end=FL + 0x1FFFF)
        data, self.wfi = bytes(self.flash), set()
        for off in range(0, len(data), 2):
            if data[off:off + 2] == b"\x30\xbf":
                uc.hook_add(UC_HOOK_CODE, self._wfi, begin=FL + off, end=FL + off)
        uc.hook_add(UC_HOOK_CODE, self._irq_ret, begin=IRQ_RET, end=IRQ_RET)
        sp, pc = struct.unpack_from("<II", self.flash, 0)
        uc.reg_write(UC_ARM_REG_MSP, sp)
        self.pc = pc

    def _stop(self, exc=None):
        self.exc = self.exc or exc
        self.uc.emu_stop()

    def _wfi(self, uc, addr, size, _):
        self.stopped = addr + 2
        uc.emu_stop()

    def _irq_ret(self, uc, addr, size, _):
        self.stopped = "irq"
        uc.emu_stop()

    def power_cycle(self):
        self._reboot(Reset(1 << 27, power=True))

    def _reboot(self, r):
        self.flash[:] = self.uc.mem_read(FL, 0x20000)
        self.ram = random.randbytes(144 * 1024) if r.power else bytes(self.uc.mem_read(0x20000000, 144 * 1024))
        self.resets += 1
        self.start(r.flags)

    # ---------------------------------------------------------------- periferie
    def _rd(self, uc, off, size, base):
        a = base + off
        w = self._reg(a & ~3)
        return (w >> (8 * (a & 3))) & ((1 << (8 * size)) - 1)

    def _reg(self, a):
        v = self.regs.get(a, 0)
        if a == 0x40021000:                                 # RCC_CR
            return (v & ~0x02000400) | ((v & 0x100) << 2) | ((v & 0x01000000) << 1)
        if a == 0x40021008:                                 # RCC_CFGR
            return (v & ~0x38) | ((v & 7) << 3)
        if a == 0x40021060:
            return self.csr
        if a == 0x40022014:
            return self.regs.get(a, 0x80000000)             # FLASH_CR: po resetu zamčeno
        if a == 0x40022020:
            return self.optr
        if a == 0x40006490:                                 # FDCAN RXF0S
            return min(len(self.fifo), 3)
        if a == 0x40020000:                                 # DMA ISR: přenos vždy hned hotový
            return 0x2
        if 0x50000010 <= a < 0x50002000 and a & 0x3FF == 0x10:
            return 0xFFFF                                   # vstupy GPIO v klidu
        return v

    def _wr(self, uc, off, size, val, base):
        a = base + off
        if size != 4:
            s = 8 * (a & 3)
            m = ((1 << (8 * size)) - 1) << s
            a &= ~3
            val = (self.regs.get(a, 0) & ~m) | (val << s & m)
        if a == 0xE000ED0C and val >> 16 == 0x05FA and val & 4:
            self._stop(Reset(1 << 28))                      # softwarový reset
        elif a == 0x40021060:
            if val & (1 << 23):
                self.csr = 0
            return
        elif a == 0x40022010:
            return                                          # FLASH_SR: bez chyb
        elif a == 0x40022014:
            if val & (1 << 16):
                assert val & 2 and not val & (1 << 13), "mazání: čekáno PER, BKER = 0"
                self._op("erase", FL + ((val >> 3) & 0x3FF) * 0x800)
                val &= ~(1 << 16)
        elif a == 0x40003000:                               # IWDG_KR
            if val in (0xCCCC, 0xAAAA) and (val == 0xCCCC or self.wdg is not None):
                self.wdg = self.ms
        elif a == 0x40006494:                               # RXF0A
            if self.fifo:
                self.fifo.popleft()
                self._load_fifo()
        elif a == 0x400064CC:                               # TXBAR
            e = 0x4000B400 + (158 + 18 * (val >> 1)) * 4
            w = [self.regs.get(e + 4 * i, 0) for i in range(4)]
            n = w[1] >> 16 & 15
            self.tx.append((w[0] >> 18 & 0x7FF, struct.pack("<II", w[2], w[3])[:n]))
        if a == 0x40006418 and not val & 1:
            self.regs[0x40006440] = 0                       # start řadiče nuluje čítače chyb
        self.regs[a] = val & 0xFFFFFFFF

    def _op(self, kind, addr):
        """Mazání stránky nebo zápis dvojslova. Tady může vypadnout napájení."""
        assert addr >= APP, f"{kind} v zavaděči 0x{addr:08X}"
        self.flash_ops += 1
        if self.flash_ops == self.power_fail_at:
            self.power_fail_at = None
            if kind == "erase":                             # stránka zůstane napůl smazaná
                self.uc.mem_write(addr, b"\xff" * 0x400 + random.randbytes(0x400))
            self._stop(Reset(1 << 27, power=True))
        elif kind == "erase":
            self.uc.mem_write(addr, b"\xff" * 0x800)

    def _flash_write(self, uc, access, addr, size, val, _):
        assert size == 4 and self.regs.get(0x40022014, 0) & 1, "zápis do flash bez PG"
        assert uc.mem_read(addr, 4) == b"\xff" * 4, f"zápis do nesmazané flash 0x{addr:08X}"
        if addr & 4 == 0:
            self._op("write", addr)

    # ---------------------------------------------------------------- běh
    def _run(self, pc, count):
        self.stopped = None
        self.uc.emu_start(pc | 1, 0, count=count)
        if self.exc:
            raise self.exc
        return self.uc.reg_read(UC_ARM_REG_PC)

    def _irq(self, n):
        ctx = self.uc.context_save()
        vtor = self.regs.get(0xE000ED08, 0) or FL
        self.uc.reg_write(UC_ARM_REG_LR, IRQ_RET | 1)
        self._run(struct.unpack("<I", self.uc.mem_read(vtor + 4 * n, 4))[0], 100000)
        assert self.stopped == "irq", "obsluha přerušení neskončila"
        self.uc.context_restore(ctx)

    def step(self):
        """Jedna milisekunda."""
        self.ms += 1
        try:
            if self.uc.mem_read(self.pc & ~1, 2) != b"\xfe\xe7":      # "b ." jen čeká
                pc = self._run(self.pc, SLICE)
                self.pc = self.stopped if self.stopped else pc
            if self.uc.reg_read(UC_ARM_REG_PRIMASK) == 0:
                if self.fifo and self.regs.get(0xE000E100, 0):
                    self._irq(16 + 21)
                if self.regs.get(0xE000E010, 0) & 2:
                    self._irq(15)
            if self.wdg is not None and self.ms - self.wdg > self.regs.get(0x40003008, 0xFFF):
                raise Reset(1 << 29)
        except Reset as r:
            self._reboot(r)

    def _load_fifo(self):
        if self.fifo:
            cid, d = self.fifo[0]
            e = 0x4000B400 + 44 * 4
            self.regs[e], self.regs[e + 4] = cid << 18, len(d) << 16
            self.regs[e + 8], self.regs[e + 12] = struct.unpack("<II", d.ljust(8, b"\0"))

    def rx(self, cid, d):
        """Vrací True, když modul rámec potvrdil (ACK)."""
        if self.regs.get(0x40006418, 1) & 1:
            return False                                    # řadič stojí (INIT)
        if (self.regs.get(0x4000641C, 0) >> 16 & 0x1FF) + 1 != self.bus_brp:
            self.regs[0x40006440] = 128 << 8                # jiná rychlost: jen chyby příjmu
            return False
        listen = bool(self.regs[0x40006418] & 0x20)
        if self.lone and listen:
            return False                                    # bez ACK master rámec nedokončí
        if self.regs.get(0xE000E100, 0) and len(self.fifo) < 3:
            self.fifo.append((cid, d))
            self._load_fifo()
        return not listen

    def running(self):
        return "app" if self.regs.get(0xE000ED08, 0) == APP else "boot"

    def app_image(self, img):
        return bytes(self.uc.mem_read(APP, len(img))) == img


class Bus:
    """Náhrada can.Bus: čas běží jen emulací."""

    def __init__(self, board, cut=None):
        self.b, self.cut = board, cut
        self.out = deque()                  # vysílací fronta mastera, bez ACK se opakuje
        # jen v nástroji, ne v modulu time celého procesu
        nu.time = SimpleNamespace(monotonic=lambda: board.ms / 1000, sleep=lambda s: self.idle(int(s * 1000)))

    def step(self):
        while self.out and (self.b.rx(*self.out[0]) or not self.b.lone):
            self.out.popleft()
        self.b.step()

    def idle(self, ms):
        for _ in range(ms):
            self.step()

    def send(self, m):
        if self.cut is not None:
            self.cut -= 1
            if self.cut < 0:
                raise nu.UpdateError("kabel odpojen")
        self.out.append((m.arbitration_id, bytes(m.data)))

    def recv(self, timeout=0):
        end = self.b.ms + math.ceil(timeout * 1000)
        while not self.b.tx and self.b.ms < end:
            self.step()
        if not self.b.tx:
            return None
        cid, d = self.b.tx.popleft()
        return can.Message(arbitration_id=cid, data=d, is_extended_id=False)


def config_page(node, version=99, size=40, seq=7, rate=2):
    p = struct.pack("<IHHIBBH", 0x4E52434F, version, size, seq, node, rate, 250).ljust(size - 4, b"\0")
    return p + struct.pack("<I", zlib.crc32(p))


def rebuild(nfw, build, patch=None):
    """Stejný FW s jiným číslem sestavení, případně s úpravou kódu."""
    raw = bytearray(nfw[:-4])
    if patch:
        patch(raw)
    return seal(bytes(raw), raw[0xC0 + 17], build)


def crash(raw):
    pc = struct.unpack_from("<I", raw, 4)[0] & ~1
    raw[pc - APP:pc - APP + 2] = b"\xfe\xe7"               # hned po startu zamrzne


def board(name, node=10, img=None, rate=2):
    full = open(os.path.join(ROOT, "build", f"nrote-{name}.bin"), "rb").read()
    if img:
        full = full[:0x4000] + img
    b = Board(full.ljust(0x1F000, b"\xff") + config_page(node, rate=rate))
    return b, Bus(b)


def nfw(name):
    return open(os.path.join(ROOT, "build", f"nrote-{name}.nfw"), "rb").read()


def fails(fn, text):
    try:
        fn()
    except nu.UpdateError as e:
        assert text in str(e), e
        return
    raise AssertionError(f"čekána chyba: {text}")


def case_update(name):
    old = nfw(name)
    new = rebuild(old, 0x11111111)
    b, bus = board(name)
    bus.idle(900)
    assert b.running() == "app"
    t = b.ms
    assert nu.update(bus, 10, new) == "updated"
    assert b.running() == "app" and b.app_image(new)
    assert nu.Module(bus, 10).info()["build"] == "11111111"
    assert nu.update(bus, 10, new) == "same"
    fails(lambda: nu.update(bus, 10, nfw("button" if name != "button" else "light")), "FW je pro typ")
    return f"{b.ms - t} ms emulovaného času"


def case_power(points):
    """Výpadek napájení při každé z vybraných operací s flash (příjem i kopírování)."""
    old = nfw("light")
    new = rebuild(old, 0x22222222)
    states = {"old": 0, "new": 0}
    for op in points:
        b, bus = board("light")
        bus.idle(400)
        b.flash_ops, b.power_fail_at = 0, op
        try:
            nu.update(bus, 10, new, retries=1)
        except nu.UpdateError:
            pass
        assert b.power_fail_at is None, f"operace {op} nenastala"
        b.power_cycle()
        bus.idle(600)
        assert b.running() == "app", f"po výpadku při operaci {op} modul neběží"
        states["new" if b.app_image(new) else "old"] += 1
        assert b.app_image(new) or b.app_image(old)
        assert nu.update(bus, 10, new) in ("updated", "same")
    return str(states)


def case_cable():
    old, b_new = nfw("light"), None
    b, _ = board("light")
    b_new = rebuild(old, 0x33333333)
    bus = Bus(b, cut=600)
    bus.idle(400)
    fails(lambda: nu.update(bus, 10, b_new, retries=1), "zůstal původní FW")
    assert b.running() == "boot"
    bus.idle(31000)
    assert b.running() == "app" and b.app_image(old)


def case_crash():
    """Nový FW hned po startu zamrzne: watchdog 3x, pak zavaděč čeká a jde nahrát jiný."""
    old = nfw("light")
    b, bus = board("light")
    bus.idle(400)
    fails(lambda: nu.update(bus, 10, rebuild(old, 0x44444444, crash)), "nenaběhl")
    bus.idle(8000)
    m = nu.Module(bus, 10)
    assert m.read(0x1F51, 1) == 0 and m.read(0x2F10, 3) == 2
    assert nu.update(bus, 10, old) == "updated"
    assert b.running() == "app"


def case_empty():
    """Poškozená aplikace bez zálohy: modul je na CANu a čeká na FW."""
    old = nfw("light")
    b, bus = board("light", img=old[:2000])
    bus.idle(600)
    assert b.running() == "boot" and nu.scan(bus) == [10]
    assert nu.update(bus, 10, old) == "updated"


def case_config():
    """Konfigurace uložená jinou verzí FW: adresa zůstane."""
    b, bus = board("button", node=42)
    bus.idle(600)
    assert b.running() == "app" and nu.scan(bus) == [42]
    m = nu.Module(bus, 42)
    m._req(struct.pack("<BHBI", 0x23, 0x1010, 1, 0x65766173))       # uložit
    b.power_cycle()
    bus.idle(600)
    assert nu.scan(bus) == [42]


def wrong_rate(img, lone):
    """V modulu uložen 1 Mbit/s, sběrnice jede 500 kbit/s a master posílá SYNC."""
    b, bus = board("light", img=img, rate=0)
    b.lone = lone
    for _ in range(90):
        bus.out.append((0x080, b""))
        bus.idle(100)
    b.tx.clear()
    return b, bus


def case_rate():
    for lone in (True, False):
        b, bus = wrong_rate(None, lone)
        assert b.running() == "app" and nu.scan(bus) == [10]
        assert nu.update(bus, 10, rebuild(nfw("light"), 0x55555555)) == "updated"
        b.power_cycle()                         # opravená rychlost je uložená, bez hledání
        bus.idle(600)
        assert nu.scan(bus) == [10]
    b, bus = wrong_rate(nfw("light")[:2000], True)          # totéž v samotném zavaděči
    assert b.running() == "boot" and nu.scan(bus) == [10]
    assert nu.update(bus, 10, nfw("light")) == "updated"


CASES = {
    "spatna-rychlost": case_rate,
    "aktualizace-majak": lambda: case_update("light"),
    "aktualizace-tlacitka": lambda: case_update("button"),
    "aktualizace-touch": lambda: case_update("touch"),
    "kabel": case_cable,
    "pad-fw": case_crash,
    "prazdna-aplikace": case_empty,
    "adresa": case_config,
}


def power_points():
    """Kolik operací s flash má celá aktualizace a které z nich zkusit."""
    b, bus = board("light")
    bus.idle(400)
    b.flash_ops = 0
    nu.update(bus, 10, rebuild(nfw("light"), 0x22222222))
    n = b.flash_ops
    half = n // 2
    return sorted({1, 2, 3, half - 1, half, half + 1, half + 2, half + 3, half + 300, half + 900, n - 200, n - 1, n}
                  | {n * k // 12 for k in range(1, 12)})


def run(name):
    import signal
    random.seed(1)
    signal.alarm(40)                    # zaseknutý scénář ukončí proces, ne celou sadu na neurčito
    try:
        r = case_power([int(name[6:])]) if name.startswith("napaj-") else CASES[name]()
        signal.alarm(0)
        return name, None, r
    except Exception as e:  # noqa: BLE001
        import traceback
        return name, traceback.format_exc(), str(e)


def main():
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from multiprocessing import get_context
    names = sys.argv[1:] or [*CASES, *(f"napaj-{p}" for p in power_points())]
    bad = 0
    workers = min(os.cpu_count() or 1, 8)
    with ProcessPoolExecutor(workers, get_context("spawn")) as ex:      # unicorn nesnáší fork
        for fut in as_completed([ex.submit(run, n) for n in names]):
            name, err, r = fut.result()
            print(f"{'CHYBA' if err else 'OK   '} {name}  {r or ''}", flush=True)
            if err:
                bad += 1
                print(err)
    print(f"{len(names)} scénářů, {bad} selhalo")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
