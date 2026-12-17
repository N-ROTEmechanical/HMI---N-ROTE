#!/usr/bin/env python3
# Kopie knihovny z firmware/tools/nrote_panel.py (FW panelu, NRP v1). Při změně protokolu aktualizovat z FW.
"""Knihovna pro reTerminal: binární protokol USB k panelu N-ROTE (Waveshare ESP32-S3), NRP v1.

Rámec: 0x00 | COBS( CBOR [ver, typ, seq, tělo] | CRC-16/CCITT-FALSE big endian ) | 0x00
Popis viz firmware/docs/usb-protocol.md. Závisí jen na pyserial.

Příklad:
    from nrote_panel import Panel
    p = Panel("/dev/ttyACM0")
    print(p.hello())
    p.subscribe(25, on_telem=print, on_di=print, on_hr=print)
    p.write_hr(0, [3])          # kolečko do krokového režimu
    p.command(Panel.CMD_ACK)
"""
import struct
import threading
import time

PROTO_VER = 1
T_HELLO, T_READ_HR, T_WRITE_HR, T_READ_IR, T_SUBSCRIBE, T_COMMAND, T_PING = 1, 2, 3, 4, 5, 6, 7
T_ACK, T_INFO, T_HR, T_IR, T_PONG = 0x80, 0x81, 0x82, 0x84, 0x87
T_TELEM, T_DI_EVENT, T_HR_CHANGED = 0x90, 0x91, 0x92
ERRORS = {0: "OK", 1: "neznámý typ", 2: "chybné argumenty", 3: "mimo rozsah", 4: "jiná verze protokolu"}
TELEM_KEYS = {0: "mode", 1: "mode_actual", 2: "value", 3: "angle", 4: "vel", 5: "torque", 6: "status",
              7: "temp", 8: "faults", 9: "di", 10: "do", 11: "di_count", 12: "vbus", 13: "uptime_ms"}
DI_KEYS = {0: "di", 1: "pressed", 2: "released", 3: "di_count"}
INFO_KEYS = {0: "proto", 1: "fw", 2: "hr_count", 3: "ir_count", 4: "name", 5: "mac"}


# ---------------- CRC, COBS ----------------
def crc16(data: bytes) -> int:
    c = 0xFFFF
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) if c & 0x8000 else c << 1
            c &= 0xFFFF
    return c


def cobs_encode(data: bytes) -> bytes:
    out, block = bytearray(), bytearray()
    for b in data:
        if b == 0:
            out += bytes([len(block) + 1]) + block
            block = bytearray()
        else:
            block.append(b)
            if len(block) == 254:
                out += b"\xff" + block
                block = bytearray()
    out += bytes([len(block) + 1]) + block
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out, i = bytearray(), 0
    while i < len(data):
        code = data[i]
        if code == 0 or i + code > len(data):
            raise ValueError("COBS")
        out += data[i + 1:i + code]
        i += code
        if code < 0xFF and i < len(data):
            out.append(0)
    return bytes(out)


# ---------------- CBOR (podmnožina) ----------------
def _head(major, v):
    m = major << 5
    if v < 24:
        return bytes([m | v])
    if v < 0x100:
        return bytes([m | 24, v])
    if v < 0x10000:
        return bytes([m | 25]) + struct.pack(">H", v)
    return bytes([m | 26]) + struct.pack(">I", v)


def cbor_encode(x) -> bytes:
    if x is None:
        return b"\xf6"
    if isinstance(x, bool):
        return b"\xf5" if x else b"\xf4"
    if isinstance(x, int):
        return _head(0, x) if x >= 0 else _head(1, -1 - x)
    if isinstance(x, float):
        return b"\xfa" + struct.pack(">f", x)
    if isinstance(x, str):
        b = x.encode()
        return _head(3, len(b)) + b
    if isinstance(x, (list, tuple)):
        return _head(4, len(x)) + b"".join(cbor_encode(i) for i in x)
    if isinstance(x, dict):
        return _head(5, len(x)) + b"".join(cbor_encode(k) + cbor_encode(v) for k, v in x.items())
    raise TypeError(type(x))


def cbor_decode(b: bytes, i=0):
    ib = b[i]
    i += 1
    major, ai = ib >> 5, ib & 31
    if major == 7:
        if ai == 26:
            return struct.unpack(">f", b[i:i + 4])[0], i + 4
        if ai == 27:
            return struct.unpack(">d", b[i:i + 8])[0], i + 8
        return {20: False, 21: True, 22: None}.get(ai), i
    if ai < 24:
        v = ai
    elif ai == 24:
        v, i = b[i], i + 1
    elif ai == 25:
        v, i = struct.unpack(">H", b[i:i + 2])[0], i + 2
    elif ai == 26:
        v, i = struct.unpack(">I", b[i:i + 4])[0], i + 4
    else:
        raise ValueError("CBOR")
    if major == 0:
        return v, i
    if major == 1:
        return -1 - v, i
    if major in (2, 3):
        s = b[i:i + v]
        return (s.decode() if major == 3 else bytes(s)), i + v
    if major == 4:
        out = []
        for _ in range(v):
            x, i = cbor_decode(b, i)
            out.append(x)
        return out, i
    if major == 5:
        out = {}
        for _ in range(v):
            k, i = cbor_decode(b, i)
            out[k], i = cbor_decode(b, i)
        return out, i
    raise ValueError("CBOR")


def build_frame(typ, seq, body=None) -> bytes:
    raw = cbor_encode([PROTO_VER, typ, seq & 0xFF, body])
    raw += struct.pack(">H", crc16(raw))
    return b"\x00" + cobs_encode(raw) + b"\x00"


def parse_frame(enc: bytes):
    """Vrátí (typ, seq, tělo) nebo None (poškozený rámec)."""
    try:
        raw = cobs_decode(enc)
        if len(raw) < 3 or crc16(raw[:-2]) != struct.unpack(">H", raw[-2:])[0]:
            return None
        msg, _ = cbor_decode(raw[:-2])
        if not isinstance(msg, list) or len(msg) != 4 or msg[0] != PROTO_VER:
            return None
        return msg[1], msg[2], msg[3]
    except Exception:
        return None


def _named(d, keys):
    return {keys.get(k, k): v for k, v in d.items()} if isinstance(d, dict) else d


class PanelError(Exception):
    pass


class Panel:
    """Spojení s panelem přes USB (sériový port). Čtení běží ve vlastním vlákně."""
    CMD_ACK, CMD_SAVE, CMD_BUZZ, CMD_RECENTER, CMD_REBOOT, CMD_TOTAL_STOP = 1, 2, 3, 4, 5, 6

    def __init__(self, port=None, stream=None, timeout=0.5):
        """port: cesta k zařízení (None = první deska Espressif); stream: vlastní objekt s read/write (testy)."""
        if stream is None:
            import serial
            import serial.tools.list_ports
            if port is None:
                port = next((p.device for p in serial.tools.list_ports.comports() if p.vid == 0x303A), None)
                if not port:
                    raise PanelError("panel nenalezen")
            stream = serial.Serial(port, 115200, timeout=0.05)
        self.io = stream
        self.timeout = timeout
        self.seq = 0
        self.lock = threading.Lock()
        self.pending = {}
        self.on_telem = self.on_di = self.on_hr = None
        self.hr = {}            # zrcadlo holding registrů (plní se z HR_CHANGED)
        self.telem = {}
        self.text_lines = []    # textový výstup konzole (logy), posledních 50
        self._alive = True
        threading.Thread(target=self._reader, daemon=True).start()

    def close(self):
        self._alive = False
        try:
            self.io.close()
        except Exception:
            pass

    # ---- nízká úroveň ----
    def request(self, typ, body=None, expect=None):
        with self.lock:
            self.seq = (self.seq + 1) & 0xFF
            seq = self.seq
            ev = threading.Event()
            self.pending[seq] = [ev, None]
            self.io.write(build_frame(typ, seq, body))
        if not ev.wait(self.timeout):
            self.pending.pop(seq, None)
            raise PanelError(f"panel neodpověděl (typ 0x{typ:02X})")
        rtyp, rbody = self.pending.pop(seq)[1]
        if rtyp == T_ACK and rbody != 0:
            raise PanelError(ERRORS.get(rbody, f"chyba {rbody}"))
        if expect is not None and rtyp != expect:
            raise PanelError(f"nečekaná odpověď 0x{rtyp:02X}")
        return rbody

    def _dispatch(self, typ, seq, body):
        if typ == T_TELEM:
            self.telem = _named(body, TELEM_KEYS)
            if self.on_telem:
                self.on_telem(self.telem)
        elif typ == T_DI_EVENT:
            if self.on_di:
                self.on_di(_named(body, DI_KEYS))
        elif typ == T_HR_CHANGED:
            start, vals = body
            for k, v in enumerate(vals):
                self.hr[start + k] = v
            if self.on_hr:
                self.on_hr(start, vals)
        elif seq in self.pending:
            self.pending[seq][1] = (typ, body)
            self.pending[seq][0].set()

    def _reader(self):
        buf = bytearray()
        while self._alive:
            try:
                data = self.io.read(512)
            except Exception:
                time.sleep(0.2)
                continue
            if not data:
                continue
            buf += data
            while 0 in buf:
                i = buf.index(0)
                chunk, buf = bytes(buf[:i]), buf[i + 1:]
                if not chunk:
                    continue
                f = parse_frame(chunk)
                if f:
                    self._dispatch(*f)
                else:  # textový výpis konzole před rámcem
                    for ln in chunk.decode(errors="replace").splitlines():
                        if ln.strip():
                            self.text_lines = (self.text_lines + [ln])[-50:]

    # ---- API ----
    def hello(self):
        return _named(self.request(T_HELLO, None, T_INFO), INFO_KEYS)

    def ping(self):
        return self.request(T_PING, None, T_PONG)

    def read_hr(self, start, count=1):
        return self.request(T_READ_HR, [start, count], T_HR)[1]

    def read_ir(self, start, count=1):
        return self.request(T_READ_IR, [start, count], T_IR)[1]

    def write_hr(self, start, values):
        self.request(T_WRITE_HR, [start, list(values)], T_ACK)
        for k, v in enumerate(values):
            self.hr[start + k] = v

    def command(self, code):
        self.request(T_COMMAND, code, T_ACK)

    def subscribe(self, period_ms=25, on_telem=None, on_di=None, on_hr=None):
        """Zapne telemetrii. Panel ji vypne sám, když 5 s nepřijde žádný rámec – volejte ping() nebo cokoli jiného."""
        if on_telem:
            self.on_telem = on_telem
        if on_di:
            self.on_di = on_di
        if on_hr:
            self.on_hr = on_hr
        self.request(T_SUBSCRIBE, period_ms, T_ACK)


if __name__ == "__main__":
    import sys
    p = Panel(sys.argv[1] if len(sys.argv) > 1 else None)
    print("panel:", p.hello())
    p.subscribe(200, on_telem=lambda t: print("telemetrie", t), on_di=lambda d: print("tlačítka", d),
                on_hr=lambda s, v: print(f"HR{s}..", v))
    while True:
        time.sleep(2)
        p.ping()
