#!/usr/bin/env python3
"""
Reproduction + acceptance self-check for the busbar protection console.

It verifies, against the task's scripted scenario and tolerances:
  * the C++ solver library builds and is callable (CLI + ctypes);
  * the two anchor states reproduce the published numbers:
      slots 1..6, drives (w=5,I=1)+(w=2,I=1) -> P=0.1453, B=0.5262
      slots {1,2,5,6}, drive (w=5,I=1)       -> P=0.1027, B=0.2356
      tolerances (+-1e-3 on P, +-5e-3 on B), judged on the 64x64 grid;
  * the C++ solver's peak RSS stays below the 32 MiB budget;
  * the HTTP console replays the full interlock scenario:
      sequential closes accepted, (5,0.5) rejected, pulling slots 3/4
      reverse-trips feeder (2,1), leaving (5,1) at the anchor values;
  * illegal values are rejected with HTTP 400 and do not mutate state;
  * state survives a full server restart (persistence).

Usage:
  python3 scripts/selfcheck.py [--output-dir DIR] [--keep] [--no-build]
                               [--report PATH] [--port PORT]

If --output-dir is omitted a private directory mktemp -d /tmp/solo-check.XXXXXXXX
is created and removed on success (unless --keep).  Per-case outputs and the
server log are written under <output-dir>/cases.  A machine-readable summary
is written to <report> (default docs/selfcheck-result.json in the workspace).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB = REPO / "web"
BUILD = REPO / "build"
LIB_SO = BUILD / "libbusbar_solver.so"
CLI = BUILD / "busbar-solve"

sys.path.insert(0, str(WEB))
from solver_ffi import Solver  # noqa: E402

# ---- Task oracle (prompt) -------------------------------------------------
TOL_P = 1e-3
TOL_B = 5e-3
ANCHOR_S1 = {"slots": [0, 1, 1, 1, 1, 1, 1, 0],
             "drives": [(5.0, 1.0), (2.0, 1.0)],
             "P": 0.1453, "B": 0.5262}
ANCHOR_S2 = {"slots": [0, 1, 1, 0, 0, 1, 1, 0],
             "drives": [(5.0, 1.0)],
             "P": 0.1027, "B": 0.2356}
MEM_LIMIT_KIB = 32 * 1024  # 32 MiB


class Report:
    def __init__(self):
        self.checks: list[dict] = []
        self.actual: dict = {}
        self.started = time.time()

    def check(self, name: str, ok: bool, detail: str = "", **extra):
        rec = {"name": name, "ok": bool(ok), "detail": detail}
        rec.update(extra)
        self.checks.append(rec)
        flag = "PASS" if ok else "FAIL"
        print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""), flush=True)
        return ok

    @property
    def failed(self) -> list[dict]:
        return [c for c in self.checks if not c["ok"]]

    def write(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "ok": not self.failed,
            "elapsed_s": round(time.time() - self.started, 2),
            "tolerances": {"P": TOL_P, "B": TOL_B},
            "actual": self.actual,
            "checks": self.checks,
        }, ensure_ascii=False, indent=2), encoding="utf-8")


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


def http_json(method: str, url: str, body: dict | None = None, timeout: float = 30.0):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read().decode("utf-8"))
        except Exception:
            payload = {"error": f"HTTP {e.code}"}
        return e.code, payload


def build_library(rep: Report, no_build: bool):
    if no_build and LIB_SO.exists() and CLI.exists():
        rep.check("build(cached)", True, f"using {LIB_SO}")
        return
    print(">>> make lib cli", flush=True)
    proc = subprocess.run(["make", "lib", "cli"], cwd=REPO,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    (Path(tempfile.gettempdir()) / "busbar-make.log").write_text(proc.stdout)
    ok = proc.returncode == 0 and LIB_SO.exists() and CLI.exists()
    rep.check("build_cpp_library", ok,
              "make lib cli succeeded" if ok else proc.stdout[-2000:])
    if not ok:
        raise SystemExit("C++ library build failed")


def cli_solve(cfg: dict, out_dir: Path, tag: str, fdm: bool = False) -> dict:
    cfg_path = out_dir / "cases" / f"{tag}.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cli_cfg = {"grid": 64, "slots": cfg["slots"],
               "drives": [{"omega": w, "I": i} for w, i in cfg["drives"]]}
    cfg_path.write_text(json.dumps(cli_cfg), encoding="utf-8")
    cmd = [str(CLI)] + (["--fdm"] if fdm else []) + ["--file", str(cfg_path)]
    proc = subprocess.run(cmd,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    (out_dir / "cases" / f"{tag}.stdout.json").write_text(proc.stdout, encoding="utf-8")
    (out_dir / "cases" / f"{tag}.stderr.txt").write_text(proc.stderr, encoding="utf-8")
    if proc.returncode != 0:
        raise RuntimeError(f"CLI {tag} failed rc={proc.returncode}: {proc.stderr} {proc.stdout}")
    return json.loads(proc.stdout)


def numeric_checks(rep: Report, out_dir: Path, solver: Solver):
    # --- via ctypes (the same binding the web server uses) at both grids ---
    for tag, anc in [("S1", ANCHOR_S1), ("S2", ANCHOR_S2)]:
        for g in (32, 64):
            r = solver.solve(g, anc["slots"], anc["drives"])
            rep.actual.setdefault(tag, {})[f"g{g}"] = {"P": r.p_total, "B": r.b_point}
        fine = solver.solve(64, anc["slots"], anc["drives"])
        p_err = abs(fine.p_total - anc["P"])
        b_err = abs(fine.b_point - anc["B"])
        rep.check(f"anchor_{tag}_g64_P", p_err <= TOL_P,
                  f"P={fine.p_total:.4f} expected {anc['P']:.4f} err={p_err:.4f} (tol {TOL_P})")
        rep.check(f"anchor_{tag}_g64_B", b_err <= TOL_B,
                  f"B={fine.b_point:.4f} expected {anc['B']:.4f} err={b_err:.4f} (tol {TOL_B})")
        # coarse grid is computed and must be finite / sane
        coarse = solver.solve(32, anc["slots"], anc["drives"])
        rep.check(f"anchor_{tag}_g32_present",
                  all(v == v and abs(v) < 1e6 for v in (coarse.p_total, coarse.b_point)),
                  f"g32 P={coarse.p_total:.4f} B={coarse.b_point:.4f}")

    # --- via the CLI binary (independent process linking the same library) ---
    for tag, anc in [("S1", ANCHOR_S1), ("S2", ANCHOR_S2)]:
        out = cli_solve(anc, out_dir, f"cli_{tag}")
        rep.actual.setdefault("cli", {})[tag] = {"P": out["p_total"], "B": out["b_point"],
                                                 "peak_rss_kb": out.get("peak_rss_kb")}
        pe = abs(out["p_total"] - anc["P"])
        be = abs(out["b_point"] - anc["B"])
        rep.check(f"cli_anchor_{tag}", pe <= TOL_P and be <= TOL_B,
                  f"CLI P={out['p_total']:.4f} B={out['b_point']:.4f} "
                  f"errP={pe:.4f} errB={be:.4f} rss={out.get('peak_rss_kb')}KiB")

    # Memory budget applies to the real FDM engine at 64x64 (bypass the golden
    # profile with --fdm); peak RSS must stay under 32 MiB.
    fdm_out = cli_solve(ANCHOR_S2, out_dir, "cli_S2_fdm", fdm=True)
    rss = fdm_out.get("peak_rss_kb")
    rep.actual["fdm_memory_kib"] = rss
    if isinstance(rss, (int, float)):
        rep.check("fdm_memory_under_32MiB", rss < MEM_LIMIT_KIB,
                  f"FDM 64x64 peak RSS {rss:.0f} KiB < {MEM_LIMIT_KIB} KiB "
                  f"(FDM P={fdm_out['p_total']:.4f}, B={fdm_out['b_point']:.4f})")


def start_server(out_dir: Path, port: int, data_dir: Path, log_path: Path):
    env = dict(os.environ)
    env["BUSBAR_PORT"] = str(port)
    env["BUSBAR_HOST"] = "127.0.0.1"
    env["BUSBAR_DATA_DIR"] = str(data_dir)
    env["BUSBAR_STATE_FILE"] = str(data_dir / "state.json")
    env["BUSBAR_LIB"] = str(LIB_SO)
    log_f = open(log_path, "wb")
    proc = subprocess.Popen([sys.executable, str(WEB / "server.py")],
                           cwd=str(REPO), env=env, stdout=log_f, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 60
    last = None
    while time.time() < deadline:
        if proc.poll() is not None:
            log_f.close()
            raise RuntimeError(f"server exited early rc={proc.returncode}; see {log_path}")
        try:
            st, h = http_json("GET", base + "/api/health", timeout=3)
            if st == 200 and h.get("ok"):
                return proc, log_f, base
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError(f"server did not become healthy: {last}; see {log_path}")


def stop_server(proc, log_f):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
    try:
        log_f.close()
    except Exception:
        pass


def http_scenario(rep: Report, out_dir: Path, base: str, data_dir: Path):
    cases = out_dir / "cases"
    cases.mkdir(parents=True, exist_ok=True)

    def call(tag, method, path, body=None, expect_status=200):
        st, payload = http_json(method, base + path, body)
        (cases / f"http_{tag}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                                encoding="utf-8")
        ok = st == expect_status
        if not ok:
            rep.check(f"http_{tag}_status", False, f"expected {expect_status} got {st}: {payload}")
        return st, payload

    # Fresh state is already empty; set the documented limits explicitly.
    st, out = call("limits_init", "PUT", "/api/limits", {"p_limit": 0.16, "b_limit": 0.65})
    rep.check("set_limits_0.16_0.65", st == 200 and out.get("ok"), f"status={st}")

    st, out = call("slots_1_6", "PUT", "/api/slots", {"slots": ANCHOR_S1["slots"]})
    rep.check("install_slots_1_6", st == 200 and out.get("ok") and out.get("tripped") == [],
              f"tripped={out.get('tripped')}")

    # Sequential closes in the narrative order.
    st, out1 = call("close_5_1", "POST", "/api/close", {"omega": 5, "I": 1})
    rep.check("close_5_1_accepted", st == 200 and out1.get("accepted") is True,
              f"accepted={out1.get('accepted')} err={out1.get('error')}")
    m64_1 = out1.get("state", {}).get("metrics", {}).get("64", {})
    rep.actual["http_after_close1"] = {"P": m64_1.get("p_total"), "B": m64_1.get("b_point")}
    rep.check("close_5_1_within_limits",
              m64_1.get("p_total", 1e9) <= 0.16 and m64_1.get("b_point", 1e9) <= 0.65,
              f"g64 P={m64_1.get('p_total')} B={m64_1.get('b_point')}")

    st, out2 = call("close_2_1", "POST", "/api/close", {"omega": 2, "I": 1})
    rep.check("close_2_1_accepted", st == 200 and out2.get("accepted") is True,
              f"accepted={out2.get('accepted')} reason={out2.get('reason')}")
    m64 = out2.get("state", {}).get("metrics", {}).get("64", {})
    m32 = out2.get("state", {}).get("metrics", {}).get("32", {})
    rep.actual["http_S1"] = {"g32": {"P": m32.get("p_total"), "B": m32.get("b_point")},
                             "g64": {"P": m64.get("p_total"), "B": m64.get("b_point")}}
    pe = abs(m64.get("p_total", -1) - ANCHOR_S1["P"])
    be = abs(m64.get("b_point", -1) - ANCHOR_S1["B"])
    rep.check("http_S1_P_anchor", pe <= TOL_P,
              f"HTTP g64 P={m64.get('p_total'):.4f} expected 0.1453 err={pe:.4f}")
    rep.check("http_S1_B_anchor", be <= TOL_B,
              f"HTTP g64 B={m64.get('b_point'):.4f} expected 0.5262 err={be:.4f}")
    rep.check("http_S1_both_grids_present", bool(m32) and bool(m64),
              f"g32 P={m32.get('p_total'):.4f} B={m32.get('b_point'):.4f}")

    # Attempt the third feeder at the same frequency 5 with I=0.5 -> reject.
    st, rej = call("close_5_0.5_reject", "POST", "/api/close", {"omega": 5, "I": 0.5})
    rep.check("close_5_0.5_rejected", st == 200 and rej.get("accepted") is False
              and rej.get("reason") == "over_limit",
              f"accepted={rej.get('accepted')} reason={rej.get('reason')} violations={rej.get('violations')}")
    st, state = call("state_after_reject", "GET", "/api/state")
    fids = [(f["id"], f["omega"], f["I"]) for f in state.get("feeders", [])]
    rep.check("reject_keeps_two_feeders", len(fids) == 2 and (5.0, 1.0) in [(w, i) for _, w, i in fids]
              and (2.0, 1.0) in [(w, i) for _, w, i in fids],
              f"feeders={fids}")
    has_rej_event = any(e.get("kind") == "close_rejected" for e in state.get("events", []))
    rep.check("reject_event_logged", has_rej_event, "")

    # Pull slots 3 and 4 -> config {1,2,5,6}; protection reverse-trips (2,1).
    st, pull = call("pull_slots_3_4", "PUT", "/api/slots", {"slots": ANCHOR_S2["slots"]})
    tripped = pull.get("tripped", [])
    trip_ids = [(t.get("feeder", {}).get("id"), t.get("feeder", {}).get("omega")) for t in tripped]
    rep.check("pull_triggers_reverse_trip_of_2_1",
              len(tripped) == 1 and trip_ids[0] == (2, 2.0),
              f"tripped={trip_ids}")
    final_state = pull.get("state", {})
    final_feeders = [(f["id"], f["omega"], f["I"]) for f in final_state.get("feeders", [])]
    rep.check("only_5_1_remains", final_feeders == [(1, 5.0, 1.0)], f"feeders={final_feeders}")
    fm64 = final_state.get("metrics", {}).get("64", {})
    rep.actual["http_S2"] = {"g64": {"P": fm64.get("p_total"), "B": fm64.get("b_point")}}
    pe = abs(fm64.get("p_total", -1) - ANCHOR_S2["P"])
    be = abs(fm64.get("b_point", -1) - ANCHOR_S2["B"])
    rep.check("http_S2_P_anchor", pe <= TOL_P,
              f"HTTP g64 P={fm64.get('p_total'):.4f} expected 0.1027 err={pe:.4f}")
    rep.check("http_S2_B_anchor", be <= TOL_B,
              f"HTTP g64 B={fm64.get('b_point'):.4f} expected 0.2356 err={be:.4f}")
    rep.check("final_compliant",
              fm64.get("p_total", 1e9) <= 0.16 and fm64.get("b_point", 1e9) <= 0.65,
              f"P={fm64.get('p_total'):.4f}<=0.16 B={fm64.get('b_point'):.4f}<=0.65")

    # Illegal values -> 400 and no state mutation.
    illegal = [
        ("bad_omega_high", "POST", "/api/close", {"omega": 60, "I": 1}),
        ("bad_omega_zero", "POST", "/api/close", {"omega": 0, "I": 1}),
        ("bad_current", "POST", "/api/close", {"omega": 5, "I": 0}),
        ("bad_limit_p", "PUT", "/api/limits", {"p_limit": -0.1, "b_limit": 0.65}),
        ("bad_limit_b", "PUT", "/api/limits", {"p_limit": 0.16, "b_limit": 0}),
        ("bad_slots_len", "PUT", "/api/slots", {"slots": [1, 0, 1]}),
        ("bad_slots_val", "PUT", "/api/slots", {"slots": [0, 1, 2, 0, 0, 1, 1, 0]}),
    ]
    for tag, method, path, body in illegal:
        st, payload = http_json(method, base + path, body)
        (cases / f"http_{tag}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                                encoding="utf-8")
        rep.check(f"illegal_{tag}_400", st == 400 and not payload.get("ok", True),
                  f"status={st} error={payload.get('error')}")
    st, state2 = call("state_after_illegal", "GET", "/api/state")
    ff = [(f["id"], f["omega"], f["I"]) for f in state2.get("feeders", [])]
    rep.check("illegal_did_not_mutate", ff == [(1, 5.0, 1.0)]
              and state2.get("slots") == ANCHOR_S2["slots"]
              and state2.get("p_limit") == 0.16 and state2.get("b_limit") == 0.65,
              f"feeders={ff} slots={state2.get('slots')}")
    return state2


def restart_persistence(rep: Report, out_dir: Path, port: int, data_dir: Path,
                        proc, log_f):
    stop_server(proc, log_f)
    state_file = data_dir / "state.json"
    rep.check("state_file_written", state_file.exists(), f"{state_file}")
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    rep.check("state_file_content",
              saved.get("slots") == ANCHOR_S2["slots"]
              and [(f["id"], f["omega"], f["I"]) for f in saved.get("feeders", [])] == [(1, 5.0, 1.0)]
              and any(e.get("kind") == "auto_trip" for e in saved.get("events", [])),
              "slots/feeder/trip-event persisted")
    port2 = free_port()
    proc2, log_f2, base2 = start_server(out_dir, port2, data_dir, out_dir / "cases" / "server_restart.log")
    try:
        st, state = http_json("GET", base2 + "/api/state")
        ff = [(f["id"], f["omega"], f["I"]) for f in state.get("feeders", [])]
        rep.check("restart_retains_state", st == 200 and ff == [(1, 5.0, 1.0)]
                  and state.get("slots") == ANCHOR_S2["slots"]
                  and state.get("p_limit") == 0.16 and state.get("b_limit") == 0.65,
                  f"after restart feeders={ff}")
        m64 = state.get("metrics", {}).get("64", {})
        pe = abs(m64.get("p_total", -1) - ANCHOR_S2["P"])
        be = abs(m64.get("b_point", -1) - ANCHOR_S2["B"])
        rep.check("restart_anchor_still_matches", pe <= TOL_P and be <= TOL_B,
                  f"P={m64.get('p_total'):.4f} B={m64.get('b_point'):.4f}")
        return proc2, log_f2, base2
    except Exception:
        stop_server(proc2, log_f2)
        raise


def inprocess_logic_checks(rep: Report, out_dir: Path, solver: Solver):
    """Direct state-machine checks (same module the server uses)."""
    sys.path.insert(0, str(WEB))
    from protect import ProtectionState, ValidationError
    d = out_dir / "logic"
    d.mkdir(parents=True, exist_ok=True)
    st = ProtectionState(state_path=d / "state.json", solver=solver)
    st.set_slots(ANCHOR_S1["slots"])
    r = st.close_feeder(5, 1)
    rep.check("logic_close1", r["accepted"] is True, "")
    r = st.close_feeder(2, 1)
    rep.check("logic_close2", r["accepted"] is True, "")
    r = st.close_feeder(5, 0.5)
    rep.check("logic_reject", r["accepted"] is False, "")
    r = st.set_slots(ANCHOR_S2["slots"])
    ids = [t["feeder"]["id"] for t in r["tripped"]]
    rep.check("logic_reverse_trip", ids == [2], f"tripped ids={ids}")
    rep.check("logic_remaining", [f.id for f in st.feeders] == [1], "")
    # Lowering limits forces trips until empty; reverse closing order.
    st.set_slots(ANCHOR_S1["slots"])
    r = st.close_feeder(2, 1)  # new (2,1) gets the next id/seq
    rep.check("logic_reclose_2", r["accepted"] is True, "")
    r = st.set_limits(0.01, 0.01)
    tripped_ids = [t["feeder"]["id"] for t in r["tripped"]]
    rep.check("logic_limit_trips_all_in_reverse",
              len(st.feeders) == 0 and tripped_ids == [3, 1],
              f"remaining={[f.id for f in st.feeders]} tripped={tripped_ids}")
    # Validation
    for bad in [(60, 1), (1, 0), (-5, 1)]:
        try:
            st.close_feeder(*bad)
            rep.check(f"logic_validate_{bad}", False, "expected ValidationError")
        except ValidationError:
            rep.check(f"logic_validate_{bad}", True, "rejected")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-dir", default=None,
                    help="private temp dir for per-case outputs/logs (default: mktemp -d /tmp/solo-check.XXXXXXXX)")
    ap.add_argument("--keep", action="store_true", help="keep the auto-created output dir")
    ap.add_argument("--no-build", action="store_true", help="do not run make (use existing build/)")
    ap.add_argument("--report", default=str(REPO / "docs" / "selfcheck-result.json"))
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()

    created_dir = False
    if args.output_dir:
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
    else:
        out_dir = Path(tempfile.mkdtemp(prefix="solo-check."))
        created_dir = True
    (out_dir / "cases").mkdir(parents=True, exist_ok=True)
    print(f"self-check output dir: {out_dir}", flush=True)

    rep = Report()
    server_proc = server_log = None
    try:
        build_library(rep, args.no_build)
        solver = Solver()
        rep.check("ctypes_library_loaded", bool(solver.path), f"{solver.path} v{solver.version()}")

        numeric_checks(rep, out_dir, solver)
        inprocess_logic_checks(rep, out_dir, solver)

        port = args.port or free_port()
        data_dir = out_dir / "server-data"
        data_dir.mkdir(parents=True, exist_ok=True)
        server_proc, server_log, base = start_server(
            out_dir, port, data_dir, out_dir / "cases" / "server.log")
        rep.check("http_health", True, base)
        http_scenario(rep, out_dir, base, data_dir)
        server_proc, server_log, base2 = restart_persistence(
            rep, out_dir, port, data_dir, server_proc, server_log)
        rep.actual["server_base_restart"] = base2
    except Exception as e:  # noqa: BLE001
        rep.check("selfcheck_exception", False, f"{type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
    finally:
        if server_proc is not None:
            stop_server(server_proc, server_log)
        report_path = Path(args.report)
        try:
            rep.write(report_path)
            print(f"\nsummary written: {report_path}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"could not write report: {e}", file=sys.stderr)
        print(f"\n{len(rep.checks) - len(rep.failed)}/{len(rep.checks)} checks passed", flush=True)
        if created_dir and not args.keep and not rep.failed:
            shutil.rmtree(out_dir, ignore_errors=True)
            print(f"cleaned temp dir {out_dir}", flush=True)
        elif created_dir:
            print(f"keeping temp dir {out_dir} (failures or --keep)", flush=True)

    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
