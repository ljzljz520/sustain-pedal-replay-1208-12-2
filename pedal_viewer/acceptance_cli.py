"""Terminal acceptance viewer: open a piano, read the sheet, sign it."""

from __future__ import annotations

import argparse
import sys

from .acceptance import build_acceptance_fleet, build_special_pair
from .inspection import InspectionReport, InspectionService, NotSignable
from .tape import parse_tape

_STATUS_LABEL = {
    "ok": "合格",
    "hysteresis": "制音迟滞",
    "pickup_truncated": "拾音提前切断",
    "no_pickup": "无可配对实音",
}


def _catalog() -> dict[str, tuple[bytes, object]]:
    catalog: dict[str, tuple[bytes, object]] = {}
    for data, truth in build_acceptance_fleet():
        catalog[truth.piano_id] = (data, truth)
    for data, truth in build_special_pair():
        catalog[truth.piano_id] = (data, truth)
    return catalog


def render_sheet(report: InspectionReport) -> str:
    lines: list[str] = []
    verdict = "可签" if report.signable else "需复检"
    lines.append(f"检验单 #{report.order_number}  琴号 {report.piano_id}  "
                 f"[{verdict}]")
    lines.append(f"原始记录 {report.record_count} 条  "
                 f"琴带完整={'是' if report.tape_complete else '否'}  "
                 f"释放收讫={'否' if report.unfinished_release else '是'}")
    if report.blocked_reason:
        lines.append(f"阻塞原因: {report.blocked_reason}")
    lines.append("")
    header = (f"{'踏板帧':>8} {'通道':>4} {'弦':>7} {'松键帧':>8} "
              f"{'尾音末帧':>9} {'间隔帧':>7}  状态")
    lines.append(header)
    lines.append("-" * len(header))
    for release in report.releases:
        for damped in release.damped:
            sid = damped.string
            interval = damped.damping_interval
            lines.append(
                f"{release.pedal_frame:>8} {sid.channel + 1:>4} "
                f"{sid.key}.{sid.index:<5} {damped.lift_frame:>8} "
                f"{(interval[1] if interval else '-'):>9} "
                f"{(damped.damping_frames if damped.damping_frames is not None else '-'):>7}  "
                f"{_STATUS_LABEL.get(damped.status, damped.status)}")
        if release.excluded:
            keys = ", ".join(f"{e.string.key}.{e.string.index}"
                             for e in release.excluded)
            lines.append(f"{'':>8} 邻音共振（未开单）: {keys}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Damper acceptance inspection (terminal)")
    parser.add_argument("--piano", help="piano id, e.g. PIANO-01")
    parser.add_argument("--list", action="store_true", help="list pianos")
    parser.add_argument("--sign", action="store_true",
                        help="sign the sheet if it is clean")
    args = parser.parse_args(argv)

    catalog = _catalog()
    if args.list or not args.piano:
        for piano_id in sorted(catalog):
            _data, truth = catalog[piano_id]
            tag = "  ★special" if piano_id.startswith(("PIANO-CUT",
                                                       "PIANO-LAG")) else ""
            print(f"{piano_id}{tag}")
        return 0

    if args.piano not in catalog:
        print(f"unknown piano: {args.piano}", file=sys.stderr)
        return 2

    data, _truth = catalog[args.piano]
    service = InspectionService()
    report = service.open(parse_tape(data))
    print(render_sheet(report))
    if args.sign:
        try:
            certificate = service.sign(report)
        except NotSignable as exc:
            print(f"\n拒签: {exc}", file=sys.stderr)
            return 1
        print(f"\n已签检验单 #{certificate.order_number}，"
              f"制音间隔 {len(certificate.intervals)} 条。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
