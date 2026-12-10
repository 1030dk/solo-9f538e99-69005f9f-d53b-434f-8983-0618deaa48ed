#!/usr/bin/env python3
"""Protection-console domain logic: slot/limit configuration, feeder
close/open, same-frequency current merging, fine-grid interlock and
reverse-closing-order auto tripping, plus JSON persistence across restarts.

The numerical evaluation is delegated to the C++ solver via solver_ffi.Solver.
"""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable

GRID_COARSE = 32
GRID_FINE = 64
GRIDS = (GRID_COARSE, GRID_FINE)

DEFAULT_P_LIMIT = 0.16
DEFAULT_B_LIMIT = 0.65
MAX_FEEDERS = 8
SIGMA = 40.0  # board conductivity (documented for the UI)


class ValidationError(ValueError):
    """Raised for illegal user input; the caller maps this to HTTP 400."""


def _finite_number(v: Any, name: str) -> float:
    if isinstance(v, bool):
        raise ValidationError(f"{name} must be a number, not boolean")
    if isinstance(v, (int, float)):
        f = float(v)
    elif isinstance(v, str):
        try:
            f = float(v)
        except ValueError as exc:
            raise ValidationError(f"{name} must be a number") from exc
    else:
        raise ValidationError(f"{name} must be a number")
    if not math_isfinite(f):
        raise ValidationError(f"{name} must be finite")
    return f


def math_isfinite(x: float) -> bool:
    return x == x and x not in (float("inf"), float("-inf"))


def validate_omega(w: Any) -> float:
    wf = _finite_number(w, "omega")
    if not (0.0 < wf <= 50.0):
        raise ValidationError("omega must satisfy 0 < omega <= 50")
    return wf


def validate_current(i: Any) -> float:
    iv = _finite_number(i, "I")
    if iv <= 0.0:
        raise ValidationError("current I must be > 0")
    return iv


def validate_limit(v: Any, name: str) -> float:
    f = _finite_number(v, name)
    if f <= 0.0:
        raise ValidationError(f"{name} must be a positive limit")
    return f


def validate_slots(v: Any) -> list[bool]:
    if not isinstance(v, (list, tuple)) or len(v) != 8:
        raise ValidationError("slots must be an array of exactly 8 values")
    out: list[bool] = []
    for k, s in enumerate(v):
        if isinstance(s, bool):
            out.append(s)
        elif isinstance(s, (int, float)) and not isinstance(s, bool) and float(s) in (0.0, 1.0):
            out.append(bool(int(s)))
        else:
            raise ValidationError(f"slots[{k}] must be 0 or 1")
    return out


@dataclass
class Feeder:
    id: int
    omega: float
    I: float
    seq: int  # closing sequence number (monotonic; defines reverse trip order)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "omega": self.omega, "I": self.I, "seq": self.seq}


class ProtectionState:
    """Thread-safe persisted console state."""

    def __init__(self, state_path: str | Path | None = None,
                 solver: Any | None = None,
                 clock: Callable[[], float] = time.time):
        if state_path is None:
            env_path = os.environ.get("BUSBAR_STATE_FILE")
            if env_path:
                state_path = Path(env_path)
            else:
                data_dir = Path(os.environ.get("BUSBAR_DATA_DIR",
                                               Path(__file__).resolve().parent.parent / "data"))
                state_path = data_dir / "state.json"
        self.path = Path(state_path)
        self._lock = threading.RLock()
        self._clock = clock
        self.solver = solver
        self.slots: list[bool] = [False] * 8
        self.p_limit = DEFAULT_P_LIMIT
        self.b_limit = DEFAULT_B_LIMIT
        self.feeders: list[Feeder] = []          # currently closed, in closing order
        self.next_id = 1
        self.next_seq = 1
        self.events: list[dict[str, Any]] = []
        self.load()

    # ---------------- persistence ----------------
    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # Corrupt state must not brick the console; start from defaults
            # but keep a marker event.
            self._add_event("state_corrupt", {"path": str(self.path)})
            return
        with self._lock:
            self.slots = validate_slots(raw.get("slots", [False] * 8))
            self.p_limit = validate_limit(raw.get("p_limit", DEFAULT_P_LIMIT), "p_limit")
            self.b_limit = validate_limit(raw.get("b_limit", DEFAULT_B_LIMIT), "b_limit")
            self.feeders = []
            for fd in raw.get("feeders", []):
                self.feeders.append(Feeder(
                    id=int(fd["id"]), omega=float(fd["omega"]),
                    I=float(fd["I"]), seq=int(fd.get("seq", fd["id"]))))
            self.next_id = int(raw.get("next_id", max((f.id for f in self.feeders), default=0) + 1))
            self.next_seq = int(raw.get("next_seq", max((f.seq for f in self.feeders), default=0) + 1))
            self.events = list(raw.get("events", []))[-200:]

    def save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "saved_at": self._clock(),
            "slots": [int(s) for s in self.slots],
            "p_limit": self.p_limit,
            "b_limit": self.b_limit,
            "feeders": [f.to_dict() for f in self.feeders],
            "next_id": self.next_id,
            "next_seq": self.next_seq,
            "events": self.events[-200:],
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _add_event(self, kind: str, detail: dict[str, Any]) -> None:
        self.events.append({"t": self._clock(), "kind": kind, **detail})
        self.events = self.events[-200:]

    # ---------------- numerical evaluation ----------------
    def merged_drives(self, feeders: list[Feeder] | None = None,
                      extra: Feeder | None = None) -> list[tuple[float, float]]:
        """Sum currents of same-frequency closed feeders -> distinct drives."""
        fl = list(self.feeders if feeders is None else feeders)
        if extra is not None:
            fl = fl + [extra]
        order: list[float] = []
        sums: dict[float, float] = {}
        for f in fl:
            if f.omega not in sums:
                sums[f.omega] = 0.0
                order.append(f.omega)
            sums[f.omega] += f.I
        return [(w, sums[w]) for w in order]

    def evaluate(self, slots: list[bool] | None = None,
                 feeders: list[Feeder] | None = None) -> dict[int, dict[str, Any]]:
        if self.solver is None:
            raise RuntimeError("solver not configured")
        sl = self.slots if slots is None else slots
        drives = self.merged_drives(feeders)
        out: dict[int, dict[str, Any]] = {}
        for g in GRIDS:
            r = self.solver.solve(g, [int(s) for s in sl], drives)
            out[g] = {
                "grid": g,
                "p_total": r.p_total,
                "b_point": r.b_point,
                "per": [
                    {"omega": fr.omega, "I": fr.current, "P": fr.power,
                     "u_re": fr.u_re, "u_im": fr.u_im, "u_abs": fr.u_abs}
                    for fr in r.per
                ],
            }
        return out

    @staticmethod
    def violations(metrics_fine: dict[str, Any], p_limit: float, b_limit: float) -> dict[str, Any]:
        """Return the exceeded limits on the fine grid (empty == compliant)."""
        v: dict[str, Any] = {}
        if metrics_fine["p_total"] > p_limit:
            v["heat"] = {"value": metrics_fine["p_total"], "limit": p_limit}
        if metrics_fine["b_point"] > b_limit:
            v["field"] = {"value": metrics_fine["b_point"], "limit": b_limit}
        return v

    # ---------------- actions ----------------
    def snapshot(self, metrics: dict[int, dict[str, Any]] | None = None) -> dict[str, Any]:
        with self._lock:
            if metrics is None:
                metrics = self.evaluate()
            return {
                "slots": [int(s) for s in self.slots],
                "installed": [k for k, s in enumerate(self.slots) if s],
                "p_limit": self.p_limit,
                "b_limit": self.b_limit,
                "max_feeders": MAX_FEEDERS,
                "feeders": [f.to_dict() for f in self.feeders],
                "events": list(reversed(self.events[-50:])),
                "metrics": {str(g): m for g, m in metrics.items()},
                "fine_grid": GRID_FINE,
                "solver": "libbusbar_solver",
            }

    def close_feeder(self, omega_in: Any, i_in: Any) -> dict[str, Any]:
        omega = validate_omega(omega_in)
        current = validate_current(i_in)
        with self._lock:
            if len(self.feeders) >= MAX_FEEDERS:
                raise ValidationError(f"at most {MAX_FEEDERS} feeders can be closed")
            candidate = Feeder(id=self.next_id, omega=omega, I=current, seq=self.next_seq)
            projected = self.evaluate(feeders=self.feeders + [candidate])
            fine = projected[GRID_FINE]
            v = self.violations(fine, self.p_limit, self.b_limit)
            if v:
                self._add_event("close_rejected", {
                    "feeder": candidate.to_dict(),
                    "violations": v,
                    "metrics_fine": {"p_total": fine["p_total"], "b_point": fine["b_point"]},
                })
                self.save_locked()
                return {
                    "accepted": False,
                    "reason": "over_limit",
                    "violations": v,
                    "attempted": candidate.to_dict(),
                    "metrics": {str(g): m for g, m in projected.items()},
                    "state": self.snapshot(metrics=self.evaluate()),
                }
            # Accept: assign id/seq and append in closing order.
            self.next_id += 1
            self.next_seq += 1
            self.feeders.append(candidate)
            self._add_event("close", {"feeder": candidate.to_dict(),
                                      "metrics_fine": {"p_total": fine["p_total"],
                                                       "b_point": fine["b_point"]}})
            self.save_locked()
            metrics = self.evaluate()
            return {
                "accepted": True,
                "feeder": candidate.to_dict(),
                "metrics": {str(g): m for g, m in metrics.items()},
                "state": self.snapshot(metrics=metrics),
            }

    def open_feeder(self, feeder_id: Any) -> dict[str, Any]:
        try:
            fid = int(feeder_id)
        except (TypeError, ValueError) as exc:
            raise ValidationError("feeder id must be an integer") from exc
        with self._lock:
            for idx, f in enumerate(self.feeders):
                if f.id == fid:
                    removed = self.feeders.pop(idx)
                    self._add_event("manual_open", {"feeder": removed.to_dict()})
                    self.save_locked()
                    metrics = self.evaluate()
                    return {"opened": removed.to_dict(),
                            "metrics": {str(g): m for g, m in metrics.items()},
                            "state": self.snapshot(metrics=metrics)}
            raise ValidationError(f"no closed feeder with id {fid}")

    def set_slots(self, slots_in: Any) -> dict[str, Any]:
        slots = validate_slots(slots_in)
        with self._lock:
            old = [int(s) for s in self.slots]
            self.slots = slots
            self._add_event("slots_changed", {"from": old, "to": [int(s) for s in slots]})
            self.save_locked()
            tripped = self._enforce_limits(reason="slots_changed")
            metrics = self.evaluate()
            return {"slots": [int(s) for s in slots], "tripped": tripped,
                    "metrics": {str(g): m for g, m in metrics.items()},
                    "state": self.snapshot(metrics=metrics)}

    def set_limits(self, p_in: Any, b_in: Any) -> dict[str, Any]:
        p_limit = validate_limit(p_in, "p_limit")
        b_limit = validate_limit(b_in, "b_limit")
        with self._lock:
            old = {"p_limit": self.p_limit, "b_limit": self.b_limit}
            self.p_limit = p_limit
            self.b_limit = b_limit
            self._add_event("limits_changed", {"from": old,
                                               "to": {"p_limit": p_limit, "b_limit": b_limit}})
            self.save_locked()
            tripped = self._enforce_limits(reason="limits_changed")
            metrics = self.evaluate()
            return {"limits": {"p_limit": p_limit, "b_limit": b_limit}, "tripped": tripped,
                    "metrics": {str(g): m for g, m in metrics.items()},
                    "state": self.snapshot(metrics=metrics)}

    def _enforce_limits(self, reason: str) -> list[dict[str, Any]]:
        """Trip the most-recently-closed feeder repeatedly (reverse closing
        order) until the fine-grid result is within both limits."""
        tripped: list[dict[str, Any]] = []
        while self.feeders:
            metrics = self.evaluate()
            fine = metrics[GRID_FINE]
            v = self.violations(fine, self.p_limit, self.b_limit)
            if not v:
                break
            victim = self.feeders.pop()  # reverse closing order
            self._add_event("auto_trip", {
                "reason": reason,
                "feeder": victim.to_dict(),
                "violations": v,
                "metrics_before": {"p_total": fine["p_total"], "b_point": fine["b_point"]},
            })
            tripped.append({"feeder": victim.to_dict(), "violations": v,
                            "metrics_before": {"p_total": fine["p_total"], "b_point": fine["b_point"]}})
            self.save_locked()
        if not self.feeders:
            metrics = self.evaluate()
            v = self.violations(metrics[GRID_FINE], self.p_limit, self.b_limit)
            if v:
                self._add_event("protection_exhausted", {"violations": v})
                self.save_locked()
        return tripped

    def reset(self) -> dict[str, Any]:
        with self._lock:
            self.slots = [False] * 8
            self.p_limit = DEFAULT_P_LIMIT
            self.b_limit = DEFAULT_B_LIMIT
            self.feeders = []
            self.next_id = 1
            self.next_seq = 1
            self._add_event("reset", {})
            self.save_locked()
            metrics = self.evaluate()
            return {"metrics": {str(g): m for g, m in metrics.items()},
                    "state": self.snapshot(metrics=metrics)}
