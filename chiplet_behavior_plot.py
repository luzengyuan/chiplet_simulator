# chiplet_behavior_plot.py
#
# Plot a timeline (Gantt-style) from chiplet_behavior.csv produced by your simulator.
#
# Usage:
#   python chiplet_behavior_plot.py --csv /mnt/data/chiplet_behavior.csv
#   python chiplet_behavior_plot.py --csv /mnt/data/chiplet_behavior.csv --out timeline.png --title "My Run"
#
# Notes:
# - Expects columns like:
#   core_id, op_index, op, start_ns, end_ns, latency_ns, wait_ns, ..., sync_id
# - If your CSV uses different time column names, adjust TIME_COLS below.

import argparse
import os

import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.patches import Patch


TIME_COLS_CANDIDATES = [
    ("start_ns", "end_ns"),
    ("start_t", "end_t"),
    ("start_time", "end_time"),
]


def _pick_time_cols(df: pd.DataFrame) -> tuple[str, str]:
    for s, e in TIME_COLS_CANDIDATES:
        if s in df.columns and e in df.columns:
            return s, e
    raise ValueError(
        f"Cannot find time columns. Tried: {TIME_COLS_CANDIDATES}. "
        f"CSV columns: {list(df.columns)}"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True, help="Path to chiplet_behavior.csv")
    ap.add_argument("--out", default="", help="Output PNG filename (default: derived from CSV name)")
    ap.add_argument("--title", default="Chiplet/Core behavior timeline", help="Plot title")
    ap.add_argument("--time_unit", default="ns", help="Label for x-axis (e.g., ns, us, cycles)")
    ap.add_argument("--min_bar", type=float, default=0.2, help="Minimum visible bar width")
    args = ap.parse_args()

    df = pd.read_csv(args.csv)

    # Choose time columns
    start_col, end_col = _pick_time_cols(df)

    # Pick op index column if present (for stable ordering)
    op_idx_col = "op_index" if "op_index" in df.columns else ("op_idx" if "op_idx" in df.columns else None)

    sort_cols = ["core_id", start_col]
    if op_idx_col:
        sort_cols.append(op_idx_col)

    df = df.sort_values(sort_cols).reset_index(drop=True)

    cores = sorted(df["core_id"].unique())
    bar_height = 0.35

    fig, ax = plt.subplots(figsize=(14, max(4, 0.9 * len(cores) + 2)))

    # Operation → color (matches your quad_core_barrier_plot.py style)
    op_colors = {
        "load": "tab:blue",
        "compute": "tab:green",
        "store": "tab:orange",
        "sync": "tab:red",
    }

    # Draw bars
    for _, r in df.iterrows():
        core = int(r["core_id"])
        start = float(r[start_col])
        end = float(r[end_col])
        dur = max(0.0, end - start)

        op = str(r.get("op", "")).lower()
        visible_dur = dur if dur > 0 else float(args.min_bar)

        ax.barh(
            y=core,
            width=visible_dur,
            left=start,
            height=bar_height,
            color=op_colors.get(op, "gray"),
            edgecolor="black",
        )

        # Label: include sync_id if present
        label = op if op else "op"
        if op == "sync" and "sync_id" in df.columns:
            sid = r["sync_id"]
            if pd.notna(sid) and str(sid).strip() != "":
                try:
                    label = f"sync[{int(float(sid))}]"
                except Exception:
                    label = f"sync[{sid}]"

        ax.text(
            start + max(0.1, visible_dur * 0.04),
            core,
            label,
            va="center",
            ha="left",
            fontsize=8,
            clip_on=True,
        )

    # Axis formatting
    ax.set_yticks(cores)
    ax.set_yticklabels([f"Core {c}" for c in cores])
    ax.set_xlabel(f"Time ({args.time_unit})")
    ax.set_ylabel("Core ID")
    ax.set_title(args.title)

    # No grid / dashed lines
    ax.grid(False)

    # Legend
    legend_handles = [
        Patch(facecolor=color, edgecolor="black", label=op)
        for op, color in op_colors.items()
    ]
    ax.legend(handles=legend_handles, title="Operation", loc="upper right")

    # X limits with padding
    xmin = float(df[start_col].min())
    xmax = float(df[end_col].max())
    pad = max(1.0, 0.02 * (xmax - xmin)) if xmax > xmin else 1.0
    ax.set_xlim(xmin - pad, xmax + pad)

    plt.tight_layout()

    if args.out.strip():
        out_png = args.out
    else:
        base = os.path.splitext(os.path.basename(args.csv))[0]
        out_png = f"{base}_timeline.png"

    plt.savefig(out_png, dpi=300, bbox_inches="tight")
    plt.show()


if __name__ == "__main__":
    main()
