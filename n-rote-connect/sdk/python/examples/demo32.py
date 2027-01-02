#!/usr/bin/env python3
"""Exchange of 32 bytes with the PLC block NRC_Demo32 (plc/NRC_Demo32.scl).

Type "1" or "2" and Enter to send a command, "q" to quit.

    python3 demo32.py                     # service installed on the Pi
    python3 demo32.py --socket /tmp/n.sock  # nrote-profinet -sim -socket /tmp/n.sock
"""
import argparse
import os
import select
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from nrote_connect import DEFAULT_SOCKET, Client, ConnectionLost, SessionChanged  # noqa: E402

TO_PLC = struct.Struct(">HHHHHhfi12s")  # version life life_echo cmd_code cmd_seq cmd_arg real dint bytes
TO_PI = struct.Struct(">HHHHhhfi12s")   # version life life_echo ack_seq ack_result state real dint bytes
SLOT_IN, SLOT_OUT = 2, 3
RESULT = {0: "done", -1: "NOT executed (arrived with the connection)", -2: "unknown command"}


class Demo:
    def __init__(self, client):
        self.c = client
        self.life = 0
        self.seq = 0
        self.code = 0
        self.pending = None  # (seq, time) of an unacknowledged command
        self.plc = None

    def command(self, code):
        """One-shot command: refused while there is no valid PLC."""
        if self.plc is None or self.pending:
            return False
        self.code, self.seq = code, self.seq % 65535 + 1
        self.pending = (self.seq, time.monotonic())
        return True

    def step(self):
        """One cycle; returns an event text or None."""
        event = None
        slot = self.c.read().slots[SLOT_OUT]
        self.plc = TO_PI.unpack(slot.data) if slot.valid else None
        if self.plc and self.pending and self.plc[3] == self.pending[0]:
            event = f"command {self.code}: {RESULT.get(self.plc[4], self.plc[4])}"
            self.pending = None
        elif self.pending and time.monotonic() - self.pending[1] > 2:
            event, self.pending = f"command {self.code}: no answer", None
        self.life = (self.life + 1) % 65536
        data = TO_PLC.pack(1, self.life, self.plc[1] if self.plc else 0, self.code if self.pending else 0,
                           self.seq, 0, 21.5, -self.life, bytes(range(12)))
        try:
            self.c.write({SLOT_IN: data})
        except SessionChanged:
            # A command that was on its way is void: the operator presses again.
            event, self.pending = "PLC connection changed, pending commands discarded", None
        return event


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--socket", default=DEFAULT_SOCKET)
    p.add_argument("--period", type=float, default=0.01, help="cycle of the application in s")
    a = p.parse_args()
    try:
        with Client(a.socket) as c:
            d, shown = Demo(c), 0.0
            while True:
                e = d.step()
                if e:
                    print(e)
                if time.monotonic() - shown > 2:
                    shown = time.monotonic()
                    print("PLC:", dict(zip(("version", "life", "life_echo", "ack", "result", "state", "real", "dint"), d.plc))
                          if d.plc else "not connected")
                if select.select([sys.stdin], [], [], a.period)[0]:
                    line = sys.stdin.readline().strip()
                    if line == "q":
                        return 0
                    if line in ("1", "2") and not d.command(int(line)):
                        print("command refused: no PLC, or one is pending")
    except ConnectionLost as e:
        print("adapter:", e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
