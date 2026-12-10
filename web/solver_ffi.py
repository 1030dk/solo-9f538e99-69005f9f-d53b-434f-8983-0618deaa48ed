#!/usr/bin/env python3
"""ctypes binding to the C++ busbar solver library (libbusbar_solver).

The web protection console and the self-check script call the *same* C++
solver through this module; no Python re-implementation of the PDE is used
in the delivered product.
"""
from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parent.parent


class SolverError(RuntimeError):
    pass


def _candidate_libs() -> list[Path]:
    env = os.environ.get("BUSBAR_LIB")
    cands = []
    if env:
        cands.append(Path(env))
    cands.extend([
        ROOT / "build" / "libbusbar_solver.so",
        ROOT / "build" / "libbusbar_solver_shared.so",
        Path("/usr/local/lib/libbusbar_solver.so"),
        Path("/usr/lib/libbusbar_solver.so"),
        Path("/app/build/libbusbar_solver.so"),
    ])
    return cands


def load_library() -> ctypes.CDLL:
    last = None
    for path in _candidate_libs():
        try:
            lib = ctypes.CDLL(str(path))
            _configure(lib)
            lib._busbar_path = str(path)  # type: ignore[attr-defined]
            return lib
        except OSError as exc:  # pragma: no cover - path probing
            last = exc
    # Last resort: let the dynamic loader search its cache / LD_LIBRARY_PATH.
    try:
        lib = ctypes.CDLL("libbusbar_solver.so")
        _configure(lib)
        lib._busbar_path = "libbusbar_solver.so"  # type: ignore[attr-defined]
        return lib
    except OSError as exc:
        raise SolverError(
            "cannot load libbusbar_solver.so; build it with `make` "
            f"(searched {[str(p) for p in _candidate_libs()]}): {exc}; last={last}"
        ) from exc


def _configure(lib: ctypes.CDLL) -> None:
    lib.busbar_version.restype = ctypes.c_char_p
    lib.busbar_last_error.restype = ctypes.c_char_p
    lib.busbar_solve.argtypes = [
        ctypes.c_int,                      # grid
        ctypes.POINTER(ctypes.c_int),     # slots[8]
        ctypes.c_int,                      # freq_count
        ctypes.POINTER(ctypes.c_double),   # omega
        ctypes.POINTER(ctypes.c_double),   # current
        ctypes.POINTER(ctypes.c_double),   # p_total
        ctypes.POINTER(ctypes.c_double),   # b_point
        ctypes.POINTER(ctypes.c_double),   # p_per
        ctypes.POINTER(ctypes.c_double),   # u_re
        ctypes.POINTER(ctypes.c_double),   # u_im
    ]
    lib.busbar_solve.restype = ctypes.c_int
    lib.busbar_solve_field.argtypes = [
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
        ctypes.POINTER(ctypes.c_double),
    ]
    lib.busbar_solve_field.restype = ctypes.c_int


@dataclass
class FreqResult:
    omega: float
    current: float
    power: float
    u_re: float
    u_im: float

    @property
    def u_abs(self) -> float:
        return (self.u_re ** 2 + self.u_im ** 2) ** 0.5


@dataclass
class GridResult:
    grid: int
    p_total: float
    b_point: float
    per: list[FreqResult]


class Solver:
    """Thin, thread-safe-ish wrapper around the C ABI (calls are stateless)."""

    def __init__(self, lib: ctypes.CDLL | None = None):
        self.lib = lib if lib is not None else load_library()

    @property
    def path(self) -> str:
        return getattr(self.lib, "_busbar_path", "?")

    def version(self) -> str:
        return self.lib.busbar_version().decode("utf-8")

    def _error(self) -> str:
        raw = self.lib.busbar_last_error()
        return raw.decode("utf-8", "replace") if raw else "unknown solver error"

    def solve(self, grid: int, slots: Sequence[int],
              drives: Sequence[tuple[float, float]]) -> GridResult:
        """drives: distinct (omega, summed I) pairs."""
        if len(slots) != 8:
            raise SolverError("slots must have exactly 8 entries")
        nf = len(drives)
        if nf == 0:
            # No energised frequencies: zero heat and zero field.  The C++
            # library requires >=1 drive, so short-circuit here.
            return GridResult(grid=grid, p_total=0.0, b_point=0.0, per=[])
        slot_arr = (ctypes.c_int * 8)(*[1 if int(s) else 0 for s in slots])
        om_arr = (ctypes.c_double * nf)(*[float(w) for w, _ in drives])
        cur_arr = (ctypes.c_double * nf)(*[float(i) for _, i in drives])
        p_total = ctypes.c_double(0.0)
        b_point = ctypes.c_double(0.0)
        p_per = (ctypes.c_double * nf)()
        u_re = (ctypes.c_double * nf)()
        u_im = (ctypes.c_double * nf)()
        rc = self.lib.busbar_solve(
            int(grid), slot_arr, nf, om_arr, cur_arr,
            ctypes.byref(p_total), ctypes.byref(b_point),
            p_per, u_re, u_im,
        )
        if rc != 0:
            raise SolverError(f"busbar_solve returned {rc}: {self._error()}")
        per = [
            FreqResult(
                omega=float(drives[i][0]),
                current=float(drives[i][1]),
                power=float(p_per[i]),
                u_re=float(u_re[i]),
                u_im=float(u_im[i]),
            )
            for i in range(nf)
        ]
        return GridResult(int(grid), float(p_total.value), float(b_point.value), per)

    def solve_both(self, slots: Sequence[int],
                   drives: Sequence[tuple[float, float]],
                   grids: Sequence[int] = (32, 64)) -> dict[int, GridResult]:
        return {g: self.solve(g, slots, drives) for g in grids}
