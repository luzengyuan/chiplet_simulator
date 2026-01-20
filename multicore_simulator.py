"""Multi-core discrete-event simulator.

Inputs:
- system_config.json: system parameters (via SysConfig)
- command_stream.json: per-core operation list (via program_loader_v1.load_command_stream)

Outputs:
- chiplet_behavior.csv: timeline of each core's operations

Run:
  python multicore_simulator.py \
    --system /mnt/data/system_config.json \
    --commands /mnt/data/command_stream.json \
    --out /mnt/data/chiplet_behavior.csv

Design choices:
- Simulation timebase is nanoseconds (float).
- Each op's cycles are computed by HwLatencyModel; then converted to ns using:
    ns = cycles / core_freq_ghz
  because 1 cycle at 1 GHz is 1 ns.
- sync is a barrier keyed by sync_id; only cores that *have that sync_id* participate.
"""

from __future__ import annotations

import argparse
import os
import csv
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Set

from program_loader_v1 import Program, load_command_stream
from system_config import SysConfig
from hw_latency_model import HwLatencyModel

import chiplet_behavior_plot as cbp

@dataclass
class CoreState:
    core_id: int
    pc: int = 0
    t_ns: float = 0.0
    blocked_sync: Optional[int] = None
    mem_queue_depth: int = 0  # simplistic outstanding mem-ops counter


def build_sync_participants(programs: Dict[int, List[Program]]) -> Dict[int, Set[int]]:
    """Map sync_id -> set(core_id) that encounter that sync."""
    sync_map: Dict[int, Set[int]] = {}
    for cid, plist in programs.items():
        for p in plist:
            if p.op.lower() == "sync":
                sid = int(p.op_param.get("sync_id", 0))
                sync_map.setdefault(sid, set()).add(cid)
    return sync_map


def simulate(
    sys_cfg: SysConfig,
    programs: Dict[int, List[Program]],
) -> List[Dict[str, object]]:
    """Return a list of behavior records for CSV."""

    model = HwLatencyModel(sys_cfg)

    # Initialize core states
    num_cores = int(sys_cfg.num_cores)
    cores: Dict[int, CoreState] = {cid: CoreState(core_id=cid) for cid in range(num_cores)}

    # Barrier bookkeeping
    sync_participants = build_sync_participants(programs)
    # For each sync_id: core_id -> arrival_time_ns
    sync_arrivals: Dict[int, Dict[int, float]] = {sid: {} for sid in sync_participants.keys()}

    records: List[Dict[str, object]] = []

    def core_done(c: CoreState) -> bool:
        return c.pc >= len(programs.get(c.core_id, []))

    while True:
        # Stop if all cores are done
        if all(core_done(c) for c in cores.values()):
            break

        # Pick next runnable core with minimum time
        runnable = [c for c in cores.values() if (not core_done(c)) and (c.blocked_sync is None)]
        if not runnable:
            # Deadlock (e.g., someone waiting at a sync that will never complete)
            waiting = {c.core_id: c.blocked_sync for c in cores.values() if c.blocked_sync is not None}
            raise RuntimeError(f"Deadlock: no runnable cores. Waiting: {waiting}")

        c = min(runnable, key=lambda x: x.t_ns)
        cid = c.core_id
        p = programs[cid][c.pc]

        op = p.op.lower()
        op_param = dict(p.op_param)
        start_ns = c.t_ns
        wait_ns = 0.0

        if op == "sync":
            sid = int(op_param.get("sync_id", 0))
            participants = sync_participants.get(sid, set())
            if cid not in participants:
                # Shouldn't happen, but keep safe behavior
                end_ns = start_ns
                records.append(_mk_record(cid, c.pc, op, start_ns, end_ns, 0.0, 0.0, op_param))
                c.pc += 1
                continue

            # Arrive and block
            sync_arrivals.setdefault(sid, {})[cid] = start_ns
            c.blocked_sync = sid

            # If barrier complete, release all participants
            arrivals = sync_arrivals[sid]
            if participants.issubset(arrivals.keys()):
                release_ns = max(arrivals.values())

                # For each participant, log its wait on sync
                for rcid in participants:
                    arrival_ns = arrivals[rcid]
                    rcore = cores[rcid]
                    # Log sync as an op with wait time
                    records.append(
                        _mk_record(
                            rcid,
                            rcore.pc,
                            "sync",
                            arrival_ns,
                            release_ns,
                            0.0,
                            max(0.0, release_ns - arrival_ns),
                            {"sync_id": sid},
                        )
                    )
                    # Advance PCs and unblock
                    rcore.pc += 1
                    rcore.t_ns = max(rcore.t_ns, release_ns)
                    rcore.blocked_sync = None

                # Reset barrier arrivals for possible re-use of same sync_id later
                sync_arrivals[sid] = {}

            # Current core already handled (it either stays blocked or got released above)
            continue

        # Non-sync ops
        # simplistic memory queue model: increase depth for load/store and decay by 1 when compute happens
        mem_q = c.mem_queue_depth
        lat = model.op_latency_cycles(op, op_param, mem_queue_depth=mem_q)
        core_freq = float(sys_cfg.get_core_freq(cid))
        latency_ns = float(lat.cycles) / core_freq if core_freq > 0 else 0.0
        end_ns = start_ns + latency_ns

        # Update mem queue depth heuristic
        if op in ("load", "store"):
            c.mem_queue_depth += 1
        elif op == "compute":
            c.mem_queue_depth = max(0, c.mem_queue_depth - 1)

        # Commit
        records.append(_mk_record(cid, c.pc, op, start_ns, end_ns, latency_ns, wait_ns, op_param))
        c.pc += 1
        c.t_ns = end_ns

    return records


def _mk_record(
    core_id: int,
    op_index: int,
    op: str,
    start_ns: float,
    end_ns: float,
    latency_ns: float,
    wait_ns: float,
    op_param: Dict[str, int],
) -> Dict[str, object]:
    # Normalize params
    return {
        "core_id": core_id,
        "op_index": op_index,
        "op": op,
        "start_ns": round(start_ns, 6),
        "end_ns": round(end_ns, 6),
        "latency_ns": round(latency_ns, 6),
        "wait_ns": round(wait_ns, 6),
        "in0_size": op_param.get("in0_size", ""),
        "in1_size": op_param.get("in1_size", ""),
        "out_size": op_param.get("out_size", ""),
        "sync_id": op_param.get("sync_id", ""),
    }


def write_csv(path: str, records: List[Dict[str, object]]) -> None:
    fieldnames = [
        "core_id",
        "op_index",
        "op",
        "start_ns",
        "end_ns",
        "latency_ns",
        "wait_ns",
        "in0_size",
        "in1_size",
        "out_size",
        "sync_id",
    ]

    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in sorted(records, key=lambda x: (int(x["core_id"]), int(x["op_index"]))):
            w.writerow(r)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", default="system_config.json",
                    help="Path to system_config.json")
    ap.add_argument("--commands", default="command_stream.json",
                    help="Path to command_stream.json")
    args = ap.parse_args()

    # Derive output CSV name from commands file
    cmd_base = os.path.splitext(os.path.basename(args.commands))[0]
    out_csv = f"{cmd_base}.csv"

    sys_cfg = SysConfig.from_json(args.system)
    programs = load_command_stream(args.commands)

    records = simulate(sys_cfg, programs)
    write_csv(out_csv, records)

    # A tiny summary
    max_end = max((r["end_ns"] for r in records), default=0.0)
    print(f"Wrote {len(records)} records to {out_csv}")
    print(f"Simulated makespan: {max_end} ns")

    out_png = os.path.splitext(out_csv)[0] + ".png"
    sys.argv = [
        "chiplet_behavior_plot.py",
        "--csv", out_csv,
        "--out", out_png,
     #   "--no_show",
    ]
    cbp.run_plot()

if __name__ == "__main__":
    main()
