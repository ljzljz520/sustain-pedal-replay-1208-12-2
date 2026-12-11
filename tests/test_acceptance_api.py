"""Acceptance HTTP API: catalog, inspection, playback, signing, tail replay."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request

from pedal_viewer.app import create_server


class AcceptanceApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _get(self, path: str):
        try:
            with urllib.request.urlopen(self._url(path), timeout=15) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def _post(self, path: str):
        req = urllib.request.Request(self._url(path), data=b"", method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_catalog_lists_twenty_six_pianos(self) -> None:
        status, body = self._get("/api/acceptance")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["pianos"]), 26)

    def test_clean_piano_is_signable_and_signs(self) -> None:
        _status, catalog = self._get("/api/acceptance")
        clean = None
        for piano in catalog["pianos"]:
            _s, inspection = self._get(
                f"/api/acceptance/{piano['piano_id']}/inspection")
            if inspection["signable"]:
                clean = inspection
                break
        self.assertIsNotNone(clean)
        status, body = self._post(
            f"/api/acceptance/{clean['piano_id']}/sign")
        self.assertEqual(status, 200)
        self.assertEqual(body["certificate"]["order_number"],
                         clean["order_number"])
        self.assertGreater(len(body["certificate"]["evidence_records"]), 0)

    def test_anomalous_piano_is_refused(self) -> None:
        _status, catalog = self._get("/api/acceptance")
        anomalous = None
        for piano in catalog["pianos"]:
            _s, inspection = self._get(
                f"/api/acceptance/{piano['piano_id']}/inspection")
            if inspection["anomaly_count"]:
                anomalous = inspection
                break
        self.assertIsNotNone(anomalous)
        status, body = self._post(
            f"/api/acceptance/{anomalous['piano_id']}/sign")
        self.assertEqual(status, 409)
        self.assertIn("blocked_reason", body)

    def test_playback_has_pedal_and_audio_tracks(self) -> None:
        status, body = self._get("/api/acceptance/PIANO-01/playback")
        self.assertEqual(status, 200)
        self.assertGreater(len(body["pedal"]), 0)
        self.assertGreater(len(body["audio"]["envelopes"]), 0)
        self.assertLess(body["audio"]["start_frame"],
                        body["audio"]["end_frame"])

    def test_anomaly_tail_is_addressable_and_replayable(self) -> None:
        _s, inspection = self._get("/api/acceptance/PIANO-01/inspection")
        self.assertGreater(inspection["anomaly_count"], 0)
        anomaly = inspection["anomalies"][0]
        channel, key, index = anomaly["string"]
        status, tail = self._get(
            f"/api/acceptance/PIANO-01/tail?pedal_frame="
            f"{anomaly['pedal_frame']}&channel={channel}&key={key}"
            f"&index={index}")
        self.assertEqual(status, 200)
        self.assertEqual(tail["string"], [channel, key, index])
        self.assertLessEqual(tail["start_frame"], tail["end_frame"])
        self.assertGreater(len(tail["samples"]), 0)
        for sample in tail["samples"]:
            self.assertGreaterEqual(sample["frame"], tail["start_frame"])
            self.assertLessEqual(sample["frame"], tail["end_frame"])

    def test_unknown_piano_is_404(self) -> None:
        status, _body = self._get("/api/acceptance/NOPE/inspection")
        self.assertEqual(status, 404)

    def test_order_number_is_stable_and_queryable(self) -> None:
        _s, first = self._get("/api/acceptance/PIANO-04/inspection")
        _s, second = self._get("/api/acceptance/PIANO-04/inspection")
        self.assertEqual(first["order_number"], second["order_number"])
        status, looked_up = self._get(
            f"/api/orders/{first['order_number']}")
        self.assertEqual(status, 200)
        self.assertEqual(looked_up["piano_id"], "PIANO-04")
        self.assertEqual(looked_up["order_number"], first["order_number"])

    def test_unknown_order_is_404(self) -> None:
        status, _body = self._get("/api/orders/999999")
        self.assertEqual(status, 404)

    def test_acceptance_page_served(self) -> None:
        with urllib.request.urlopen(
                self._url("/acceptance"), timeout=10) as res:
            html = res.read()
        self.assertIn(b"<!DOCTYPE html>", html)
        self.assertIn(b"acceptance.js", html)


if __name__ == "__main__":
    unittest.main()
