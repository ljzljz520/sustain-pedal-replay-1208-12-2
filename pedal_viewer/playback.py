"""Rehearsal playback payloads: pedal action track beside the pickup audio.

The keyboard technician opens a piano and sees two aligned tracks:

* the **pedal action track** (CC64 state changes), and
* the **pickup recording** (per-string ringing amplitude envelopes);

so the two can be played side by side and compared.  Each anomalous tail is
addressable by ``(piano_id, pedal_frame, string)`` so clicking a sheet record
replays exactly that stretch of pickup audio.
"""

from __future__ import annotations

from .inspection import InspectionReport, RING_THRESHOLD
from .tape import (
    KIND_MARK,
    KIND_PEDAL,
    KIND_RING,
    MARK_AUDIO_END,
    MARK_AUDIO_START,
    MARK_PEDAL_TAIL,
    StringId,
    Tape,
    _RING,
)

_PLAYBACK_TAIL_FRAMES = 12_000


def _string_label(sid: StringId) -> str:
    return f"ch{sid.channel + 1}.{sid.key}.{sid.index}"


def build_playback(tape: Tape, report: InspectionReport,
                   sample_rate: int | None = None) -> dict:
    """Assemble the side-by-side pedal/audio view for one piano."""
    rate = sample_rate or tape.header.sample_rate
    pedal_points = []
    down: dict[int, bool] = {}
    for record in tape.records:
        if record.kind != KIND_PEDAL:
            continue
        channel, value = record.payload[0], record.payload[1]
        now_down = value >= 64
        was = down.get(channel, False)
        pedal_points.append({
            "frame": record.frame,
            "frame_ms": round(record.frame * 1000 / rate, 2),
            "channel": channel,
            "value": value,
            "down": now_down,
            "transition": "down" if now_down and not was else
                          "up" if was and not now_down else "move",
        })
        down[channel] = now_down

    audio_start = min((r.frame for r in tape.records
                       if r.kind == KIND_MARK and r.payload
                       and r.payload[0] == MARK_AUDIO_START), default=0)
    audio_end = max((r.frame for r in tape.records
                     if r.kind == KIND_MARK and r.payload
                     and r.payload[0] == MARK_AUDIO_END), default=0)
    tail_marks = [r.frame for r in tape.records
                  if r.kind == KIND_MARK and r.payload
                  and r.payload[0] == MARK_PEDAL_TAIL]

    envelopes: dict[str, dict] = {}
    for record in tape.records:
        if record.kind != KIND_RING:
            continue
        channel, key, index, amp = _RING.unpack(record.payload)
        sid = StringId(channel, key, index)
        label = _string_label(sid)
        entry = envelopes.setdefault(label, {
            "string": [channel, key, index],
            "frames": [],
            "amplitudes": [],
        })
        entry["frames"].append(record.frame)
        entry["amplitudes"].append(amp)

    anomalies = []
    for damped in report.anomalies:
        anomalies.append({
            "label": _string_label(damped.string),
            "string": [damped.string.channel, damped.string.key,
                       damped.string.index],
            "pedal_frame": damped.pedal_frame,
            "status": damped.status,
            "replay": {
                "start_frame": max(audio_start,
                                   damped.pedal_frame - 1_000),
                "end_frame": min(
                    audio_end if audio_end else damped.pedal_frame
                    + _PLAYBACK_TAIL_FRAMES,
                    damped.pedal_frame + _PLAYBACK_TAIL_FRAMES),
                "focus_frame": damped.last_ring_frame
                if damped.last_ring_frame is not None
                else damped.pedal_frame,
            },
            "evidence": [e.record_index for e in damped.evidence],
        })

    return {
        "piano_id": report.piano_id,
        "order_number": report.order_number,
        "sample_rate": rate,
        "audio": {
            "start_frame": audio_start,
            "end_frame": audio_end,
            "pedal_tail_frames": tail_marks,
            "envelopes": list(envelopes.values()),
            "ring_threshold": RING_THRESHOLD,
        },
        "pedal": pedal_points,
        "anomalies": anomalies,
        "signable": report.signable,
        "blocked_reason": report.blocked_reason,
    }


def render_tail_audio(tape: Tape, pedal_frame: int, string: StringId,
                      start_frame: int | None = None,
                      end_frame: int | None = None,
                      sample_rate: int | None = None) -> dict:
    """Return one addressable tail stretch for click-to-replay."""
    rate = sample_rate or tape.header.sample_rate
    audio_start = min((r.frame for r in tape.records
                       if r.kind == KIND_MARK and r.payload
                       and r.payload[0] == MARK_AUDIO_START), default=0)
    audio_end = max((r.frame for r in tape.records
                     if r.kind == KIND_MARK and r.payload
                     and r.payload[0] == MARK_AUDIO_END), default=pedal_frame)
    start = start_frame if start_frame is not None \
        else max(audio_start, pedal_frame - 1_000)
    stop = end_frame if end_frame is not None \
        else pedal_frame + _PLAYBACK_TAIL_FRAMES
    stop = min(stop, audio_end)
    samples = []
    for record in tape.records:
        if record.kind != KIND_RING:
            continue
        channel, key, index, amp = _RING.unpack(record.payload)
        if StringId(channel, key, index) != string:
            continue
        if start <= record.frame <= stop:
            samples.append({"frame": record.frame, "amplitude": amp})
    samples.sort(key=lambda item: item["frame"])
    return {
        "piano_id": tape.header.piano_id,
        "string": [string.channel, string.key, string.index],
        "pedal_frame": pedal_frame,
        "start_frame": start,
        "end_frame": stop,
        "start_ms": round(start * 1000 / rate, 2),
        "end_ms": round(stop * 1000 / rate, 2),
        "sample_rate": rate,
        "samples": samples,
    }
