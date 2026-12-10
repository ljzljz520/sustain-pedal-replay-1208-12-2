"""Rehearsal material: MIDI bytes with alternating pedal work and re-attacks.

The generated file deliberately mixes:

* 12 alternating sustain-pedal cycles (down/up) on channel 1;
* notes whose fingers lift while the pedal is held, so the *finger lift*
  tick and the *actual stop* tick differ;
* hard re-strikes of the same key while the pedal is still down, which cut
  the previous sounding note short;
* sysex and meta events plus running-status encoded messages, so the
  streaming parser has to deal with more than plain channel data.
"""

from __future__ import annotations

import random

from .midi import encode_vlq

_DEFAULT_PPQN = 480


def _track_chunk(body: bytes) -> bytes:
    return b"MTrk" + len(body).to_bytes(4, "big") + body


def _delta_message(delta: int, message: bytes) -> bytes:
    return encode_vlq(delta) + message


def _meta(meta_type: int, payload: bytes) -> bytes:
    return b"\xFF" + bytes([meta_type]) + encode_vlq(len(payload)) + payload


def _tempo_meta(us_per_quarter: int) -> bytes:
    return _meta(0x51, us_per_quarter.to_bytes(3, "big"))


def _sysex(payload: bytes) -> bytes:
    return b"\xF0" + encode_vlq(len(payload) + 1) + payload + b"\xF7"


def encode_midi(division: int, track_events: list[tuple[int, bytes]]) -> bytes:
    """Encode one format-0 track from (tick, raw_message) pairs."""
    header = (b"MThd" + (6).to_bytes(4, "big") + (0).to_bytes(2, "big")
              + (1).to_bytes(2, "big") + division.to_bytes(2, "big"))
    body = bytearray()
    last_tick = 0
    for tick, message in track_events:
        body += _delta_message(tick - last_tick, message)
        last_tick = tick
    body += _delta_message(0, _meta(0x2F, b""))
    return header + _track_chunk(bytes(body))


def build_rehearsal(seed: int = 20261210,
                    ppqn: int = _DEFAULT_PPQN) -> tuple[bytes, dict]:
    """Return (midi_bytes, description) for the canonical rehearsal clip.

    Channel layout:
      1 - sustain pedal (CC64) and the main piano part
      2 - a second hand playing, also pedalled via its own CC64
    """
    rng = random.Random(seed)
    events: list[tuple[int, bytes]] = []
    tick = 0

    events.append((tick, _meta(0x03, b"Pedal rehearsal")))
    # Two tempo regions so tick->sample conversion must follow the tempo map.
    events.append((tick, _tempo_meta(500_000)))          # 120 BPM
    events.append((tick, _sysex(b"\x7D\x01\x02\x03")))

    pedal_events: list[tuple[int, int]] = []
    note_offs: list[tuple[int, int, int]] = []
    restrikes: list[tuple[int, int]] = []

    beat = ppqn
    cycle_len = 4 * beat
    # Channel 1: 12 alternating down/up pedal cycles.
    for cycle in range(12):
        cycle_start = tick + cycle * cycle_len
        down_tick = cycle_start
        up_tick = cycle_start + 3 * beat
        events.append((down_tick, bytes([0xB0, 64, 127])))
        pedal_events.append((down_tick, 127))
        events.append((up_tick, bytes([0xB0, 64, 0])))
        pedal_events.append((up_tick, 0))

        # Two notes per cycle: pressed after the pedal goes down, finger
        # lifted before the pedal comes up -> stop happens at pedal up.
        for j in range(2):
            key = 60 + ((cycle + j) % 12)
            on_tick = down_tick + beat // 2 + j * beat
            off_tick = on_tick + beat
            events.append((on_tick, bytes([0x90, key, 96])))
            events.append((off_tick, bytes([0x80, key, 0])))
            note_offs.append((off_tick, 1, key))

        # Every third cycle: hammer the same key twice while the pedal is
        # held. The second attack cuts the first note at its own tick.
        if cycle % 3 == 2:
            key = 72
            first_on = down_tick + beat
            hard_on = first_on + beat // 2
            events.append((first_on, bytes([0x90, key, 110])))
            events.append((hard_on, bytes([0x90, key, 120])))
            restrikes.append((hard_on, key))
            events.append((up_tick - beat // 4,
                           bytes([0x80, key, 0])))
            note_offs.append((up_tick - beat // 4, 1, key))

    # Half-time tempo change in the middle of the take.
    midpoint = tick + 6 * cycle_len
    events.append((midpoint, _tempo_meta(750_000)))        # 80 BPM
    events.append((midpoint, _meta(0x01, b"tempo shift")))

    # Channel 2: its own pedal, interleaved so channels share tick values.
    for cycle in range(12):
        cycle_start = tick + cycle * cycle_len + beat
        down_tick = cycle_start
        up_tick = cycle_start + 2 * beat
        # Half-pedal values in between must not count as a release.
        events.append((down_tick, bytes([0xB1, 64, 100])))
        pedal_events.append((down_tick, 100))
        events.append((down_tick + beat, bytes([0xB1, 64, 64])))
        pedal_events.append((down_tick + beat, 64))
        events.append((up_tick, bytes([0xB1, 64, 10])))
        pedal_events.append((up_tick, 10))
        key = 48 + (cycle % 8)
        events.append((down_tick + beat // 4,
                       bytes([0x91, key, 88])))
        events.append((up_tick + beat // 2,
                       bytes([0x81, key, 0])))
        note_offs.append((up_tick + beat // 2, 2, key))

    # Trailing sysex and some running-status friendly CC spam.
    end_tick = tick + 12 * cycle_len + beat
    events.append((end_tick, _sysex(b"\x7E\x7F\x09\x01")))
    for k in range(8):
        events.append((end_tick + k * 10, bytes([0xB0, 7, 100 - k * 5])))

    events.sort(key=lambda item: item[0])
    midi = encode_midi(ppqn, events)
    description = {
        "ppqn": ppqn,
        "pedal_cycles": 12,
        "pedal_events": sorted(pedal_events),
        "finger_lifts": sorted(note_offs),
        "restrikes": sorted(restrikes),
        "tempo_changes": [(0, 500_000), (midpoint, 750_000)],
    }
    return midi, description


def build_long_session(cycles: int = 1400,
                       ppqn: int = _DEFAULT_PPQN) -> tuple[bytes, dict]:
    """Long, regular pedal session used by the concurrency benchmark.

    Each cycle emits pedal down, four note on/off pairs (with re-attacks
    on every fifth cycle) and pedal up, so the event count is known and
    the stream stays busy for several seconds at 2000 events/second.
    """
    events: list[tuple[int, bytes]] = [(0, _tempo_meta(500_000))]
    beat = ppqn
    tick = 0
    restrike_count = 0
    for cycle in range(cycles):
        base = tick + cycle * 4 * beat
        events.append((base, bytes([0xB0, 64, 127])))
        for j in range(4):
            key = 48 + ((cycle * 4 + j) % 40)
            on_tick = base + beat // 4 + j * (beat // 2)
            events.append((on_tick, bytes([0x90, key, 96])))
            events.append((on_tick + beat // 4,
                           bytes([0x80, key, 0])))
        if cycle % 5 == 4:
            key = 84
            events.append((base + beat, bytes([0x90, key, 115])))
            events.append((base + beat + beat // 8,
                           bytes([0x90, key, 120])))
            events.append((base + 2 * beat, bytes([0x80, key, 0])))
            restrike_count += 1
        events.append((base + 3 * beat, bytes([0xB0, 64, 0])))
    events.sort(key=lambda item: item[0])
    midi = encode_midi(ppqn, events)
    return midi, {
        "ppqn": ppqn,
        "pedal_cycles": cycles,
        "restrikes": restrike_count,
        "event_count": len(events) + 1,
    }
