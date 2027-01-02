"""Tests of the SDK against the real adapter with the simulated PLC.

    go build -o /tmp/nrote-profinet ./cmd/nrote-profinet
    NROTE_PROFINET=/tmp/nrote-profinet python3 -m unittest discover -s sdk/python
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "examples")]
from demo32 import Demo  # noqa: E402
from nrote_connect import Client, ConnectionLost, NRoteError, SessionChanged  # noqa: E402

BINARY = os.environ.get("NROTE_PROFINET", "nrote-profinet")


class TestSDK(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "s")
        self.log = open(os.path.join(self.dir.name, "log"), "w+")
        self.proc = subprocess.Popen([BINARY, "-sim", "-config", "/nonexistent", "-socket", self.path], stderr=self.log)
        self.wait_for(lambda: os.path.exists(self.path))

    def tearDown(self):
        self.proc.terminate()
        self.proc.wait(10)
        self.log.close()
        self.dir.cleanup()

    def wait_for(self, f, timeout=10):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            r = f()
            if r:
                return r
            time.sleep(0.005)
        self.fail("timeout")

    def test_demo_command(self):
        with Client(self.path) as c:
            d, events = Demo(c), []

            def step():
                e = d.step()
                if e:
                    events.append(e)
                time.sleep(0.005)
                return d.plc

            self.wait_for(lambda: step() and d.plc[7] < 0 and not d.pending)
            self.assertTrue(d.command(1))
            self.assertFalse(d.command(2), "second command while one is pending")
            self.wait_for(lambda: step() and not d.pending)
            self.assertEqual(events[-1], "command 1: done")
            self.assertEqual(d.plc[5], 1)
            self.assertEqual(d.plc[8], bytes(range(12)))

    def test_session_and_errors(self):
        with Client(self.path) as c:
            self.wait_for(lambda: c.read().connected)
            c.session = 999
            with self.assertRaises(SessionChanged):
                c.write({2: bytes(32)})
            c.write({2: bytes(32)})
            for slots, code in (({2: b"x"}, "bad_length"), ({3: bytes(32)}, "bad_slot")):
                with self.assertRaises(NRoteError) as e:
                    c.write(slots)
                self.assertEqual(e.exception.code, code)
            with Client(self.path) as other:
                other.session = c.session
                with self.assertRaises(NRoteError) as e:
                    other.write({2: bytes(32)})
                self.assertEqual(e.exception.code, "slot_in_use")
            self.assertEqual(c.status()["cycle_us"], 8000)

    def test_subscribe_and_lost_adapter(self):
        c = Client(self.path)
        c.subscribe(0.02)
        self.wait_for(lambda: c.wait(1).run)
        self.assertEqual(c.read().slots[3].type, "OUT_32B")
        self.proc.terminate()
        with self.assertRaises(ConnectionLost):
            for _ in range(10000):
                c.wait(1)
        c.close()


if __name__ == "__main__":
    unittest.main()
