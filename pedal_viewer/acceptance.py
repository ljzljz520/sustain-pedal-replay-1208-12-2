"""Synthetic acceptance material: tapes plus the ground truth behind them.

Every tape is generated from an explicit model of the performance, so the
tests can compare the analyzer against the truth it was built from:

* each pedal cycle presses the pedal, holds a few strings whose keys are
  released before the tail, and lifts the pedal;
* one sympathetic neighbour string is excited without ever being released;
* anomalies (a string that keeps ringing, a string with no pickup) are
  injected on a named string of a named piano.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .tape import (
    KIND_LIFT,
    KIND_MARK,
    KIND_PEDAL,
    KIND_RING,
    KIND_STRING,
    MARK_AUDIO_END,
    MARK_AUDIO_START,
    MARK_PEDAL_TAIL,
    StringId,
    encode_tape,
    lift_payload,
    mark_payload,
    pedal_payload,
    ring_payload,
    string_payload,
)

SAMPLE_RATE = 48_000
RING_PERIOD = 240
CYCLE_FRAMES = 30_000
PEDAL_UP_OFFSET = 20_000
LIFT_OFFSET = 15_000
LOUD = 9_000
SILENT = 0
AUDIBLE = 1_800

# Status names used in the ground truth (kept stringly so the tape builder
# stays independent from the analyzer's constants).
T_OK = "ok"
T_HYSTERESIS = "hysteresis"
T_NO_PICKUP = "no_pickup"
T_TRUNCATED = "pickup_truncated"

_STANDARD_KEYS = (60, 64, 67)
_NEIGHBOUR_KEY = 71


@dataclass(slots=True)
class AnomalyTruth:
    pedal_frame: int
    string: StringId
    status: str


@dataclass(slots=True)
class PianoTruth:
    piano_id: str
    anomalies: list[AnomalyTruth] = field(default_factory=list)
    expected_status: dict[tuple[int, StringId], str] = field(
        default_factory=dict)
    hand_labels: list[tuple[int, StringId, bool]] = field(
        default_factory=list)
    needs_recheck: bool = False

    def anomaly_strings(self) -> set[StringId]:
        return {a.string for a in self.anomalies}


def build_piano_tape(piano_id: str, *, cycles: int = 6,
                     anomaly: tuple[int, str, StringId] | None = None,
                     truncate_after_cycle: int | None = None,
                     neighbour: bool = True,
                     seed: int = 0) -> tuple[bytes, PianoTruth]:
    """Build one acceptance tape.

    ``anomaly`` is ``(cycle_index, kind, string)``; ``kind`` is one of
    ``hysteresis`` / ``no_pickup``.  ``truncate_after_cycle`` cuts the pickup
    before the pedal tail of every later cycle.
    """
    rng = random.Random(seed)
    records: list[tuple[int, int, bytes]] = []
    truth = PianoTruth(piano_id=piano_id)
    anomaly_cycle, anomaly_kind, anomaly_string = anomaly or (-1, "", StringId(0, 0, 0))

    records.append((100, KIND_MARK, mark_payload(MARK_AUDIO_START)))

    pedal_frames: list[int] = []
    for cycle in range(cycles):
        base = 1_000 + cycle * CYCLE_FRAMES
        down = base
        up = base + PEDAL_UP_OFFSET
        pedal_frames.append(up)
        records.append((down, KIND_PEDAL, pedal_payload(0, 127)))
        records.append((up, KIND_PEDAL, pedal_payload(0, 0)))
        records.append((up, KIND_MARK, mark_payload(MARK_PEDAL_TAIL)))

        truncated = (truncate_after_cycle is not None
                     and cycle > truncate_after_cycle)

        for key in _STANDARD_KEYS:
            sid = StringId(0, key, 0)
            string_at = base + 50
            records.append((string_at, KIND_STRING,
                            string_payload(sid.channel, sid.key, sid.index)))
            lift = base + LIFT_OFFSET
            records.append((lift, KIND_LIFT,
                            lift_payload(sid.channel, sid.key, 90 + key % 8)))

            kind = anomaly_kind if (cycle == anomaly_cycle
                                    and sid == anomaly_string) else T_OK
            if kind == T_NO_PICKUP:
                truth.expected_status[(up, sid)] = T_NO_PICKUP
                truth.anomalies.append(AnomalyTruth(up, sid, T_NO_PICKUP))
                continue

            sustained_until = (up + 6_000) if kind == T_HYSTERESIS else up
            frames = list(range(base + 10_000, up + 240, RING_PERIOD))
            frames += [up + 240, up + 480, up + 720, up + 1_200, up + 2_000]
            if kind == T_HYSTERESIS:
                frames += list(range(up + 2_400, sustained_until + 1, 240))
            ringing_at: list[int] = []
            for frame in sorted(set(frames)):
                if truncated:
                    continue
                if frame < sustained_until:
                    amp = LOUD
                    ringing_at.append(frame)
                else:
                    amp = SILENT
                records.append((frame, KIND_RING,
                                ring_payload(sid.channel, sid.key, sid.index,
                                             amp)))
                if frame >= up:
                    truth.hand_labels.append((frame, sid, amp >= AUDIBLE))
            if truncated:
                truth.expected_status[(up, sid)] = T_TRUNCATED
                truth.anomalies.append(AnomalyTruth(up, sid, T_TRUNCATED))
            elif kind == T_HYSTERESIS:
                truth.expected_status[(up, sid)] = T_HYSTERESIS
                truth.anomalies.append(AnomalyTruth(up, sid, T_HYSTERESIS))
            else:
                truth.expected_status[(up, sid)] = T_OK

        if neighbour:
            sid = StringId(0, _NEIGHBOUR_KEY + (cycle % 3), 0)
            records.append((base + 60, KIND_STRING,
                            string_payload(sid.channel, sid.key, sid.index)))
            # Excited sympathetically but never lifted: no LIFT record.
            for frame in range(base + 10_000, up + 3_000, RING_PERIOD):
                if truncated:
                    continue
                records.append((frame, KIND_RING,
                                ring_payload(sid.channel, sid.key, sid.index,
                                             LOUD - rng.randrange(0, 500))))

    end = 1_000 + cycles * CYCLE_FRAMES + 4_000
    if truncate_after_cycle is not None:
        cut = (1_000 + truncate_after_cycle * CYCLE_FRAMES
               + PEDAL_UP_OFFSET + 2_500)
        records.append((cut, KIND_MARK, mark_payload(MARK_AUDIO_END)))
    else:
        records.append((end, KIND_MARK, mark_payload(MARK_AUDIO_END)))

    records.sort(key=lambda item: item[0])
    truth.needs_recheck = bool(truth.anomalies)
    data = encode_tape(piano_id, records, SAMPLE_RATE, RING_PERIOD)
    return data, truth


def build_acceptance_fleet(*, count: int = 24, anomaly_count: int = 6,
                           cycles: int = 4,
                           seed: int = 20261211
                           ) -> list[tuple[bytes, PianoTruth]]:
    """24 pianos, of which ``anomaly_count`` carry one localized defect."""
    rng = random.Random(seed)
    indices = list(range(count))
    rng.shuffle(indices)
    anomalous = set(indices[:anomaly_count])
    kinds = [T_HYSTERESIS, T_NO_PICKUP]
    fleet: list[tuple[bytes, PianoTruth]] = []
    for index in range(count):
        piano_id = f"PIANO-{index + 1:02d}"
        anomaly = None
        if index in anomalous:
            cycle = rng.randrange(cycles)
            string = StringId(0, rng.choice(_STANDARD_KEYS), 0)
            anomaly = (cycle, rng.choice(kinds), string)
        data, truth = build_piano_tape(
            piano_id, cycles=cycles, anomaly=anomaly,
            seed=seed + index)
        fleet.append((data, truth))
    return fleet


def build_special_pair() -> list[tuple[bytes, PianoTruth]]:
    """Two pianos whose head/tail markers are interleaved with the streams.

    The first has its pickup cut before the sustain ends; the second is a
    genuine damping-hysteresis case.  Only the second can be paired with real
    sound, so only the second can yield a signable damping interval.
    """
    truncated, truncated_truth = build_piano_tape(
        "PIANO-CUT", cycles=4, truncate_after_cycle=1, seed=71)
    hysteresis_string = StringId(0, 64, 0)
    lagging, lagging_truth = build_piano_tape(
        "PIANO-LAG", cycles=4,
        anomaly=(2, T_HYSTERESIS, hysteresis_string), seed=72)
    return [(truncated, truncated_truth), (lagging, lagging_truth)]


# ---------------------------------------------------------------------------
# Frame-by-frame hand-label verification
# ---------------------------------------------------------------------------

def verify_against_hand_labels(report, truth: PianoTruth) -> list[str]:
    """Compare the analyzer with per-frame hand labels.

    Each hand label says whether one string is still audible at one frame.
    The analyzer's answer is the last-ring point of the release that covers
    that string in that pedal cycle.  Returns human-readable mismatches.
    """
    problems: list[str] = []
    # Map (pedal_frame, string) -> last audible frame from the analyzer.
    last_ring: dict[tuple[int, StringId], int | None] = {}
    status_of: dict[tuple[int, StringId], str] = {}
    releases = sorted(report.releases, key=lambda r: r.pedal_frame)
    for release in releases:
        for damped in release.damped:
            key = (release.pedal_frame, damped.string)
            last_ring[key] = damped.last_ring_frame
            status_of[key] = damped.status

    pedal_frames = [r.pedal_frame for r in releases]

    def covering_pedal(frame: int) -> int | None:
        best = None
        for pedal_frame in pedal_frames:
            if pedal_frame <= frame:
                best = pedal_frame
        return best

    for frame, sid, expected_ringing in truth.hand_labels:
        pedal_frame = covering_pedal(frame)
        if pedal_frame is None:
            continue
        key = (pedal_frame, sid)
        if key not in last_ring:
            continue
        last = last_ring[key]
        ringing = last is not None and frame <= last
        # A frame before the pedal tail belongs to the sustained (pre-release)
        # part and is not diagnostic of damping; skip those.
        if frame < pedal_frame:
            continue
        if ringing != expected_ringing:
            problems.append(
                f"{sid.key}:{sid.index} at frame {frame} "
                f"(release {pedal_frame}): "
                f"labelled {'ringing' if expected_ringing else 'silent'}, "
                f"analyzer says {'ringing' if ringing else 'silent'}")

    for (pedal_frame, sid), expected in truth.expected_status.items():
        got = status_of.get((pedal_frame, sid))
        if got != expected:
            problems.append(
                f"{sid} @ {pedal_frame}: expected {expected}, got {got}")

    if report.needs_recheck != bool(truth.anomalies):
        problems.append(
            f"needs_recheck expected {bool(truth.anomalies)}, "
            f"got {report.needs_recheck}")
    return problems
