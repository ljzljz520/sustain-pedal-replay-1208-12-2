"""Terminal viewer: finger-lift vs. actual stop, side by side."""

from __future__ import annotations

import argparse
import sys

from .engine import Analysis
from .material import build_rehearsal
from .pipeline import analyze_reference, analyze_stream

_REASON_LABEL = {
    "lift": "lift     ",
    "pedal_up": "pedal up ",
    "restrike": "restrike ",
    "end_of_take": "end      ",
}


def render_text(analysis: Analysis) -> str:
    frame_at = analysis.frame_at
    lines: list[str] = []
    lines.append(
        f"ppqn={analysis.division}  sample_rate={analysis.sample_rate} Hz  "
        f"end_tick={analysis.end_tick}  end_frame={frame_at(analysis.end_tick)}")
    lines.append("")
    lines.append("Pedal timeline (tick / frame):")
    for point in analysis.pedal:
        state = "DOWN" if point.down else " up "
        lines.append(
            f"  ch{point.channel} tick={point.tick:>7} "
            f"frame={frame_at(point.tick):>9}  CC64={point.value:>3} {state}")
    lines.append("")
    header = (f"{'id':>3} {'ch':>2} {'key':>3}  {'press tick':>10} "
              f"{'lift tick':>10} {'lift frame':>11} | "
              f"{'stop tick':>10} {'stop frame':>11}  reason      gap(ticks)")
    lines.append(header)
    lines.append("-" * len(header))
    for note in analysis.notes:
        lift_tick = note.lift_tick if note.lift_tick is not None else -1
        lift_frame = (frame_at(note.lift_tick)
                      if note.lift_tick is not None else None)
        stop_tick = note.stop_tick if note.stop_tick is not None else -1
        stop_frame = (frame_at(note.stop_tick)
                      if note.stop_tick is not None else None)
        gap = stop_tick - lift_tick
        lines.append(
            f"{note.note_id:>3} {note.channel:>2} {note.key:>3}  "
            f"{note.start_tick:>10} {lift_tick:>10} "
            f"{('-' if lift_frame is None else lift_frame):>11} | "
            f"{stop_tick:>10} {stop_frame:>11}  "
            f"{_REASON_LABEL.get(note.stop_reason, note.stop_reason)}"
            f"{gap:>10}")
    lines.append("")
    lines.append("Stop order (note ids): " +
                 ", ".join(str(i) for i in analysis.stop_order))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sustain-pedal performance viewer (terminal)")
    parser.add_argument("--file", help="MIDI file; defaults to the built-in "
                        "rehearsal clip")
    parser.add_argument("--chunk", default="0",
                        help="comma-separated feed chunk sizes; 0 means read "
                        "the whole file at once")
    parser.add_argument("--sample-rate", type=int, default=48_000)
    args = parser.parse_args(argv)

    if args.file:
        with open(args.file, "rb") as handle:
            data = handle.read()
    else:
        data, _description = build_rehearsal()

    if args.chunk == "0":
        analysis = analyze_reference(data, args.sample_rate)
    else:
        sizes = tuple(int(part) for part in args.chunk.split(",") if part)
        analysis = analyze_stream(data, sizes, args.sample_rate)

    sys.stdout.write(render_text(analysis))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
