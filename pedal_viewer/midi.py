"""MIDI parsing and encoding.

Two independent parsing paths are provided:

* :func:`parse_file` - reference parser that needs the whole byte string;
* :class:`StreamParser` - state machine that accepts data in arbitrary
  chunks (even one byte at a time).

Both emit the same :class:`MidiEvent` tuples, so the sustain engine never
knows how the bytes were fed in.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MidiEvent:
    track: int
    tick: int
    status: int          # full status byte (running status is resolved here)
    data1: int
    data2: int
    raw: bytes           # complete channel / sysex / meta payload


def encode_vlq(value: int) -> bytes:
    if value < 0:
        raise ValueError("VLQ must be non-negative")
    if value > 0x0FFFFFFF:
        raise ValueError("VLQ out of range")
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    return bytes(reversed(out))


def _read_vlq(buf: bytes, pos: int) -> tuple[int, int]:
    value = 0
    for i in range(5):
        if pos >= len(buf):
            raise ValueError("truncated VLQ")
        byte = buf[pos]
        pos += 1
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            if i == 4 and value > 0x0FFFFFFF:
                raise ValueError("VLQ out of range")
            return value, pos
    raise ValueError("VLQ too long")


# ---------------------------------------------------------------------------
# Reference (whole-file) parser
# ---------------------------------------------------------------------------

def parse_file(data: bytes) -> tuple[int, list[list[MidiEvent]]]:
    if data[:4] != b"MThd":
        raise ValueError("missing MThd header")
    header_len = int.from_bytes(data[4:8], "big")
    if header_len < 6:
        raise ValueError("bad MThd length")
    division = int.from_bytes(data[12:14], "big")
    if division & 0x8000:
        raise ValueError("SMPTE division is not supported")
    pos = 8 + header_len
    tracks: list[list[MidiEvent]] = []
    track_index = 0
    while pos < len(data):
        if data[pos:pos + 4] != b"MTrk":
            raise ValueError("missing MTrk chunk")
        chunk_len = int.from_bytes(data[pos + 4:pos + 8], "big")
        start = pos + 8
        end = start + chunk_len
        pos = end
        events: list[MidiEvent] = []
        cur = start
        tick = 0
        running_status = 0
        while cur < end:
            delta, cur = _read_vlq(data, cur)
            tick += delta
            if cur >= end:
                raise ValueError("truncated track")
            status = data[cur]
            if status < 0x80:
                if not running_status:
                    raise ValueError("data byte without status")
                status = running_status
            else:
                cur += 1
            if status == 0xFF:
                if cur + 2 > end:
                    raise ValueError("truncated meta event")
                meta_type = data[cur]
                length, cur2 = _read_vlq(data, cur + 1)
                if cur2 + length > end:
                    raise ValueError("truncated meta payload")
                raw = bytes([0xFF]) + data[cur:cur2 + length]
                events.append(MidiEvent(track_index, tick, status,
                                        meta_type, 0, raw))
                cur = cur2 + length
                running_status = 0
            elif status in (0xF0, 0xF7):
                length, cur2 = _read_vlq(data, cur)
                if cur2 + length > end:
                    raise ValueError("truncated sysex payload")
                raw = bytes([status]) + data[cur:cur2 + length]
                events.append(MidiEvent(track_index, tick, status, 0, 0, raw))
                cur = cur2 + length
                running_status = 0
            else:
                running_status = status
                high = status & 0xF0
                if high in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                    need = 2
                elif high in (0xC0, 0xD0):
                    need = 1
                else:
                    raise ValueError(f"unknown status 0x{status:02X}")
                if cur + need > end:
                    raise ValueError("truncated channel message")
                payload = data[cur:cur + need]
                cur += need
                data1 = payload[0]
                data2 = payload[1] if need == 2 else 0
                events.append(MidiEvent(track_index, tick, status,
                                        data1, data2, bytes([status]) + payload))
        if cur != end:
            raise ValueError("track length mismatch")
        tracks.append(events)
        track_index += 1
    return division, tracks


# ---------------------------------------------------------------------------
# Incremental parser: accepts data in arbitrary-sized chunks
# ---------------------------------------------------------------------------

_NEED_LEN = {
    0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xE0: 2,
    0xC0: 1, 0xD0: 1,
}


class StreamParser:
    """Parse a MIDI file from :meth:`feed` calls of any size."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._tracks: list[list[MidiEvent]] = []
        self._events: list[MidiEvent] | None = None
        self.division: int | None = None

        self._stage = "header"
        self._need = 14
        self._chunk_remaining = 0
        self._expected_tracks = 0
        self._track_index = -1
        self._tick = 0
        self._running_status = 0
        self._status = 0
        self._delta = 0
        self._delta_bytes = 0

    def feed(self, data: bytes | bytearray) -> list[MidiEvent]:
        self._buf.extend(data)
        out: list[MidiEvent] = []
        self._pump(out)
        return out

    def finish(self) -> tuple[int, list[list[MidiEvent]]]:
        if self._stage != "done":
            raise ValueError("incomplete MIDI data at end of stream")
        if len(self._tracks) != self._expected_tracks:
            raise ValueError(
                f"expected {self._expected_tracks} tracks, "
                f"got {len(self._tracks)}")
        assert self.division is not None
        return self.division, self._tracks

    # -- internals ---------------------------------------------------------

    def _take(self, n: int) -> bool:
        return len(self._buf) >= n

    def _pump(self, out: list[MidiEvent]) -> None:
        while True:
            if self._stage == "header":
                if not self._take(14):
                    return
                if bytes(self._buf[:4]) != b"MThd":
                    raise ValueError("missing MThd header")
                header_len = int.from_bytes(self._buf[4:8], "big")
                if header_len < 6:
                    raise ValueError("bad MThd length")
                self._need = 8 + header_len
                if not self._take(self._need):
                    return
                division = int.from_bytes(self._buf[12:14], "big")
                if division & 0x8000:
                    raise ValueError("SMPTE division is not supported")
                self.division = division
                self._expected_tracks = int.from_bytes(self._buf[10:12], "big")
                del self._buf[:self._need]
                self._stage = "chunk_header"
                self._need = 8

            elif self._stage == "chunk_header":
                if not self._take(8):
                    return
                if bytes(self._buf[:4]) != b"MTrk":
                    raise ValueError("missing MTrk chunk")
                chunk_len = int.from_bytes(self._buf[4:8], "big")
                del self._buf[:8]
                self._track_index += 1
                self._events = []
                self._tracks.append(self._events)
                self._chunk_remaining = chunk_len
                self._tick = 0
                self._running_status = 0
                self._stage = "delta"

            elif self._stage == "delta":
                if self._chunk_remaining == 0:
                    self._stage = "chunk_done"
                    continue
                if not self._buf:
                    return
                byte = self._buf[0]
                self._delta = (self._delta << 7) | (byte & 0x7F)
                self._delta_bytes += 1
                if self._delta_bytes > 4:
                    raise ValueError("VLQ too long")
                del self._buf[0]
                self._chunk_remaining -= 1
                if not byte & 0x80:
                    self._tick += self._delta
                    self._delta = 0
                    self._delta_bytes = 0
                    self._stage = "status"

            elif self._stage == "status":
                if not self._buf:
                    return
                if self._chunk_remaining == 0:
                    raise ValueError("truncated track")
                byte = self._buf[0]
                if byte < 0x80:
                    if not self._running_status:
                        raise ValueError("data byte without status")
                    self._status = self._running_status
                    self._stage = "channel_payload"
                else:
                    del self._buf[0]
                    self._chunk_remaining -= 1
                    self._status = byte
                    if byte == 0xFF:
                        self._stage = "meta_type"
                    elif byte in (0xF0, 0xF7):
                        self._stage = "sysex_len"
                    else:
                        self._running_status = byte
                        self._stage = "channel_payload"

            elif self._stage == "meta_type":
                if not self._buf:
                    return
                if self._chunk_remaining == 0:
                    raise ValueError("truncated meta event")
                meta_type = self._buf[0]
                del self._buf[0]
                self._chunk_remaining -= 1
                self._meta_type = meta_type
                self._stage = "meta_len"

            elif self._stage in ("meta_len", "sysex_len"):
                if not self._buf:
                    return
                if self._chunk_remaining == 0:
                    raise ValueError("truncated event length")
                byte = self._buf[0]
                self._delta = (self._delta << 7) | (byte & 0x7F)
                self._delta_bytes += 1
                if self._delta_bytes > 4:
                    raise ValueError("VLQ too long")
                del self._buf[0]
                self._chunk_remaining -= 1
                if not byte & 0x80:
                    self._need = self._delta
                    self._delta = 0
                    self._delta_bytes = 0
                    self._stage = ("meta_payload" if self._stage ==
                                   "meta_len" else "sysex_payload")

            elif self._stage in ("meta_payload", "sysex_payload"):
                if self._chunk_remaining < self._need:
                    raise ValueError("truncated event payload")
                if len(self._buf) < self._need:
                    return
                length = self._need
                payload = bytes(self._buf[:length])
                del self._buf[:length]
                self._chunk_remaining -= length
                if self._stage == "meta_payload":
                    event = MidiEvent(
                        self._track_index, self._tick, 0xFF,
                        self._meta_type, 0,
                        bytes([0xFF, self._meta_type])
                        + encode_vlq(length) + payload)
                else:
                    event = MidiEvent(
                        self._track_index, self._tick,
                        self._status, 0, 0,
                        bytes([self._status]) + encode_vlq(length) + payload)
                assert self._events is not None
                self._events.append(event)
                out.append(event)
                self._running_status = 0
                self._stage = "delta"

            elif self._stage == "channel_payload":
                need = _NEED_LEN.get(self._status & 0xF0)
                if need is None:
                    raise ValueError(
                        f"unknown status 0x{self._status:02X}")
                if self._chunk_remaining < need:
                    raise ValueError("truncated channel message")
                if len(self._buf) < need:
                    return
                payload = bytes(self._buf[:need])
                del self._buf[:need]
                self._chunk_remaining -= need
                data1 = payload[0]
                data2 = payload[1] if need == 2 else 0
                event = MidiEvent(
                    self._track_index, self._tick, self._status,
                    data1, data2, bytes([self._status]) + payload)
                assert self._events is not None
                self._events.append(event)
                out.append(event)
                self._stage = "delta"

            elif self._stage == "chunk_done":
                if self._chunk_remaining != 0:
                    raise ValueError("track length mismatch")
                if self._buf:
                    self._stage = "chunk_header"
                    self._need = 8
                    continue
                self._stage = "done"
                return

            elif self._stage == "done":
                if self._buf:
                    self._stage = "chunk_header"
                    self._need = 8
                else:
                    return
