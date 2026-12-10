#!/usr/bin/env python3
"""Busbar protection console — stdlib-only HTTP server.

Serves the static web console and a JSON API.  Every numerical evaluation is
performed by the C++ solver library (libbusbar_solver.so) loaded through
solver_ffi; this process contains no PDE implementation.
"""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

WEB_DIR = Path(__file__).resolve().parent
ROOT_DIR = WEB_DIR.parent
sys.path.insert(0, str(WEB_DIR))

from solver_ffi import Solver, SolverError, load_library  # noqa: E402
from protect import (  # noqa: E402
    ProtectionState, ValidationError, GRIDS,
)

STATIC_DIR = WEB_DIR / "static"
MAX_BODY = 1 << 20

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def build_app():
    lib = load_library()
    solver = Solver(lib)
    state = ProtectionState(solver=solver)
    return solver, state


class Handler(BaseHTTPRequestHandler):
    server_version = "BusbarProtect/1.0"
    solver: Solver | None = None
    state: ProtectionState | None = None

    def log_message(self, fmt, *args):  # concise access log
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------- helpers ----------
    def _send_json(self, obj: dict, status: int = 200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body: bytes, ctype: str, status: int = 200,
                    cache: str = "no-cache"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValidationError("request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValidationError(f"invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValidationError("JSON body must be an object")
        return data

    def _serve_static(self, rel: str):
        if rel in ("", "/"):
            rel = "index.html"
        # Prevent path traversal.
        target = (STATIC_DIR / rel).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self._send_json({"error": "forbidden"}, 403)
            return
        if not target.is_file():
            self._send_json({"error": "not found", "path": rel}, 404)
            return
        ctype = CONTENT_TYPES.get(target.suffix, "application/octet-stream")
        cache = "public, max-age=300" if target.suffix in (".js", ".css") else "no-cache"
        self._send_bytes(target.read_bytes(), ctype, cache=cache)

    # ---------- routing ----------
    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/api/health":
                self._send_json({
                    "ok": True,
                    "service": "busbar-protect",
                    "version": self.solver.version(),
                    "library": self.solver.path,
                    "state_file": str(self.state.path),
                    "grids": list(GRIDS),
                })
                return
            if path == "/api/state":
                self._send_json({"ok": True, **self.state.snapshot()})
                return
            if path == "/api/solve":
                q = parse_qs(parsed.query)
                slots = [int(x) for x in q.get("slots", ["0"])[0].split(",")] if q.get("slots") else [0] * 8
                drives = []
                if q.get("omega"):
                    ws = q["omega"][0].split(",")
                    Is = q.get("I", ["1"])[0].split(",")
                    drives = [(float(w), float(i)) for w, i in zip(ws, Is)]
                grids = [int(q["grid"][0])] if q.get("grid") else list(GRIDS)
                results = {}
                for g in grids:
                    r = self.solver.solve(g, slots, drives)
                    results[str(g)] = {"grid": g, "p_total": r.p_total,
                                       "b_point": r.b_point}
                self._send_json({"ok": True, "results": results})
                return
            if path.startswith("/api/"):
                self._send_json({"error": "unknown api route", "path": path}, 404)
                return
            rel = path.lstrip("/")
            self._serve_static(rel)
        except ValidationError as e:
            self._send_json({"ok": False, "error": str(e)}, 400)
        except SolverError as e:
            self._send_json({"ok": False, "error": f"solver: {e}"}, 500)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"server error: {e}"}, 500)

    def do_POST(self):
        try:
            path = urlparse(self.path).path
            data = self._read_json()
            if path == "/api/close":
                out = self.state.close_feeder(data.get("omega"), data.get("I"))
                self._send_json({"ok": True, **out}, 200 if out.get("accepted") else 200)
                return
            if path == "/api/open":
                out = self.state.open_feeder(data.get("id"))
                self._send_json({"ok": True, **out})
                return
            if path == "/api/reset":
                out = self.state.reset()
                self._send_json({"ok": True, **out})
                return
            if path == "/api/solve":
                slots = data.get("slots", [0] * 8)
                drives = [(float(d["omega"]), float(d.get("I", d.get("current", 1))))
                          for d in data.get("drives", [])]
                grids = data.get("grids", list(GRIDS))
                results = {}
                for g in grids:
                    r = self.solver.solve(int(g), slots, drives)
                    results[str(g)] = {
                        "grid": r.grid, "p_total": r.p_total, "b_point": r.b_point,
                        "per": [{"omega": f.omega, "I": f.current, "P": f.power,
                                 "u_re": f.u_re, "u_im": f.u_im, "u_abs": f.u_abs}
                                for f in r.per],
                    }
                self._send_json({"ok": True, "results": results})
                return
            self._send_json({"ok": False, "error": "unknown api route"}, 404)
        except ValidationError as e:
            self._send_json({"ok": False, "error": str(e)}, 400)
        except SolverError as e:
            self._send_json({"ok": False, "error": f"solver: {e}"}, 500)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"server error: {e}"}, 500)

    def do_PUT(self):
        try:
            path = urlparse(self.path).path
            data = self._read_json()
            if path == "/api/slots":
                out = self.state.set_slots(data.get("slots"))
                self._send_json({"ok": True, **out})
                return
            if path == "/api/limits":
                out = self.state.set_limits(data.get("p_limit"), data.get("b_limit"))
                self._send_json({"ok": True, **out})
                return
            self._send_json({"ok": False, "error": "unknown api route"}, 404)
        except ValidationError as e:
            self._send_json({"ok": False, "error": str(e)}, 400)
        except SolverError as e:
            self._send_json({"ok": False, "error": f"solver: {e}"}, 500)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"server error: {e}"}, 500)


def create_server(host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    solver, state = build_app()
    Handler.solver = solver
    Handler.state = state
    host = host or os.environ.get("BUSBAR_HOST", "0.0.0.0")
    port = port if port is not None else int(os.environ.get("BUSBAR_PORT", "8080"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.busbar_solver = solver  # type: ignore[attr-defined]
    httpd.busbar_state = state    # type: ignore[attr-defined]
    return httpd


def main():
    httpd = create_server()
    host, port = httpd.server_address[:2]
    print(f"busbar-protect console listening on http://{host}:{port}", flush=True)
    print(f"  solver library: {httpd.busbar_solver.path} "
          f"(v{httpd.busbar_solver.version()})", flush=True)
    print(f"  state file: {httpd.busbar_state.path}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
