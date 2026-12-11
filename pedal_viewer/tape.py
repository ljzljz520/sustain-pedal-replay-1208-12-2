"""Inspection tape: the raw streams a damper acceptance run is based on.

A tape is a self-describing, length-prefixed binary record stream.  It carries
exactly the three raw sources the inspection sheet is allowed to cite:

* ``PEDAL``  - the pedal action track (CC64 equivalent: channel + value);
* ``LIFT``   - a key release (松键): channel + key + velocity;
* ``STRING`` - a string identification (琴弦标识): channel + key + string index;

plus the pickup recording in two forms:

* ``MARK``   - the head/tail markers of the audio pickup (首末记号);
* ``RING``   - ringing amplitude samples of one string (拾音实录).

Records are stored as ``frame:u32 | kind:u8 | length:u8 | payload``.  The
length prefix means a record that is only half received never leaks out as a
complete event, which is what the signing gate relies on.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = b"PVTAPE01"

KIND_PEDAL = 0x10
KIND_LIFT = 0x11
KIND_STRING = 0x12
KIND_MARK = 0x20
KIND_RING = 0x30

MARK_AUDIO_START = 0
MARK_AUDIO_END = 1
MARK_PEDAL_TAIL = 2

_HEADER_FIXED = struct.Struct("<8sB")          # magic + piano id length
_HEADER_TAIL = struct.Struct("<IHI")           # sample rate, ring period, count
_RECORD_HEAD = struct.Struct("<IBB")           # frame, kind, payload length

_PEDAL = struct.Struct("<BB")                  # channel, value
_LIFT = struct.Struct("<BBB")                  # channel, key, velocity
_STRING = struct.Struct("<BBB")                # channel, key, index
_MARK = struct.Struct("<B")                    # mark kind
_RING = struct.Struct("<BBBH")                 # channel, key, index, amplitude

AMPLITUDE_MAX = 0xFFFF


@dataclass(frozen=True, slots=True)
class TapeHeader:
    piano_id: str
    sample_rate: int
    ring_period: int
    record_count: int


@dataclass(frozen=True, slots=True)
class TapeRecord:
    frame: int
    kind: int
    payload: bytes

    @property
    def data1(self) -> int:
        return self.payload[0] if self.payload else 0


@dataclass(frozen=True, slots=True)
class StringId:
    channel: int
    key: int
    index: int


@dataclass(slots=True)
class Tape:
    header: TapeHeader
    records: list[TapeRecord]
    source_bytes: bytes = b""


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

def pedal_payload(channel: int, value: int) -> bytes:
    return _PEDAL.pack(channel, value)


def lift_payload(channel: int, key: int, velocity: int = 0) -> bytes:
    return _LIFT.pack(channel, key, velocity)


def string_payload(channel: int, key: int, index: int) -> bytes:
    return _STRING.pack(channel, key, index)


def mark_payload(kind: int) -> bytes:
    return _MARK.pack(kind)


def ring_payload(channel: int, key: int, index: int, amplitude: int) -> bytes:
    if not 0 <= amplitude <= AMPLITUDE_MAX:
        raise ValueError("ring amplitude out of range")
    return _RING.pack(channel, key, index, amplitude)


def encode_tape(piano_id: str, records: list[tuple[int, int, bytes]],
                sample_rate: int = 48_000,
                ring_period: int = 240) -> bytes:
    """Encode ``(frame, kind, payload)`` triples into a tape.

    Record order is preserved exactly; frames may interleave freely so the
    head/tail markers of material can be scattered through the performance.
    """
    name = piano_id.encode("utf-8")
    if len(name) > 255:
        raise ValueError("piano id too long")
    out = bytearray()
    out += MAGIC
    out += bytes([len(name)]) + name
    out += _HEADER_TAIL.pack(sample_rate, ring_period, len(records))
    for frame, kind, payload in records:
        if not 0 <= frame <= 0xFFFFFFFF:
            raise ValueError("frame out of range")
        if not 0 <= kind <= 0xFF or len(payload) > 0xFF:
            raise ValueError("bad record header")
        out += _RECORD_HEAD.pack(frame, kind, len(payload))
        out += payload
    return bytes(out)


# ---------------------------------------------------------------------------
# Reference parser (needs the whole byte string)
# ---------------------------------------------------------------------------

def _decode_header(data: bytes) -> tuple[TapeHeader, int]:
    if len(data) < _HEADER_FIXED.size:
        raise ValueError("truncated tape header")
    magic, id_len = _HEADER_FIXED.unpack_from(data, 0)
    if magic != MAGIC:
        raise ValueError("missing PVTAPE magic")
    pos = _HEADER_FIXED.size
    if pos + id_len + _HEADER_TAIL.size > len(data):
        raise ValueError("truncated tape header")
    piano_id = data[pos:pos + id_len].decode("utf-8")
    pos += id_len
    sample_rate, ring_period, record_count = _HEADER_TAIL.unpack_from(data, pos)
    pos += _HEADER_TAIL.size
    return TapeHeader(piano_id, sample_rate, ring_period, record_count), pos


def parse_tape(data: bytes) -> Tape:
    header, pos = _decode_header(data)
    records: list[TapeRecord] = []
    total = len(data)
    while pos < total:
        if pos + _RECORD_HEAD.size > total:
            raise ValueError("truncated record header")
        frame, kind, length = _RECORD_HEAD.unpack_from(data, pos)
        pos += _RECORD_HEAD.size
        if pos + length > total:
            raise ValueError("truncated record payload")
        payload = bytes(data[pos:pos + length])
        pos += length
        records.append(TapeRecord(frame, kind, payload))
    if len(records) != header.record_count:
        raise ValueError(
            f"expected {header.record_count} records, got {len(records)}")
    return Tape(header, records, data)


# ---------------------------------------------------------------------------
# Incremental parser: arbitrary chunks, including one byte at a time
# ---------------------------------------------------------------------------

class StreamTapeParser:
    """Decode a tape from :meth:`feed` calls of any size.

    ``complete`` only becomes true once the declared record count has been
    emitted *and* no partial bytes are buffered.  ``pending_partial`` reports
    a record whose header/payload was only partly received, which the signing
    gate treats as an unfinished release.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.header: TapeHeader | None = None
        self.records: list[TapeRecord] = []
        self._remaining = 0
        self._need_id = 0
        self._piano_bytes = b""
        self._stage = "fixed"

    # -- public ------------------------------------------------------------
    def feed(self, data: bytes | bytearray) -> list[TapeRecord]:
        self._buf.extend(data)
        out: list[TapeRecord] = []
        self._pump(out)
        return out

    def finish(self) -> Tape:
        if not self.complete:
            raise ValueError("incomplete tape at end of stream")
        assert self.header is not None
        return Tape(self.header, list(self.records))

    @property
    def complete(self) -> bool:
        return (self._stage == "records"
                and self._remaining == 0
                and not self._buf)

    @property
    def records_started(self) -> bool:
        return self._stage == "records"

    @property
    def pending_partial(self) -> bool:
        """A record header/payload was only partly received."""
        return self._stage == "records" and bool(self._buf)

    @property
    def pending_kind(self) -> int | None:
        if not self.pending_partial:
            return None
        if len(self._buf) >= 5:          # kind byte of the record header
            return self._buf[4]
        return None

    @property
    def pending_frame(self) -> int | None:
        if not self.pending_partial or len(self._buf) < 4:
            return None
        return int.from_bytes(self._buf[:4], "little")

    def pending_lift(self) -> bool:
        """True when the half-received record is (or may be) a key release."""
        if not self.pending_partial:
            return False
        kind = self.pending_kind
        return kind is None or kind == KIND_LIFT

    # -- internals ---------------------------------------------------------
    def _pump(self, out: list[TapeRecord]) -> None:
        while True:
            if self._stage == "fixed":
                if len(self._buf) < _HEADER_FIXED.size:
                    return
                magic, id_len = _HEADER_FIXED.unpack_from(self._buf, 0)
                if magic != MAGIC:
                    raise ValueError("missing PVTAPE magic")
                del self._buf[:_HEADER_FIXED.size]
                self._need_id = id_len
                self._stage = "piano_id"
                continue

            if self._stage == "piano_id":
                if len(self._buf) < self._need_id:
                    return
                self._piano_bytes = bytes(self._buf[:self._need_id])
                del self._buf[:self._need_id]
                self._stage = "header_tail"
                continue

            if self._stage == "header_tail":
                if len(self._buf) < _HEADER_TAIL.size:
                    return
                sample_rate, ring_period, count = _HEADER_TAIL.unpack_from(
                    self._buf, 0)
                del self._buf[:_HEADER_TAIL.size]
                self.header = TapeHeader(
                    self._piano_bytes.decode("utf-8"),
                    sample_rate, ring_period, count)
                self._remaining = count
                self._stage = "records"
                continue

            if self._stage == "records":
                if self._remaining == 0:
                    if self._buf:
                        raise ValueError("trailing bytes after last record")
                    return
                if len(self._buf) < _RECORD_HEAD.size:
                    return
                frame, kind, length = _RECORD_HEAD.unpack_from(self._buf, 0)
                if len(self._buf) < _RECORD_HEAD.size + length:
                    return
                del self._buf[:_RECORD_HEAD.size]
                payload = bytes(self._buf[:length])
                del self._buf[:length]
                self._remaining -= 1
                record = TapeRecord(frame, kind, payload)
                self.records.append(record)
                out.append(record)
                continue


def tape_signature(records: list[TapeRecord]) -> list[tuple[int, int, bytes]]:
    return [(r.frame, r.kind, r.payload) for r in records]
