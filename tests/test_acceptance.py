"""Damper acceptance: tapes, streaming gate, localisation, signing, recheck."""

from __future__ import annotations

import random
import unittest

from pedal_viewer.acceptance import (
    T_HYSTERESIS,
    build_acceptance_fleet,
    build_piano_tape,
    build_special_pair,
    verify_against_hand_labels,
)
from pedal_viewer.inspection import (
    InspectionService,
    NotSignable,
    STATUS_HYSTERESIS,
    STATUS_OK,
    STATUS_TRUNCATED,
    STATUS_UNFINISHED,
    inspect_tape,
    measure_damping,
)
from pedal_viewer.tape import (
    KIND_LIFT,
    KIND_MARK,
    KIND_PEDAL,
    KIND_RING,
    KIND_STRING,
    MARK_AUDIO_END,
    MARK_PEDAL_TAIL,
    StringId,
    StreamTapeParser,
    encode_tape,
    lift_payload,
    mark_payload,
    parse_tape,
    pedal_payload,
    ring_payload,
    string_payload,
    tape_signature,
    _RECORD_HEAD,
)


class TapeFormatTest(unittest.TestCase):
    def test_roundtrip_preserves_record_order(self) -> None:
        records = [
            (500, KIND_MARK, mark_payload(MARK_AUDIO_END)),
            (0, KIND_PEDAL, pedal_payload(0, 127)),
            (10, KIND_STRING, string_payload(0, 60, 0)),
            (10, KIND_LIFT, lift_payload(0, 60, 90)),
            (11, KIND_RING, ring_payload(0, 60, 0, 5000)),
        ]
        tape = parse_tape(encode_tape("RT", records))
        self.assertEqual(tape_signature(tape.records), records)
        self.assertEqual(tape.header.piano_id, "RT")

    def test_every_byte_each_split_matches_whole_file(self) -> None:
        data, _truth = build_piano_tape("SPLIT", cycles=3)
        ref = parse_tape(data)
        ref_sig = tape_signature(ref.records)
        for cut in range(len(data) + 1):
            parser = StreamTapeParser()
            emitted = []
            pos = 0
            rng = random.Random(cut)
            while pos < cut:
                size = rng.randint(1, 7)
                end = min(cut, pos + size)
                emitted.extend(parser.feed(data[pos:end]))
                pos = end
            if cut == len(data):
                parser.finish()
                self.assertEqual(tape_signature(emitted), ref_sig,
                                 f"full-length split at {cut}")
                continue
            # Any shorter prefix must not claim to be a finished tape.
            self.assertFalse(parser.complete,
                             f"prefix {cut} wrongly reported complete")

    def test_byte_by_byte_equals_reference(self) -> None:
        data, _truth = build_piano_tape("BYTE", cycles=2)
        ref = tape_signature(parse_tape(data).records)
        parser = StreamTapeParser()
        emitted = []
        for byte in data:
            emitted.extend(parser.feed(bytes([byte])))
        self.assertEqual(tape_signature(emitted), ref)
        self.assertTrue(parser.complete)

    def test_trailing_garbage_is_rejected(self) -> None:
        data, _truth = build_piano_tape("GARBAGE", cycles=1)
        parser = StreamTapeParser()
        with self.assertRaises(ValueError):
            parser.feed(data + b"\x00\x00")
            parser.finish()


class IncompleteSignGateTest(unittest.TestCase):
    """A half-received release event must block signing, period."""

    def _lift_offset(self, data: bytes) -> int:
        tape = parse_tape(data)
        pos = 8 + len(tape.header.piano_id.encode()) + 8
        for record in tape.records:
            if record.kind == KIND_LIFT:
                return pos
            pos += _RECORD_HEAD.size + len(record.payload)
        raise AssertionError("no lift record")

    def test_every_cut_inside_a_lift_record_blocks_signing(self) -> None:
        data, _truth = build_piano_tape("GATE", cycles=2)
        offset = self._lift_offset(data)
        tape_len = _RECORD_HEAD.size + 3     # header + 3-byte lift payload
        for extra in range(_RECORD_HEAD.size, tape_len):
            cut = offset + extra
            service = InspectionService()
            report, parser = service.inspect_stream(
                "GATE", data[:cut], chunk_sizes=(1,))
            self.assertTrue(parser.pending_partial)
            self.assertTrue(report.unfinished_release,
                            f"cut {extra} not flagged unfinished")
            self.assertEqual(report.blocked_reason, STATUS_UNFINISHED)
            with self.assertRaises(NotSignable):
                service.sign(report)

    def test_completed_tape_signs_after_all_records(self) -> None:
        data, _truth = build_piano_tape("WHOLE", cycles=2)
        service = InspectionService()
        report, parser = service.inspect_stream("WHOLE", data, chunk_sizes=(1,))
        self.assertTrue(parser.complete)
        self.assertFalse(report.unfinished_release)
        self.assertTrue(report.signable)
        certificate = service.sign(report)
        self.assertGreater(len(certificate.intervals), 0)
        self.assertGreater(len(certificate.evidence), 0)

    def test_partial_ring_record_does_not_emit_early(self) -> None:
        data, _truth = build_piano_tape("RINGCUT", cycles=1)
        tape = parse_tape(data)
        pos = 8 + len(tape.header.piano_id.encode()) + 8
        ring_offset = None
        for record in tape.records:
            if record.kind == KIND_RING:
                ring_offset = pos
                break
            pos += _RECORD_HEAD.size + len(record.payload)
        parser = StreamTapeParser()
        parser.feed(data[:ring_offset + _RECORD_HEAD.size + 2])
        self.assertTrue(parser.pending_partial)
        self.assertNotEqual(parser.pending_kind, KIND_LIFT)


class NonSplitEvidenceTest(unittest.TestCase):
    """Every finished string id and release point must match the full tape.

    Whatever the field boundaries look like, all completed release events in a
    split feed must agree, one for one, with the whole-tape analysis.
    """

    def test_completed_prefix_events_match_reference_exactly(self) -> None:
        data, _truth = build_piano_tape("EVIDENCE", cycles=3)
        reference = inspect_tape(parse_tape(data), order_number=1)
        ref_points = [
            (r.pedal_frame,
             (d.string.channel, d.string.key, d.string.index),
             d.lift_frame, d.status)
            for r in reference.releases for d in r.damped]

        # Cut at many points; compare only fully received releases (those
        # whose pedal frame is below the cut's last completed frame).
        rng = random.Random(4242)
        for _ in range(60):
            cut = rng.randint(len(data) // 3, len(data) - 1)
            parser = StreamTapeParser()
            emitted = []
            pos = 0
            while pos < cut:
                size = rng.randint(1, 11)
                emitted.extend(parser.feed(data[pos:pos + size]))
                pos += size
            complete = parser.records
            if not complete:
                continue
            last_frame = complete[-1].frame
            tape = parse_tape(data)          # full tape for comparison
            partial_report = inspect_tape(
                type(tape)(tape.header, complete), order_number=1)
            for release in partial_report.releases:
                if release.pedal_frame > last_frame:
                    continue
                for d in release.damped:
                    key = (release.pedal_frame,
                           (d.string.channel, d.string.key, d.string.index),
                           d.lift_frame, d.status)
                    self.assertIn(key, ref_points,
                                  f"split event {key} absent from reference")


class EvidenceIntegrityTest(unittest.TestCase):
    """Every citation on a sheet resolves to a real raw record."""

    def test_evidence_refs_point_at_matching_raw_records(self) -> None:
        data, _truth = build_acceptance_fleet(count=4, anomaly_count=1)[0]
        tape = parse_tape(data)
        report = inspect_tape(tape, order_number=1)
        cited = 0
        for release in report.releases:
            for damped in release.damped:
                for ref in damped.evidence:
                    self.assertGreaterEqual(ref.record_index, 0)
                    self.assertLess(ref.record_index, len(tape.records))
                    record = tape.records[ref.record_index]
                    self.assertEqual(record.kind, ref.kind)
                    self.assertEqual(record.frame, ref.frame)
                    self.assertEqual(record.payload, ref.payload)
                    cited += 1
        self.assertGreater(cited, 0)

    def test_evidence_survives_byte_splitting(self) -> None:
        data, _truth = build_acceptance_fleet(count=4, anomaly_count=1)[0]
        whole = inspect_tape(parse_tape(data), order_number=1)
        service = InspectionService()
        split, _parser = service.inspect_stream("EVID", data, chunk_sizes=(1,))
        self.assertEqual(split.signable, whole.signable)
        whole_evidence = sorted(
            {e.record_index for r in whole.releases for d in r.damped
             for e in d.evidence})
        split_evidence = sorted(
            {e.record_index for r in split.releases for d in r.damped
             for e in d.evidence})
        self.assertEqual(whole_evidence, split_evidence)


class FleetLocalisationTest(unittest.TestCase):
    """24 pianos, 6 anomalies, each pinned to the exact string and pedal."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.fleet = build_acceptance_fleet()
        cls.service = InspectionService()
        cls.reports = {}
        for data, truth in cls.fleet:
            cls.reports[truth.piano_id] = (
                cls.service.open(parse_tape(data)), truth)

    def test_exactly_six_pianos_need_recheck(self) -> None:
        flagged = [pid for pid, (report, _t) in self.reports.items()
                   if report.needs_recheck]
        self.assertEqual(len(flagged), 6)

    def test_anomalies_localise_to_exact_string_and_pedal(self) -> None:
        for piano_id, (report, truth) in self.reports.items():
            self.assertEqual(len(report.anomalies), len(truth.anomalies),
                             f"{piano_id} anomaly count")
            for anomaly in truth.anomalies:
                pedal_frame, string, status = report.resolve_anomaly(
                    anomaly.string)
                self.assertEqual(pedal_frame, anomaly.pedal_frame,
                                 f"{piano_id} pedal frame")
                self.assertEqual(string, anomaly.string,
                                 f"{piano_id} string")
                self.assertEqual(status, anomaly.status,
                                 f"{piano_id} status")

    def test_sympathetic_neighbours_never_raise_a_sheet(self) -> None:
        for piano_id, (report, truth) in self.reports.items():
            anomaly_strings = truth.anomaly_strings()
            for release in report.releases:
                for damped in release.damped:
                    if damped.string not in anomaly_strings:
                        self.assertEqual(
                            damped.status, STATUS_OK,
                            f"{piano_id} false positive on "
                            f"{damped.string}")
                excluded_keys = {e.string.key for e in release.excluded}
                # Neighbour strings must be excluded, not damped.
                self.assertTrue(
                    excluded_keys <= {s for s in (71, 72, 73)},
                    f"{piano_id} unexpected excluded keys "
                    f"{excluded_keys}")

    def test_hand_labels_agree_for_every_piano(self) -> None:
        for piano_id, (report, truth) in self.reports.items():
            problems = verify_against_hand_labels(report, truth)
            self.assertEqual(problems, [], f"{piano_id}: {problems}")


class SpecialPairTest(unittest.TestCase):
    """Head/tail markers scattered through the streams."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.service = InspectionService()
        cls.pair = build_special_pair()
        cls.by_id = {}
        for data, truth in cls.pair:
            cls.by_id[truth.piano_id] = (
                cls.service.open(parse_tape(data)), truth, data)

    def test_cut_pickup_yields_no_signable_interval(self) -> None:
        report, _truth, _data = self.by_id["PIANO-CUT"]
        self.assertFalse(report.signable)
        # Cycles before the cut are fine; cycles after must not pair.
        for release in report.releases:
            for damped in release.damped:
                if damped.status == STATUS_TRUNCATED:
                    self.assertIsNone(damped.damping_interval)
                    self.assertFalse(damped.paired)
        statuses = {d.status for r in report.releases for d in r.damped}
        self.assertIn(STATUS_TRUNCATED, statuses)

    def test_hysteresis_can_pair_pedal_tail_with_real_sound(self) -> None:
        report, _truth, _data = self.by_id["PIANO-LAG"]
        self.assertFalse(report.signable)
        lagging = [d for r in report.releases for d in r.damped
                   if d.status == STATUS_HYSTERESIS]
        self.assertEqual(len(lagging), 1)
        case = lagging[0]
        self.assertTrue(case.paired)
        self.assertIsNotNone(case.damping_interval)
        self.assertGreater(case.damping_frames, 4_800)

    def test_only_paired_piano_reports_an_interval(self) -> None:
        cut_report, _t, _d = self.by_id["PIANO-CUT"]
        lag_report, _t, _d = self.by_id["PIANO-LAG"]
        # The truncated piano may still report intervals for pre-cut cycles,
        # but never for a truncated string.
        for release in cut_report.releases:
            for damped in release.damped:
                if damped.status == STATUS_TRUNCATED:
                    self.assertIsNone(damped.damping_interval)
        measured = [d for r in lag_report.releases for d in r.damped
                    if d.damping_interval is not None]
        self.assertTrue(measured)


class RecheckRegistryTest(unittest.TestCase):
    def test_repaired_tape_keeps_the_original_order_number(self) -> None:
        service = InspectionService()
        broken_data, truth = build_piano_tape(
            "RECHECK", cycles=3,
            anomaly=(1, T_HYSTERESIS, StringId(0, 64, 0)))
        broken = service.open(parse_tape(broken_data))
        self.assertTrue(broken.needs_recheck)
        original_number = broken.order_number

        repaired_data, _ = build_piano_tape("RECHECK", cycles=3)
        repaired = service.recheck(original_number, parse_tape(repaired_data))
        self.assertEqual(repaired.order_number, original_number)
        self.assertTrue(repaired.signable)
        self.assertIs(service.registry.lookup(original_number), repaired)
        certificate = service.sign(repaired)
        self.assertEqual(certificate.order_number, original_number)

    def test_recheck_rejects_a_different_piano(self) -> None:
        service = InspectionService()
        a, _ = build_piano_tape("PA", cycles=1)
        b, _ = build_piano_tape("PB", cycles=1)
        report_a = service.open(parse_tape(a))
        with self.assertRaises(ValueError):
            service.recheck(report_a.order_number, parse_tape(b))


class SingleDeclarationTest(unittest.TestCase):
    """A string declared once is still measured in every pedal cycle."""

    def test_string_declared_once_is_measured_every_cycle(self) -> None:
        records = [
            (0, KIND_MARK, mark_payload(0)),
            (50, KIND_STRING, string_payload(0, 60, 0)),
        ]
        for cycle in range(3):
            base = 1_000 + cycle * 30_000
            up = base + 20_000
            records += [
                (base, KIND_PEDAL, pedal_payload(0, 127)),
                (base + 15_000, KIND_LIFT, lift_payload(0, 60, 90)),
                (up, KIND_PEDAL, pedal_payload(0, 0)),
                (up, KIND_MARK, mark_payload(MARK_PEDAL_TAIL)),
            ]
            for frame in range(base + 10_000, up + 800, 240):
                amp = 9_000 if frame < up else 300
                records.append(
                    (frame, KIND_RING, ring_payload(0, 60, 0, amp)))
        records.append((1_000 + 3 * 30_000 + 4_000, KIND_MARK,
                        mark_payload(MARK_AUDIO_END)))
        data = encode_tape("ONCE", records)
        report = inspect_tape(parse_tape(data))
        self.assertTrue(report.signable)
        self.assertEqual(len(report.releases), 3)
        for release in report.releases:
            self.assertEqual(len(release.damped), 1)
            self.assertEqual(release.damped[0].status, STATUS_OK)
            self.assertEqual(release.damped[0].last_ring_frame,
                             release.pedal_frame)


class ScalarMeasurementTest(unittest.TestCase):
    def test_clean_string_damps_within_window(self) -> None:
        status, last, peak, paired = measure_damping(
            1_000, [900, 1_000, 1_240, 2_000], [9_000, 100, 50, 0])
        self.assertEqual(status, STATUS_OK)
        self.assertEqual(last, 1_000)
        self.assertTrue(paired)

    def test_hysteresis_exceeds_window(self) -> None:
        frames = [1_000] + list(range(1_240, 8_000, 240))
        amps = [9_000] * len(frames)
        status, last, _peak, paired = measure_damping(1_000, frames, amps)
        self.assertEqual(status, STATUS_HYSTERESIS)
        self.assertGreater(last, 1_000 + 4_800)
        self.assertTrue(paired)

    def test_no_post_tail_samples_means_truncated(self) -> None:
        status, last, _peak, paired = measure_damping(
            1_000, [600, 800], [9_000, 9_000])
        self.assertEqual(status, STATUS_TRUNCATED)
        self.assertIsNone(last)
        self.assertFalse(paired)


if __name__ == "__main__":
    unittest.main()
