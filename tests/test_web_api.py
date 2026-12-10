"""HTTP API smoke tests on an ephemeral server port."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request

from pedal_viewer.app import create_server
from pedal_viewer.material import build_rehearsal


class WebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever,
                                     daemon=True)
        cls.thread.start()
        cls.midi, _ = build_rehearsal()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _get(self, path: str) -> bytes:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}", timeout=10) as res:
            return res.read()

    def test_index_page(self) -> None:
        body = self._get("/")
        self.assertIn(b"<!DOCTYPE html>", body)
        self.assertIn(b"app.js", body)

    def test_rehearsal_payload_has_lift_and_stop_frames(self) -> None:
        payload = json.loads(self._get("/api/rehearsal"))
        self.assertGreater(len(payload["notes"]), 0)
        for note in payload["notes"]:
            self.assertIsNotNone(note["lift_frame"])
            self.assertIsNotNone(note["stop_frame"])
            self.assertLessEqual(note["lift_frame"], note["stop_frame"])
        self.assertEqual(len(payload["stop_order"]), len(payload["notes"]))

    def test_streaming_endpoint_matches_reference(self) -> None:
        reference = json.loads(self._get("/api/rehearsal"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/analyze?chunk=1",
            data=self.midi, method="POST",
            headers={"Content-Type": "audio/midi"})
        with urllib.request.urlopen(req, timeout=10) as res:
            streamed = json.loads(res.read())
        self.assertEqual(streamed["stop_order"], reference["stop_order"])
        self.assertEqual(
            [(n["id"], n["lift_tick"], n["stop_tick"], n["stop_reason"])
             for n in streamed["notes"]],
            [(n["id"], n["lift_tick"], n["stop_tick"], n["stop_reason"])
             for n in reference["notes"]])

    def test_bursty_feed_endpoint_matches_reference(self) -> None:
        reference = json.loads(self._get("/api/rehearsal"))
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/analyze?chunk=1,1,7,3,64,255",
            data=self.midi, method="POST")
        with urllib.request.urlopen(req, timeout=10) as res:
            streamed = json.loads(res.read())
        self.assertEqual(
            [n["stop_frame"] for n in streamed["notes"]],
            [n["stop_frame"] for n in reference["notes"]])


if __name__ == "__main__":
    unittest.main()
