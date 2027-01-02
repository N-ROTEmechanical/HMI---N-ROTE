"""Python SDK of N-ROTE Connect: access to the PROFINET process image.

No dependencies beyond the standard library (Python 3.9+). See docs/api.md.

    from nrote_connect import Client, SessionChanged

    with Client() as c:
        while True:
            snap = c.read()                 # consistent copy of all slots
            try:
                c.write({2: payload})       # all slots or none
            except SessionChanged:
                forget_pending_commands()   # never repeat a Start
            time.sleep(0.02)

Writing is also the sign of life of the application: when it stops for longer
than app_timeout_ms, the PLC sees the slot as invalid. The SDK therefore never
repeats data on its own.
"""
from __future__ import annotations

import json
import socket
import time
from dataclasses import dataclass
from typing import Dict, Iterator, Optional

__all__ = ["Client", "Snapshot", "Slot", "NRoteError", "SessionChanged", "ConnectionLost"]

DEFAULT_SOCKET = "/run/nrote-connect/profinet.sock"
PROTOCOL_VERSION = 1


class NRoteError(Exception):
    """The adapter refused a request; code is the machine readable reason."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


class SessionChanged(NRoteError):
    """The PLC connection was lost or established since the last read.

    Nothing was written. Discard pending one-shot commands, then write again.
    """


class ConnectionLost(NRoteError):
    """The adapter does not answer; create a new Client."""


@dataclass(frozen=True)
class Slot:
    type: str
    direction: str  # "in": to the PLC, "out": from the PLC
    valid: bool
    data: bytes


@dataclass(frozen=True)
class Snapshot:
    session: int
    connected: bool
    run: bool
    slots: Dict[int, Slot]
    received: float  # time.monotonic()


class Client:
    """A connection to the adapter. Use one Client per thread."""

    def __init__(self, path: str = DEFAULT_SOCKET, timeout: float = 2.0):
        self._timeout = timeout
        self._buf = b""
        self._id = 0
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(timeout)
        try:
            self._sock.connect(path)
        except OSError as e:
            self._sock.close()
            raise ConnectionLost("connection_lost", f"{path}: {e}") from e
        hello = self._recv(timeout)
        if hello.get("ev") != "hello" or hello.get("version") != PROTOCOL_VERSION:
            self.close()
            raise NRoteError("protocol_version", f"adapter speaks version {hello.get('version')}")
        self.latest = self._snapshot(hello)
        self.session = self.latest.session

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def close(self) -> None:
        self._sock.close()

    # ---- requests

    def read(self) -> Snapshot:
        """Return the current process image.

        A new session seen here is not adopted for writing: the next write
        still raises SessionChanged, so that it cannot be overlooked.
        """
        return self._snapshot(self._request({"op": "read"}))

    def write(self, slots: Dict[int, bytes]) -> None:
        """Write input slots atomically.

        Raises SessionChanged once per change of the PLC connection
        or between RUN and STOP.
        """
        self._request({"op": "write", "session": self.session,
                       "data": {str(n): bytes(d).hex() for n, d in slots.items()}})

    def status(self) -> dict:
        """Return diagnostics: connection, cycle, intervals, counters."""
        return self._request({"op": "status"})["status"]

    def subscribe(self, interval: float = 0.0) -> None:
        """Receive a snapshot on every change and at least every interval s."""
        self._request({"op": "subscribe", "interval_ms": int(interval * 1000)})

    def wait(self, timeout: Optional[float] = None) -> Optional[Snapshot]:
        """Return the next subscribed snapshot, or None after the timeout."""
        try:
            return self._snapshot(self._recv(timeout))
        except socket.timeout:
            return None

    def snapshots(self) -> Iterator[Snapshot]:
        """Iterate over subscribed snapshots."""
        while True:
            s = self.wait()
            if s is not None:
                yield s

    # ---- protocol

    def _request(self, msg: dict) -> dict:
        self._id += 1
        msg["id"] = self._id
        try:
            self._sock.settimeout(self._timeout)
            self._sock.sendall(json.dumps(msg).encode() + b"\n")
            end = time.monotonic() + self._timeout
            while True:
                r = self._recv(max(0.001, end - time.monotonic()))
                if r.get("id") == self._id:
                    break
                if r.get("ev") == "snapshot":
                    self.latest = self._snapshot(r)
        except socket.timeout as e:
            # The answer may still come; the stream is no longer in step.
            self.close()
            raise ConnectionLost("timeout", "no answer from the adapter") from e
        except OSError as e:
            raise ConnectionLost("connection_lost", str(e)) from e
        if r["ev"] == "error":
            if r["code"] == "stale_session":
                self.session = r["session"]
                raise SessionChanged(r["code"], r.get("message", ""))
            raise NRoteError(r["code"], r.get("message", ""))
        return r

    def _recv(self, timeout: Optional[float]) -> dict:
        end = None if timeout is None else time.monotonic() + timeout
        while b"\n" not in self._buf:
            self._sock.settimeout(None if end is None else max(0.001, end - time.monotonic()))
            d = self._sock.recv(65536)
            if not d:
                raise ConnectionLost("connection_lost", "the adapter closed the connection")
            self._buf += d
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def _snapshot(self, r: dict) -> Snapshot:
        self.latest = Snapshot(
            r["session"], r["connected"], r["run"],
            {int(n): Slot(s["type"], s["dir"], s["valid"], bytes.fromhex(s["data"])) for n, s in r["slots"].items()},
            time.monotonic())
        return self.latest
