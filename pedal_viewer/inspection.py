"""Damper acceptance: measure, cite, and sign.

The inspection is built strictly from the raw tape streams.  For every
pedal-up it determines which strings were *released by that pedal* (a key
release strictly before the pedal tail) and measures how long each one keeps
ringing afterwards.  Strings that never had a key release are sympathetic
resonance and are reported as excluded, never as defects.

A damping interval is only issued when the pedal tail marker can be paired
with real pickup sound for the same string.  If the pickup was cut before the
sustain ended, or the string genuinely keeps ringing, no interval is issued
and the piano is flagged for re-inspection.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .tape import (
    KIND_LIFT,
    KIND_MARK,
    KIND_PEDAL,
    KIND_RING,
    KIND_STRING,
    MARK_AUDIO_END,
    MARK_PEDAL_TAIL,
    StringId,
    StreamTapeParser,
    Tape,
    TapeRecord,
    _LIFT,
    _RING,
    _STRING,
)

# Ring amplitude (0..65535) still considered audible.
RING_THRESHOLD = 1800
# How long after the pedal tail a properly damped string may still ring.
DAMP_WINDOW_FRAMES = 4_800          # 100 ms at 48 kHz
# A pedal tail marker is paired with a release if they land this close.
PAIR_TOLERANCE_FRAMES = 48

STATUS_OK = "ok"
STATUS_HYSTERESIS = "hysteresis"
STATUS_TRUNCATED = "pickup_truncated"
STATUS_NO_PICKUP = "no_pickup"
STATUS_UNFINISHED = "unfinished_release"

ANOMALY_STATUSES = frozenset(
    {STATUS_HYSTERESIS, STATUS_TRUNCATED, STATUS_NO_PICKUP})


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """A citation back to one raw tape record."""

    record_index: int
    kind: int
    frame: int
    payload: bytes

    @classmethod
    def from_record(cls, index: int, record: TapeRecord) -> "EvidenceRef":
        return cls(index, record.kind, record.frame, record.payload)


@dataclass(slots=True)
class DampedString:
    string: StringId
    lift_frame: int
    pedal_frame: int
    ring_after: int
    last_ring_frame: int | None
    paired: bool
    status: str
    damping_interval: tuple[int, int] | None
    evidence: list[EvidenceRef] = field(default_factory=list)

    @property
    def release_gap(self) -> int:
        return self.pedal_frame - self.lift_frame

    @property
    def damping_frames(self) -> int | None:
        if self.damping_interval is None:
            return None
        return self.damping_interval[1] - self.damping_interval[0]

    @property
    def abnormal(self) -> bool:
        return self.status in ANOMALY_STATUSES

    def as_dict(self) -> dict:
        return {
            "string": [self.string.channel, self.string.key, self.string.index],
            "lift_frame": self.lift_frame,
            "pedal_frame": self.pedal_frame,
            "release_gap": self.release_gap,
            "ring_after": self.ring_after,
            "last_ring_frame": self.last_ring_frame,
            "paired": self.paired,
            "status": self.status,
            "damping_interval": list(self.damping_interval)
            if self.damping_interval else None,
            "damping_frames": self.damping_frames,
            "evidence": [e.record_index for e in self.evidence],
        }


@dataclass(slots=True)
class ExcludedString:
    string: StringId
    ring_after: int
    reason: str

    def as_dict(self) -> dict:
        return {
            "string": [self.string.channel, self.string.key, self.string.index],
            "ring_after": self.ring_after,
            "reason": self.reason,
        }


@dataclass(slots=True)
class ReleaseInspection:
    pedal_frame: int
    channel: int
    damped: list[DampedString]
    excluded: list[ExcludedString]
    signable: bool
    issue: str = ""

    @property
    def anomalies(self) -> list[DampedString]:
        return [d for d in self.damped if d.abnormal]

    def as_dict(self) -> dict:
        return {
            "pedal_frame": self.pedal_frame,
            "channel": self.channel,
            "signable": self.signable,
            "issue": self.issue,
            "damped": [d.as_dict() for d in self.damped],
            "excluded": [e.as_dict() for e in self.excluded],
        }


@dataclass(slots=True)
class InspectionReport:
    piano_id: str
    order_number: int
    signable: bool
    needs_recheck: bool
    releases: list[ReleaseInspection]
    anomalies: list[DampedString]
    tape_complete: bool
    unfinished_release: bool
    record_count: int
    blocked_reason: str = ""
    signature: bytes | None = None
    signed: bool = False

    def resolve_anomaly(self, string: StringId) -> tuple[int, StringId, str]:
        """Map an anomaly back to its pedal/string so it can be repaired."""
        for damped in self.anomalies:
            if damped.string == string:
                return (damped.pedal_frame, damped.string, damped.status)
        raise KeyError(f"string {string} not among anomalies")

    @property
    def measured_intervals(self) -> list[DampedString]:
        """Strings whose pedal tail was paired with real sound."""
        return [d for release in self.releases for d in release.damped
                if d.damping_interval is not None]

    @property
    def interval_count(self) -> int:
        return len(self.measured_intervals)

    def as_dict(self) -> dict:
        return {
            "piano_id": self.piano_id,
            "order_number": self.order_number,
            "signable": self.signable,
            "needs_recheck": self.needs_recheck,
            "signed": self.signed,
            "tape_complete": self.tape_complete,
            "unfinished_release": self.unfinished_release,
            "blocked_reason": self.blocked_reason,
            "record_count": self.record_count,
            "anomaly_count": len(self.anomalies),
            "anomalies": [
                {"string": [a.string.channel, a.string.key, a.string.index],
                 "pedal_frame": a.pedal_frame,
                 "last_ring_frame": a.last_ring_frame,
                 "status": a.status}
                for a in self.anomalies
            ],
            "releases": [r.as_dict() for r in self.releases],
        }


class NotSignable(RuntimeError):
    """Raised when a signature is requested before the sheet is clean."""


# ---------------------------------------------------------------------------
# Scalar measurement shared by the record path and the batch benchmark
# ---------------------------------------------------------------------------

def measure_damping(pedal_frame: int,
                    ring_frames: list[int], ring_amps: list[int],
                    threshold: int = RING_THRESHOLD,
                    window: int = DAMP_WINDOW_FRAMES
                    ) -> tuple[str, int | None, int, bool]:
    """Return ``(status, last_ring_frame, ring_after, paired)``.

    ``ring_frames`` must already be scoped to this release (from the key
    release up to the next pedal press).  ``paired`` is true when pickup
    sound exists at/after the pedal tail for this string, i.e. the pedal tail
    markers can be matched to real audio.
    """
    ring_after = 0
    last_ring: int | None = None
    paired = False
    for frame, amp in zip(ring_frames, ring_amps):
        if frame < pedal_frame:
            continue
        paired = True
        if amp > ring_after:
            ring_after = amp
        if amp >= threshold:
            last_ring = frame
    if not paired:
        return STATUS_TRUNCATED, None, ring_after, False
    if last_ring is None:
        return STATUS_OK, pedal_frame, ring_after, True
    if last_ring - pedal_frame > window:
        return STATUS_HYSTERESIS, last_ring, ring_after, True
    return STATUS_OK, last_ring, ring_after, True


# ---------------------------------------------------------------------------
# Record-driven inspection
# ---------------------------------------------------------------------------

def _sorted_by_frame(records: list[TapeRecord], kind: int
                     ) -> list[tuple[int, TapeRecord]]:
    return sorted(((i, r) for i, r in enumerate(records) if r.kind == kind),
                  key=lambda item: (item[1].frame, item[0]))


def _pedal_edges(records: list[TapeRecord]
                 ) -> tuple[list[tuple[int, int, int]],
                            dict[int, list[int]]]:
    """Return pedal-up specs and the pedal-down frames per channel.

    The up spec is ``(record_index, channel, frame)``.  Down frames bound the
    decay window: once the pedal is pressed again the next phrase begins, so
    a previous release can no longer be measured past that point.
    """
    releases: list[tuple[int, int, int]] = []
    downs: dict[int, list[int]] = {}
    down: dict[int, bool] = {}
    for index, record in _sorted_by_frame(records, KIND_PEDAL):
        channel = record.payload[0]
        value = record.payload[1]
        now_down = value >= 64
        was_down = down.get(channel, False)
        if now_down and not was_down:
            downs.setdefault(channel, []).append(record.frame)
        if was_down and not now_down:
            releases.append((index, channel, record.frame))
        down[channel] = now_down
    return releases, downs


def inspect_tape(tape: Tape, *, order_number: int = 0,
                 tape_complete: bool = True,
                 unfinished_release: bool = False,
                 threshold: int = RING_THRESHOLD,
                 window: int = DAMP_WINDOW_FRAMES,
                 tolerance: int = PAIR_TOLERANCE_FRAMES) -> InspectionReport:
    """Analyze a parsed tape and produce the blocker report."""
    records = tape.records

    # Raw views, each sorted by frame so record order in the tape is irrelevant.
    # A string declaration opens a new instance that ends at the next
    # declaration of the same id (or at the end of the tape).
    string_map: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
    declarations_by_sid: dict[tuple[int, int, int], list[int]] = {}
    for index, record in _sorted_by_frame(records, KIND_STRING):
        channel, key, idx = _STRING.unpack(record.payload)
        string_map.setdefault((channel, key), []).append(
            (record.frame, idx, index))
        declarations_by_sid.setdefault((channel, key, idx), []).append(
            record.frame)

    lifts_by_key: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for index, record in _sorted_by_frame(records, KIND_LIFT):
        channel, key, _velocity = _LIFT.unpack(record.payload)
        lifts_by_key.setdefault((channel, key), []).append(
            (record.frame, index))

    rings_by_string: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for index, record in _sorted_by_frame(records, KIND_RING):
        channel, key, idx, amp = _RING.unpack(record.payload)
        rings_by_string.setdefault((channel, key, idx), []).append(
            (record.frame, amp, index))

    pedal_tail_frames = sorted(
        record.frame for _i, record in _sorted_by_frame(records, KIND_MARK)
        if record.payload and record.payload[0] == MARK_PEDAL_TAIL)
    audio_end = max(
        (record.frame for _i, record in _sorted_by_frame(records, KIND_MARK)
         if record.payload and record.payload[0] == MARK_AUDIO_END),
        default=None)

    releases: list[ReleaseInspection] = []
    anomalies: list[DampedString] = []
    release_specs, pedal_downs = _pedal_edges(records)
    frames_by_channel: dict[int, list[int]] = {}
    for _index, channel, frame in release_specs:
        frames_by_channel.setdefault(channel, []).append(frame)

    for pedal_index, channel, pedal_frame in release_specs:
        channel_releases = frames_by_channel[channel]
        win_start = _previous(channel_releases, pedal_frame)
        win_end = _next(channel_releases, pedal_frame)
        next_press = _next(pedal_downs.get(channel, []), pedal_frame)
        damped: list[DampedString] = []
        excluded: list[ExcludedString] = []

        for (ch, key), string_entries in sorted(string_map.items()):
            if ch != channel:
                continue
            # The newest declaration at or before this pedal-up is the
            # instance that was sounding during this cycle.  It persists
            # until its next declaration, even across releases, so a string
            # declared only once is still analyzed every cycle.
            active = None
            for entry in string_entries:
                if entry[0] <= pedal_frame:
                    active = entry
                else:
                    break
            if active is None:
                continue
            lift_frame = _latest_between(
                lifts_by_key.get((ch, key), []), win_start, pedal_frame)
            string_frame, string_index, string_record_index = active
            instance_end = _next(
                declarations_by_sid[(ch, key, string_index)], string_frame)
            window_end = min(win_end, instance_end, next_press)
            lower = max(string_frame, lift_frame or 0, win_start)
            ring_entries = [
                (frame, amp, index)
                for frame, amp, index in
                rings_by_string.get((ch, key, string_index), [])
                if lower <= frame < window_end]
            ring_after = sum(1 for e in ring_entries
                             if e[0] >= pedal_frame)
            if lift_frame is None:
                if ring_after:
                    excluded.append(ExcludedString(
                        StringId(ch, key, string_index), ring_after,
                        "sympathetic"))
                continue
            sid = StringId(ch, key, string_index)
            ring_frames = [e[0] for e in ring_entries]
            ring_amps = [e[1] for e in ring_entries]
            status, last_ring, peak, paired = measure_damping(
                pedal_frame, ring_frames, ring_amps, threshold, window)
            tail = _nearest(pedal_tail_frames, pedal_frame, tolerance)
            if audio_end is not None and audio_end < pedal_frame:
                status = STATUS_TRUNCATED
                last_ring = None
                paired = False
            elif not paired or tail is None:
                status = STATUS_NO_PICKUP
                last_ring = None
                paired = False
            if status in (STATUS_OK, STATUS_HYSTERESIS):
                # Real sound was paired with the pedal tail, so a damping
                # interval is measurable; whether it is *signable* depends
                # on the window check (hysteresis is not).
                tail_frame = last_ring if last_ring is not None \
                    and last_ring > pedal_frame else pedal_frame
                interval = (pedal_frame, tail_frame)
            else:
                interval = None
            evidence = [
                _evidence(records, pedal_index),
                _evidence(records, _lift_record_index(
                    lifts_by_key[(ch, key)], lift_frame)),
                _evidence(records, string_record_index),
            ]
            if tail is not None:
                evidence.append(_evidence(
                    records, _tail_record_index(records, tail)))
            if last_ring is not None:
                idx = _ring_record_index(
                    rings_by_string[(ch, key, string_index)], last_ring,
                    lower, window_end)
                if idx is not None:
                    evidence.append(_evidence(records, idx))
            damped.append(DampedString(
                string=sid, lift_frame=lift_frame, pedal_frame=pedal_frame,
                ring_after=peak, last_ring_frame=last_ring,
                paired=paired, status=status, damping_interval=interval,
                evidence=evidence))
        release_signable = all(d.status == STATUS_OK for d in damped) \
            and bool(damped)
        issue = "" if release_signable else (
            "unfinished_release" if unfinished_release else
            "abnormal_strings" if any(d.abnormal for d in damped) else
            "no_damped_strings" if not damped else "unpaired")
        releases.append(ReleaseInspection(
            pedal_frame=pedal_frame, channel=channel, damped=damped,
            excluded=excluded, signable=release_signable, issue=issue))
        anomalies.extend(d for d in damped if d.abnormal)

    blocked = ""
    if unfinished_release:
        blocked = STATUS_UNFINISHED
    elif not tape_complete:
        blocked = "tape_incomplete"
    elif not releases:
        blocked = "no_releases"
    elif anomalies:
        blocked = "abnormal_strings"
    signable = not blocked
    needs_recheck = bool(blocked)
    return InspectionReport(
        piano_id=tape.header.piano_id, order_number=order_number,
        signable=signable, needs_recheck=needs_recheck, releases=releases,
        anomalies=anomalies, tape_complete=tape_complete,
        unfinished_release=unfinished_release,
        record_count=len(records), blocked_reason=blocked)


def _latest_between(entries: list[tuple[int, int]], low: int,
                    high: int) -> int | None:
    best: int | None = None
    for lift_frame, _index in entries:
        if lift_frame <= high:
            if lift_frame > low:
                best = lift_frame
        else:
            break
    return best


def _previous(frames: list[int], target: int) -> int:
    best = 0
    for frame in frames:
        if frame < target:
            best = frame
        else:
            break
    return best


def _next(frames: list[int], target: int) -> int:
    for frame in frames:
        if frame > target:
            return frame
    return 1 << 62


def _nearest(frames: list[int], target: int, tolerance: int) -> int | None:
    best: int | None = None
    best_distance = tolerance + 1
    for frame in frames:
        distance = abs(frame - target)
        if distance <= tolerance and distance < best_distance:
            best, best_distance = frame, distance
    return best


def _lift_record_index(entries: list[tuple[int, int]], frame: int) -> int:
    for lift_frame, index in entries:
        if lift_frame == frame:
            return index
    raise KeyError(frame)


def _tail_record_index(records: list[TapeRecord], frame: int) -> int:
    for index, record in enumerate(records):
        if record.kind == KIND_MARK and record.frame == frame \
                and record.payload and record.payload[0] == MARK_PEDAL_TAIL:
            return index
    raise KeyError(frame)


def _ring_record_index(entries: list[tuple[int, int, int]],
                       frame: int, low: int, high: int) -> int | None:
    for sample_frame, _amp, index in entries:
        if sample_frame == frame and low < sample_frame < high:
            return index
    return None


def _evidence(records: list[TapeRecord], index: int) -> EvidenceRef:
    return EvidenceRef.from_record(index, records[index])


# ---------------------------------------------------------------------------
# Order registry: the ticket number survives re-inspection
# ---------------------------------------------------------------------------

class OrderRegistry:
    def __init__(self) -> None:
        self._next = 1
        self._by_number: dict[int, InspectionReport] = {}
        self._by_piano: dict[str, int] = {}

    def issue(self, piano_id: str) -> int:
        if piano_id in self._by_piano:
            return self._by_piano[piano_id]
        number = self._next
        self._next += 1
        self._by_piano[piano_id] = number
        return number

    def store(self, report: InspectionReport) -> None:
        self._by_number[report.order_number] = report

    def lookup(self, order_number: int) -> InspectionReport | None:
        return self._by_number.get(order_number)

    def number_for(self, piano_id: str) -> int | None:
        return self._by_piano.get(piano_id)


# ---------------------------------------------------------------------------
# Service that turns a tape into an opened / signed sheet
# ---------------------------------------------------------------------------

class InspectionService:
    def __init__(self, threshold: int = RING_THRESHOLD,
                 window: int = DAMP_WINDOW_FRAMES,
                 tolerance: int = PAIR_TOLERANCE_FRAMES) -> None:
        self.registry = OrderRegistry()
        self.threshold = threshold
        self.window = window
        self.tolerance = tolerance

    def open(self, tape: Tape, *, tape_complete: bool = True,
             unfinished_release: bool = False) -> InspectionReport:
        order_number = self.registry.issue(tape.header.piano_id)
        report = inspect_tape(
            tape, order_number=order_number, tape_complete=tape_complete,
            unfinished_release=unfinished_release, threshold=self.threshold,
            window=self.window, tolerance=self.tolerance)
        self.registry.store(report)
        return report

    def recheck(self, order_number: int, tape: Tape, *,
                tape_complete: bool = True,
                unfinished_release: bool = False) -> InspectionReport:
        """Re-inspect repaired material under the same ticket number."""
        existing = self.registry.lookup(order_number)
        if existing is not None and existing.piano_id != tape.header.piano_id:
            raise ValueError("recheck tape belongs to a different piano")
        report = inspect_tape(
            tape, order_number=order_number, tape_complete=tape_complete,
            unfinished_release=unfinished_release, threshold=self.threshold,
            window=self.window, tolerance=self.tolerance)
        self.registry.store(report)
        return report

    def sign(self, report: InspectionReport) -> "Certificate":
        if report.unfinished_release:
            raise NotSignable("release record is still mid-stream")
        if not report.tape_complete:
            raise NotSignable("tape is incomplete")
        if not report.signable:
            raise NotSignable(report.blocked_reason or "not signable")
        report.signed = True
        return Certificate(
            order_number=report.order_number, piano_id=report.piano_id,
            intervals=[
                {"string": [d.string.channel, d.string.key, d.string.index],
                 "pedal_frame": d.damping_interval[0],
                 "last_ring_frame": d.damping_interval[1],
                 "frames": d.damping_frames}
                for release in report.releases for d in release.damped
                if d.damping_interval is not None],
            evidence=sorted({e.record_index for release in report.releases
                             for d in release.damped for e in d.evidence}))

    def inspect_stream(self, piano_id: str, data: bytes,
                       chunk_sizes: tuple[int, ...] = (1,)
                       ) -> tuple[InspectionReport, "StreamTapeParser"]:
        """Feed a tape incrementally and inspect whatever has been received.

        A release record that is still half-received is reported as
        unfinished, which blocks signing even though every fully received
        record has already been analyzed.
        """
        parser = StreamTapeParser()
        sizes = list(chunk_sizes) or [1]
        pos = 0
        step = 0
        total = len(data)
        while pos < total:
            size = sizes[step % len(sizes)]
            if size <= 0:
                raise ValueError("chunk sizes must be positive")
            step += 1
            parser.feed(data[pos:pos + size])
            pos += size
        records = list(parser.records)
        complete = parser.complete
        pending_lift = parser.pending_lift()
        header = parser.header
        if header is None:
            raise ValueError("tape header never completed")
        tape = Tape(header, records)
        order_number = self.registry.issue(piano_id)
        report = inspect_tape(
            tape, order_number=order_number, tape_complete=complete,
            unfinished_release=pending_lift, threshold=self.threshold,
            window=self.window, tolerance=self.tolerance)
        self.registry.store(report)
        return report, parser


@dataclass(slots=True)
class Certificate:
    order_number: int
    piano_id: str
    intervals: list[dict]
    evidence: list[int]

    def as_dict(self) -> dict:
        return {
            "order_number": self.order_number,
            "piano_id": self.piano_id,
            "intervals": self.intervals,
            "evidence_records": self.evidence,
        }
