"""Browser viewer and JSON API, stdlib only."""

from __future__ import annotations

import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .acceptance import build_acceptance_fleet, build_special_pair
from .engine import DEFAULT_SAMPLE_RATE
from .inspection import InspectionReport, InspectionService, NotSignable
from .material import build_rehearsal
from .pipeline import analyze_reference, analyze_stream
from .playback import build_playback, render_tail_audio
from .tape import StringId, parse_tape

_STATIC = Path(__file__).parent / "static"
_CATALOG_CACHE: dict | None = None
_SERVICE: InspectionService | None = None
_SERVICE_LOCK = threading.RLock()


def _acceptance_catalog():
    """Return ``{piano_id: (tape_bytes, truth)}`` for the demo fleet.

    The tapes are generated deterministically, so the catalog is built once
    and reused across requests and the shared server thread pool.
    """
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        catalog = {}
        for data, truth in build_acceptance_fleet():
            catalog[truth.piano_id] = (data, truth)
        for data, truth in build_special_pair():
            catalog[truth.piano_id] = (data, truth)
        _CATALOG_CACHE = catalog
    return _CATALOG_CACHE


def _acceptance_service() -> InspectionService:
    """One registry for the server lifetime, so order numbers persist."""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = InspectionService()
    return _SERVICE


def _open_report(piano_id: str) -> InspectionReport | None:
    catalog = _acceptance_catalog()
    if piano_id not in catalog:
        return None
    data, _truth = catalog[piano_id]
    service = _acceptance_service()
    with _SERVICE_LOCK:
        return service.open(parse_tape(data))


class _Handler(BaseHTTPRequestHandler):
    server_version = "PedalViewer/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _send_json(self, payload: dict,
                   status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._send_file(_STATIC / "index.html", "text/html; charset=utf-8")
            return
        if url.path == "/app.js":
            self._send_file(_STATIC / "app.js",
                            "application/javascript; charset=utf-8")
            return
        if url.path == "/app.css":
            self._send_file(_STATIC / "app.css", "text/css; charset=utf-8")
            return
        if url.path in ("/acceptance", "/acceptance.html"):
            self._send_file(_STATIC / "acceptance.html",
                            "text/html; charset=utf-8")
            return
        if url.path == "/acceptance.js":
            self._send_file(_STATIC / "acceptance.js",
                            "application/javascript; charset=utf-8")
            return
        if url.path == "/acceptance.css":
            self._send_file(_STATIC / "acceptance.css",
                            "text/css; charset=utf-8")
            return
        if url.path == "/api/rehearsal/midi":
            data, _description = build_rehearsal()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/midi")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path == "/api/rehearsal":
            query = self._parse_query(url.query)
            try:
                sample_rate = int(query.get(
                    "sample_rate", [str(DEFAULT_SAMPLE_RATE)])[0])
            except ValueError:
                self._send_json({"error": "bad sample_rate"},
                                HTTPStatus.BAD_REQUEST)
                return
            data, description = build_rehearsal()
            analysis = analyze_reference(data, sample_rate)
            payload = analysis.as_dict()
            payload["material"] = {
                key: value for key, value in description.items()
                if key in ("pedal_cycles", "tempo_changes")
            }
            self._send_json(payload)
            return
        if url.path == "/api/acceptance":
            catalog = _acceptance_catalog()
            self._send_json({
                "pianos": [
                    {"piano_id": piano_id,
                     "tape_bytes": len(data),
                     "special": piano_id.startswith("PIANO-CUT")
                     or piano_id.startswith("PIANO-LAG")}
                    for piano_id, (data, _truth) in sorted(catalog.items())],
            })
            return
        if url.path.startswith("/api/orders/"):
            self._handle_order_lookup(url)
            return
        if url.path.startswith("/api/acceptance/"):
            self._handle_acceptance_get(url)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _handle_order_lookup(self, url) -> None:
        parts = [p for p in url.path.split("/") if p]
        if len(parts) < 3:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            order_number = int(parts[2])
        except ValueError:
            self._send_json({"error": "bad order number"},
                            HTTPStatus.BAD_REQUEST)
            return
        service = _acceptance_service()
        with _SERVICE_LOCK:
            report = service.registry.lookup(order_number)
            if report is None:
                self._send_json({"error": "unknown order"},
                                HTTPStatus.NOT_FOUND)
                return
            payload = report.as_dict()
        self._send_json(payload)

    def _handle_acceptance_get(self, url) -> None:
        parts = [p for p in url.path.split("/") if p]
        # /api/acceptance/<piano>/<view>
        if len(parts) < 4:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        piano_id, view = parts[2], parts[3]
        catalog = _acceptance_catalog()
        if piano_id not in catalog:
            self._send_json({"error": "unknown piano"},
                            HTTPStatus.NOT_FOUND)
            return
        data, _truth = catalog[piano_id]
        report = _open_report(piano_id)
        if view == "inspection":
            self._send_json(report.as_dict())
            return
        if view == "playback":
            self._send_json(build_playback(parse_tape(data), report))
            return
        if view == "tail":
            tape = parse_tape(data)
            query = self._parse_query(url.query)
            try:
                pedal_frame = int(query["pedal_frame"][0])
                channel = int(query.get("channel", ["0"])[0])
                key = int(query["key"][0])
                index = int(query.get("index", ["0"])[0])
                start = query.get("start")
                end = query.get("end")
                payload = render_tail_audio(
                    tape, pedal_frame, StringId(channel, key, index),
                    int(start[0]) if start else None,
                    int(end[0]) if end else None)
            except (KeyError, ValueError, IndexError):
                self._send_json({"error": "bad tail query"},
                                HTTPStatus.BAD_REQUEST)
                return
            self._send_json(payload)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        url = urlparse(self.path)
        if url.path.startswith("/api/acceptance/") \
                and url.path.endswith("/sign"):
            self._handle_sign(url)
            return
        if url.path != "/api/analyze":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 16 * 1024 * 1024:
            self._send_json({"error": "bad content length"},
                            HTTPStatus.BAD_REQUEST)
            return
        data = self.rfile.read(length)
        query = self._parse_query(url.query)
        try:
            chunk = query.get("chunk", ["0"])[0]
            sample_rate = int(query.get("sample_rate",
                                        [str(DEFAULT_SAMPLE_RATE)])[0])
            if chunk == "0":
                analysis = analyze_reference(data, sample_rate)
            else:
                sizes = tuple(int(part) for part in chunk.split(",") if part)
                analysis = analyze_stream(data, sizes, sample_rate)
        except (ValueError, IndexError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        self._send_json(analysis.as_dict())

    @staticmethod
    def _parse_query(query: str) -> dict[str, list[str]]:
        parsed: dict[str, list[str]] = {}
        for pair in query.split("&"):
            if not pair:
                continue
            key, _, value = pair.partition("=")
            parsed.setdefault(key, []).append(value)
        return parsed

    def _handle_sign(self, url) -> None:
        parts = [p for p in url.path.split("/") if p]
        if len(parts) < 4:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        piano_id = parts[2]
        catalog = _acceptance_catalog()
        if piano_id not in catalog:
            self._send_json({"error": "unknown piano"},
                            HTTPStatus.NOT_FOUND)
            return
        service = _acceptance_service()
        with _SERVICE_LOCK:
            report = _open_report(piano_id)
            try:
                certificate = service.sign(report)
            except NotSignable as exc:
                self._send_json(
                    {"error": str(exc), "order_number": report.order_number,
                     "blocked_reason": report.blocked_reason,
                     "anomalies": len(report.anomalies)},
                    HTTPStatus.CONFLICT)
                return
            payload = {
                "certificate": certificate.as_dict(),
                "order_number": report.order_number,
            }
        self._send_json(payload)


def create_server(host: str = "127.0.0.1",
                  port: int = 8000) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Pedal viewer web server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port)
    print(f"Serving pedal viewer at http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
