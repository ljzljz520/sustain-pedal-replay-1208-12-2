"""Browser viewer and JSON API, stdlib only."""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .engine import DEFAULT_SAMPLE_RATE
from .material import build_rehearsal
from .pipeline import analyze_reference, analyze_stream

_STATIC = Path(__file__).parent / "static"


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
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        url = urlparse(self.path)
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
