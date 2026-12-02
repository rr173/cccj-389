"""HTTP interface: calibration, preview, confirmation, validation, corrections.

Endpoints (all bodies are JSON; numbers must be integers or 'p/q' strings):

  POST   /calibrate                       create a session from a problem
  GET    /sessions/{id}/preview           current lexicographically best plan
  POST   /sessions/{id}/confirm           confirm and publish the layout
  GET    /sessions/{id}/layout            read the published layout
  GET    /sessions/{id}/verify            full reproducible rational report
  POST   /sessions/{id}/validations       on-site validation of one machine
  GET    /sessions/{id}/validations       list validation records
  DELETE /sessions/{id}/validations/{mid} release one validation
  POST   /sessions/{id}/corrections       correction observation (patch)
  GET    /sessions/{id}/history           append-only version history
  GET    /health                          liveness probe

Concurrent corrections are serialized per session and may use
``If-Match: <version>`` for optimistic version checks.
"""
from __future__ import annotations

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .rational import RationalError, parse_json, to_jsonable
from .session import (
    ApiError,
    SessionStore,
    confirm_layout,
    correct_session,
    history_body,
    list_validations,
    preview_body,
    published_body,
    revoke_validation,
    validate_machine,
    verify_body,
)

STORE = SessionStore()


class Handler(BaseHTTPRequestHandler):
    server_version = "PlanetariumStitch/1.0"

    # ---- helpers ---------------------------------------------------------
    def _send(self, status: int, payload: Any) -> None:
        data = json.dumps(to_jsonable(payload), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self, allow_empty: bool = False) -> Any:
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            if allow_empty:
                return None
            raise ApiError(400, "empty_body", "request body must be JSON")
        raw = self.rfile.read(length)
        try:
            return parse_json(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, RationalError) as exc:
            raise ApiError(400, "invalid_json", f"cannot parse JSON: {exc}")

    def _if_match(self) -> str | None:
        value = self.headers.get("If-Match")
        return value if value is None or value == "*" else value

    def log_message(self, fmt: str, *args) -> None:  # quieter logs
        return

    # ---- routing ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        try:
            path = self.path.split("?", 1)[0]
            if path == "/health":
                return self._send(200, {"status": "ok", "service": "planetarium"})
            match = re.fullmatch(r"/sessions/([^/]+)/preview", path)
            if match:
                session = STORE.get(match.group(1))
                return self._send(200, preview_body(session.current))
            match = re.fullmatch(r"/sessions/([^/]+)/layout", path)
            if match:
                session = STORE.get(match.group(1))
                return self._send(200, published_body(session))
            match = re.fullmatch(r"/sessions/([^/]+)/verify", path)
            if match:
                session = STORE.get(match.group(1))
                return self._send(200, verify_body(session))
            match = re.fullmatch(r"/sessions/([^/]+)/validations", path)
            if match:
                session = STORE.get(match.group(1))
                return self._send(200, list_validations(session))
            match = re.fullmatch(r"/sessions/([^/]+)/history", path)
            if match:
                session = STORE.get(match.group(1))
                return self._send(200, history_body(session))
            raise ApiError(404, "route_not_found", f"no route for GET {path}")
        except ApiError as exc:
            return self._send(exc.status, exc.body())

    def do_POST(self) -> None:  # noqa: N802
        try:
            path = self.path.split("?", 1)[0]
            body = self._read_json(allow_empty=True)
            if path == "/calibrate":
                if not isinstance(body, dict):
                    raise ApiError(400, "invalid_body",
                                   "calibration payload must be an object")
                try:
                    session_id, snapshot = STORE.create(body)
                except RationalError as exc:
                    raise ApiError(400, "invalid_problem", str(exc))
                response = {"session_id": session_id, **preview_body(snapshot)}
                status = 200 if snapshot.result.feasible else 422
                return self._send(status, response)
            match = re.fullmatch(r"/sessions/([^/]+)/confirm", path)
            if match:
                session = STORE.get(match.group(1))
                snapshot = confirm_layout(session, self._if_match())
                return self._send(200, {
                    "version": snapshot.version,
                    "published": True,
                    "layout_fingerprint": published_body(session)["layout_fingerprint"],
                })
            match = re.fullmatch(r"/sessions/([^/]+)/validations", path)
            if match:
                session = STORE.get(match.group(1))
                if not isinstance(body, dict) or "machine_id" not in body:
                    raise ApiError(400, "invalid_body",
                                   "validation body requires 'machine_id'")
                result = validate_machine(
                    session, str(body["machine_id"]), self._if_match()
                )
                return self._send(200, result)
            match = re.fullmatch(r"/sessions/([^/]+)/corrections", path)
            if match:
                session = STORE.get(match.group(1))
                if not isinstance(body, dict):
                    raise ApiError(400, "invalid_body",
                                   "correction body must be a patch object")
                result = correct_session(session, body, self._if_match())
                result["session_id"] = match.group(1)
                return self._send(200, result)
            raise ApiError(404, "route_not_found", f"no route for POST {path}")
        except ApiError as exc:
            return self._send(exc.status, exc.body())

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            path = self.path.split("?", 1)[0]
            match = re.fullmatch(
                r"/sessions/([^/]+)/validations/([^/]+)", path
            )
            if match:
                session = STORE.get(match.group(1))
                result = revoke_validation(
                    session, match.group(2), self._if_match()
                )
                return self._send(200, result)
            raise ApiError(404, "route_not_found", f"no route for DELETE {path}")
        except ApiError as exc:
            return self._send(exc.status, exc.body())


def build_server(host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Planetarium stitching HTTP service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args(argv)
    server = build_server(args.host, args.port)
    print(f"planetarium stitching service listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
