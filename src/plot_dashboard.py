#!/usr/bin/env python3
"""Generate 4-panel visual analytics dashboards for the kuro-tl localization pipeline.

Reads db/daybreak.db, db/translations.db (if present), and overrides/*.json (if present)
and writes four high-resolution 4-panel PNGs into --out-dir (default: charts/):

  1. 01_progress_overview.png     - Whole-game translation progress & coverage
  2. 02_qa_and_overrides.png      - QA flags, override rates, and hotspot files
  3. 03_character_analytics.png   - Speaker volume, cast x chapter heatmap, active voices
  4. 04_translation_fidelity.png  - JP/EN length density, expansion ratios, tag complexity

Usage:
  uv run python src/plot_dashboard.py
  uv run python src/plot_dashboard.py --db db/daybreak.db --tl db/translations.db --overrides overrides --out-dir charts
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# ---------------------------------------------------------------------------
# Styling & Palette
# ---------------------------------------------------------------------------
PALETTE = {
    "bg": "#0F172A",        # Slate 900
    "panel": "#1E293B",     # Slate 800
    "grid": "#334155",      # Slate 700
    "text": "#F1F5F9",      # Slate 100
    "muted": "#94A3B8",     # Slate 400
    "teal": "#2DD4BF",      # Translated / OK
    "blue": "#38BDF8",      # Secondary / Voiced
    "amber": "#FBBF24",     # Flagged / Warning
    "rose": "#FB7185",      # Override / Error
    "violet": "#A78BFA",    # Unvoiced / Accent
    "slate": "#475569",     # Remaining / Untranslated
    "emerald": "#34D399",   # Reference / Target
}

CHAPTER_ORDER = ["00", "01", "02", "03", "04", "05", "06", "08", "other", "active_voices"]
CHAPTER_LABELS = {
    "00": "Prologue (00)",
    "01": "Ch 1 (01)",
    "02": "Ch 2 (02)",
    "03": "Ch 3 (03)",
    "04": "Ch 4 (04)",
    "05": "Ch 5 (05)",
    "06": "Finale (06)",
    "07": "Ch 07",
    "08": "Finale 2 (08)",
    "other": "Other / NPCs",
    "active_voices": "Active Voices",
}

TAG_RE = re.compile(
    r"<(?:[Kk]|KL|KR|C\d+|S\d+|E\d+|/?B|[wW]\d+|#[^>]+)>|\{(?:item:[^}]+|global_work\([^)]+\))\}"
)


def configure_style() -> None:
    plt.rcParams.update({
        "figure.facecolor": PALETTE["bg"],
        "axes.facecolor": PALETTE["panel"],
        "axes.edgecolor": PALETTE["grid"],
        "axes.labelcolor": PALETTE["text"],
        "axes.titlecolor": PALETTE["text"],
        "xtick.color": PALETTE["muted"],
        "ytick.color": PALETTE["muted"],
        "text.color": PALETTE["text"],
        "grid.color": PALETTE["grid"],
        "grid.alpha": 0.45,
        "font.size": 9.5,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "legend.facecolor": PALETTE["panel"],
        "legend.edgecolor": PALETTE["grid"],
        "savefig.facecolor": PALETTE["bg"],
        "savefig.dpi": 180,
    })


def infer_chapter(file_name: str, fn_name: str) -> str:
    fn = fn_name or ""
    m = re.match(r"^(?:EV|SB|ET|TU|LP|YR)_(\d{2})_", fn)
    if m and m.group(1) in {"00", "01", "02", "03", "04", "05", "06", "07", "08"}:
        return m.group(1)
    m_cn = re.match(r"^(?:CN|CI)(\d{2})", fn)
    if m_cn and m_cn.group(1) in {"00", "01", "02", "03", "04", "05", "06", "07", "08"}:
        return m_cn.group(1)
    m_qs = re.match(r"^QS(\d)", fn)
    if m_qs:
        return f"0{m_qs.group(1)}"
    m2 = re.match(r"^[a-z](\d{2})\d{2}\.(?:ing|dat)$", file_name or "", re.IGNORECASE)
    if m2 and m2.group(1) in {"00", "01", "02", "03", "04", "05", "06", "07", "08"}:
        return m2.group(1)
    return "other"


def strip_tags(s: str) -> str:
    return TAG_RE.sub("", s or "").strip()


def load_overrides(ov_dir: Path | None) -> tuple[dict[int, str], dict[str, int]]:
    """Return (row_id -> source_filename, source_filename -> count)."""
    id_to_file: dict[int, str] = {}
    file_counts: dict[str, int] = {}
    if not ov_dir or not ov_dir.exists():
        return id_to_file, file_counts

    for fp in sorted(ov_dir.glob("*.json")):
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        ov_map = raw["overrides"] if isinstance(raw, dict) and "overrides" in raw else raw
        if not isinstance(ov_map, dict):
            continue
        cnt = 0
        for k in ov_map:
            try:
                id_to_file[int(k)] = fp.name
                cnt += 1
            except (ValueError, TypeError):
                if isinstance(k, str) and k.count(":") == 2 and all(part.isdigit() for part in k.split(":")):
                    cnt += 1
        if cnt:
            file_counts[fp.name] = cnt
    return id_to_file, file_counts


def parse_run_log(log_path: Path | None) -> dict | None:
    if not log_path or not log_path.exists():
        return None
    ts_re = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) [A-Z]+\]\s*(.*)$")
    init_re = re.compile(r"SESSION INIT")
    sync_re = re.compile(r"SYNC .*?\| ([\d.]+) tok/s \| ETA: [\d.]+h \| Est CU: ([\d.]+)")
    sessions = []
    cur = None
    for raw in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = ts_re.match(raw)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        msg = m.group(2)
        if init_re.match(msg):
            if cur:
                sessions.append(cur)
            cur = {"start": ts, "end": ts, "cu": 0.0, "toks": []}
            continue
        if cur is None:
            continue
        cur["end"] = ts
        sm = sync_re.search(msg)
        if sm:
            cur["toks"].append(float(sm.group(1)))
            cur["cu"] = float(sm.group(2))
    if cur:
        sessions.append(cur)
    if not sessions:
        return None
    active_min = sum((s["end"] - s["start"]).total_seconds() / 60.0 for s in sessions)
    wall_hr = (sessions[-1]["end"] - sessions[0]["start"]).total_seconds() / 3600.0
    total_cu = sum(s["cu"] for s in sessions)
    all_toks = [t for s in sessions for t in s["toks"]]
    return {
        "sessions": len(sessions),
        "active_hours": active_min / 60.0,
        "wall_hours": wall_hr,
        "est_cu": total_cu,
        "median_toks": float(np.median(all_toks)) if all_toks else 0.0,
    }


def load_data(db_path: Path, tl_path: Path, ov_dir: Path | None, run_log: Path | None = None) -> dict:
    if not db_path.exists():
        raise SystemExit(f"Source database not found: {db_path}")

    src_conn = sqlite3.connect(db_path)
    src_conn.row_factory = sqlite3.Row

    # Load dialogues
    dialogues = []
    for r in src_conn.execute(
        "SELECT id, category, file_name, fn_name, speaker_en, is_voiced, "
        "jp_raw, jp_clean, en_clean, jp_chars, en_chars "
        "FROM dialogues"
    ):
        d = dict(r)
        d["chapter"] = infer_chapter(d["file_name"], d["fn_name"])
        d["speaker_en"] = (d["speaker_en"] or "").strip() or "Narration"
        d["tag_count"] = len(TAG_RE.findall(d["jp_raw"] or ""))
        dialogues.append(d)

    # Load active_voices if table exists
    has_av = src_conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_voices'"
    ).fetchone() is not None
    active_voices = []
    if has_av:
        for r in src_conn.execute(
            "SELECT group_id, seq_idx, voice_id, jp_raw, jp_clean, en_clean, jp_chars FROM active_voices"
        ):
            active_voices.append(dict(r))
    src_conn.close()

    # Load translations if present
    tl_map: dict[int, dict] = {}
    av_tl_map: dict[tuple[int, int, int], dict] = {}
    if tl_path and tl_path.exists():
        tl_conn = sqlite3.connect(tl_path)
        tl_conn.row_factory = sqlite3.Row
        tables = {
            r[0] for r in tl_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "translations" in tables:
            for r in tl_conn.execute("SELECT id, en_text, status, qa_notes FROM translations"):
                tl_map[r["id"]] = dict(r)
        if "active_voice_translations" in tables:
            for r in tl_conn.execute(
                "SELECT group_id, seq_idx, voice_id, en_text, status, qa_notes "
                "FROM active_voice_translations"
            ):
                av_tl_map[(r["group_id"], r["seq_idx"], r["voice_id"])] = dict(r)
        tl_conn.close()

    ov_id_to_file, ov_file_counts = load_overrides(ov_dir)
    run_stats = parse_run_log(run_log)

    # Corpus volume metrics (JP chars & EN words)
    jp_chars_tl = 0
    jp_chars_all = 0
    en_words_tl = 0
    en_chars_tl = 0
    for d in dialogues:
        jc = d.get("jp_chars") or len(strip_tags(d.get("jp_clean") or d.get("jp_raw") or ""))
        jp_chars_all += jc
        tl = tl_map.get(d["id"])
        if tl and (tl.get("en_text") or "").strip():
            jp_chars_tl += jc
            clean_en = strip_tags(tl["en_text"])
            en_words_tl += len(clean_en.split())
            en_chars_tl += len(clean_en)
    for av in active_voices:
        jc = av.get("jp_chars") or len(strip_tags(av.get("jp_clean") or av.get("jp_raw") or ""))
        jp_chars_all += jc
        tl = av_tl_map.get((av["group_id"], av["seq_idx"], av["voice_id"]))
        if tl and (tl.get("en_text") or "").strip():
            jp_chars_tl += jc
            clean_en = strip_tags(tl["en_text"])
            en_words_tl += len(clean_en.split())
            en_chars_tl += len(clean_en)

    return {
        "dialogues": dialogues,
        "active_voices": active_voices,
        "tl_map": tl_map,
        "av_tl_map": av_tl_map,
        "ov_id_to_file": ov_id_to_file,
        "ov_file_counts": ov_file_counts,
        "run_stats": run_stats,
        "volume": {
            "jp_chars_all": jp_chars_all,
            "jp_chars_tl": jp_chars_tl,
            "en_words_tl": en_words_tl,
            "en_chars_tl": en_chars_tl,
            "total_overrides": sum(ov_file_counts.values()),
            "override_files": len(ov_file_counts),
        },
    }


def style_ax(ax: plt.Axes, grid_axis: str = "x") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if grid_axis:
        ax.grid(axis=grid_axis, linestyle="--", linewidth=0.6)
        ax.set_axisbelow(True)


# ---------------------------------------------------------------------------
# Dashboard 1: Whole-Game Translation Progress
# ---------------------------------------------------------------------------
def plot_progress_overview(data: dict, out_path: Path) -> None:
    dialogues = data["dialogues"]
    active_voices = data["active_voices"]
    tl_map = data["tl_map"]
    av_tl_map = data["av_tl_map"]
    ov_ids = data["ov_id_to_file"]

    fig, axes = plt.subplots(2, 2, figsize=(15.5, 9.5), constrained_layout=True)
    fig.suptitle("Trails through Daybreak — Translation Progress & Coverage", fontsize=15, fontweight="bold")

    # --- Panel 1: Stacked horizontal bar by chapter ---
    ax = axes[0, 0]
    ch_stats = defaultdict(lambda: {"ok": 0, "flagged": 0, "rem": 0})
    for d in dialogues:
        ch = d["chapter"]
        tl = tl_map.get(d["id"])
        if not tl:
            ch_stats[ch]["rem"] += 1
        elif (tl.get("status") or "").lower() == "flagged":
            ch_stats[ch]["flagged"] += 1
        else:
            ch_stats[ch]["ok"] += 1

    if active_voices:
        for av in active_voices:
            tl = av_tl_map.get((av["group_id"], av["seq_idx"], av["voice_id"]))
            if not tl:
                ch_stats["active_voices"]["rem"] += 1
            elif (tl.get("status") or "").lower() == "flagged":
                ch_stats["active_voices"]["flagged"] += 1
            else:
                ch_stats["active_voices"]["ok"] += 1

    chapters = [c for c in CHAPTER_ORDER if c in ch_stats]
    labels = [CHAPTER_LABELS.get(c, c) for c in chapters]
    ok_vals = np.array([ch_stats[c]["ok"] for c in chapters])
    fl_vals = np.array([ch_stats[c]["flagged"] for c in chapters])
    rm_vals = np.array([ch_stats[c]["rem"] for c in chapters])
    totals = ok_vals + fl_vals + rm_vals
    y = np.arange(len(chapters))

    ax.barh(y, ok_vals, color=PALETTE["teal"], label="Translated (OK)")
    ax.barh(y, fl_vals, left=ok_vals, color=PALETTE["amber"], label="Flagged")
    ax.barh(y, rm_vals, left=ok_vals + fl_vals, color=PALETTE["slate"], label="Remaining")
    ax.set_yticks(y, labels)
    ax.invert_yaxis()
    ax.set_xlabel("Lines")
    ax.set_title("Progress by Chapter & Active Voices")
    max_x = max(totals.max(), 1) * 1.18
    ax.set_xlim(0, max_x)
    for i, tot in enumerate(totals):
        done = ok_vals[i] + fl_vals[i]
        pct = 100.0 * done / tot if tot else 0.0
        ax.text(tot + max_x * 0.012, i, f"{pct:5.1f}% ({done:,}/{tot:,})", va="center", fontsize=8.5, color=PALETTE["text"])
    ax.legend(loc="lower right", frameon=True)
    style_ax(ax, "x")

    # --- Panel 2: Voiced vs Unvoiced completion ---
    ax = axes[0, 1]
    v_done = sum(1 for d in dialogues if d["is_voiced"] and d["id"] in tl_map)
    v_tot = sum(1 for d in dialogues if d["is_voiced"])
    u_done = sum(1 for d in dialogues if not d["is_voiced"] and d["id"] in tl_map)
    u_tot = sum(1 for d in dialogues if not d["is_voiced"])
    av_done = sum(1 for av in active_voices if (av["group_id"], av["seq_idx"], av["voice_id"]) in av_tl_map)
    av_tot = len(active_voices)

    cats = ["Voiced Script", "Unvoiced Script", "Active Voices"]
    done_arr = np.array([v_done, u_done, av_done])
    rem_arr = np.array([v_tot - v_done, u_tot - u_done, av_tot - av_done])
    x = np.arange(len(cats))
    ax.bar(x, done_arr, width=0.52, color=[PALETTE["blue"], PALETTE["violet"], PALETTE["teal"]], label="Translated")
    ax.bar(x, rem_arr, width=0.52, bottom=done_arr, color=PALETTE["slate"], label="Remaining")
    ax.set_xticks(x, cats)
    ax.set_ylabel("Lines")
    ax.set_title("Voiced vs. Unvoiced Coverage")
    ymax = max((done_arr + rem_arr).max(), 1) * 1.16
    ax.set_ylim(0, ymax)
    for i, (d_cnt, r_cnt) in enumerate(zip(done_arr, rem_arr)):
        tot = d_cnt + r_cnt
        pct = 100.0 * d_cnt / tot if tot else 0.0
        ax.text(i, tot + ymax * 0.02, f"{pct:.1f}%\n({d_cnt:,}/{tot:,})", ha="center", va="bottom", fontsize=8.8)
    ax.legend(loc="upper right")
    style_ax(ax, "y")

    # --- Panel 3: Top 15 largest .ing files ---
    ax = axes[1, 0]
    file_tot = Counter(d["file_name"] for d in dialogues)
    file_done = Counter(d["file_name"] for d in dialogues if d["id"] in tl_map)
    top_files = [f for f, _ in file_tot.most_common(15)]
    f_done = np.array([file_done[f] for f in top_files])
    f_rem = np.array([file_tot[f] - file_done[f] for f in top_files])
    yf = np.arange(len(top_files))
    ax.barh(yf, f_done, color=PALETTE["blue"], label="Translated")
    ax.barh(yf, f_rem, left=f_done, color=PALETTE["slate"], label="Remaining")
    ax.set_yticks(yf, top_files)
    ax.invert_yaxis()
    ax.set_xlabel("Lines")
    ax.set_title("Top 15 Largest Script Files (.ing)")
    fmax = max((f_done + f_rem).max(), 1) * 1.16
    ax.set_xlim(0, fmax)
    for i, f in enumerate(top_files):
        tot = file_tot[f]
        pct = 100.0 * file_done[f] / tot if tot else 0.0
        ax.text(tot + fmax * 0.012, i, f"{pct:.0f}% ({tot:,})", va="center", fontsize=8)
    ax.legend(loc="lower right")
    style_ax(ax, "x")

    # --- Panel 4: Corpus Donut + KPI summary ---
    ax = axes[1, 1]
    grand_tot = len(dialogues) + len(active_voices)
    grand_ok = int(ok_vals.sum())
    grand_fl = int(fl_vals.sum())
    grand_rm = int(rm_vals.sum())
    grand_done = grand_ok + grand_fl
    grand_pct = 100.0 * grand_done / grand_tot if grand_tot else 0.0

    donut_vals = [grand_ok, grand_fl, grand_rm]
    donut_colors = [PALETTE["teal"], PALETTE["amber"], PALETTE["slate"]]
    if sum(donut_vals) > 0:
        wedges, _ = ax.pie(
            donut_vals,
            colors=donut_colors,
            startangle=90,
            counterclock=False,
            wedgeprops={"width": 0.34, "edgecolor": PALETTE["panel"], "linewidth": 2},
            radius=0.88,
            center=(-0.38, 0.0),
        )
    ax.text(-0.38, 0.06, f"{grand_pct:.1f}%", ha="center", va="center", fontsize=22, fontweight="bold", color=PALETTE["text"])
    ax.text(-0.38, -0.16, "Complete", ha="center", va="center", fontsize=10, color=PALETTE["muted"])

    vol = data["volume"]
    rs = data.get("run_stats")
    lotr_x = vol["en_words_tl"] / 481_103.0
    kpi_lines = [
        f"Total Lines:     {grand_tot:,}",
        f"Translated:      {grand_done:,} ({grand_pct:.1f}%)",
        f"JP Chars TL:     {vol['jp_chars_tl']:,}",
        f"EN Words TL:     {vol['en_words_tl']:,} ({lotr_x:.1f}x LotR)",
        f"Overrides:       {vol['total_overrides']:,} ({vol['override_files']} files)",
        f"Active Voices:   {av_done:,} / {av_tot:,}",
    ]
    if rs:
        kpi_lines.append(
            f"Compute (L4):    {rs['active_hours']:.1f}h | {rs['est_cu']:.1f} CU ({rs['sessions']} runs)"
        )
    ax.text(
        0.58, 0.0, "\n".join(kpi_lines),
        ha="left", va="center", fontsize=9.8, family="monospace",
        bbox={"boxstyle": "round,pad=0.6", "facecolor": PALETTE["bg"], "edgecolor": PALETTE["grid"]},
    )
    ax.set_xlim(-1.35, 1.95)
    ax.set_ylim(-1.05, 1.05)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.set_title("Overall Project Summary")

    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Dashboard 2: QA & Override Forensics
# ---------------------------------------------------------------------------
def plot_qa_and_overrides(data: dict, out_path: Path) -> None:
    dialogues = data["dialogues"]
    tl_map = data["tl_map"]
    ov_ids = data["ov_id_to_file"]
    ov_file_counts = data["ov_file_counts"]

    fig, axes = plt.subplots(2, 2, figsize=(15.5, 9.5), constrained_layout=True)
    fig.suptitle("Trails through Daybreak — QA Flags & Override Forensics", fontsize=15, fontweight="bold")

    # --- Panel 1: Override Rate vs Flag Rate (%) by Chapter ---
    ax = axes[0, 0]
    ch_tl = Counter()
    ch_fl = Counter()
    ch_ov = Counter()
    for d in dialogues:
        ch = d["chapter"]
        tl = tl_map.get(d["id"])
        if tl:
            ch_tl[ch] += 1
            if (tl.get("status") or "").lower() == "flagged":
                ch_fl[ch] += 1
        if d["id"] in ov_ids:
            ch_ov[ch] += 1

    active_chs = [c for c in CHAPTER_ORDER if c != "active_voices" and (ch_tl[c] > 0 or ch_ov[c] > 0)]
    if active_chs:
        x = np.arange(len(active_chs))
        w = 0.36
        ov_rate = [100.0 * ch_ov[c] / max(ch_tl[c], 1) for c in active_chs]
        fl_rate = [100.0 * ch_fl[c] / max(ch_tl[c], 1) for c in active_chs]
        ax.bar(x - w / 2, ov_rate, width=w, color=PALETTE["rose"], label="Override Rate (%)")
        ax.bar(x + w / 2, fl_rate, width=w, color=PALETTE["amber"], label="Current Flag Rate (%)")
        ax.set_xticks(x, [CHAPTER_LABELS.get(c, c) for c in active_chs], rotation=20, ha="right")
        ax.set_ylabel("% of Translated Lines")
        ymax = max(max(ov_rate + fl_rate, default=1.0) * 1.22, 1.0)
        ax.set_ylim(0, ymax)
        for i, (o_r, f_r) in enumerate(zip(ov_rate, fl_rate)):
            if o_r > 0:
                ax.text(i - w / 2, o_r + ymax * 0.02, f"{o_r:.2f}%", ha="center", va="bottom", fontsize=8)
            if f_r > 0:
                ax.text(i + w / 2, f_r + ymax * 0.02, f"{f_r:.2f}%", ha="center", va="bottom", fontsize=8)
        ax.legend(loc="upper right")
    else:
        ax.text(0.5, 0.5, "No translated chapters yet", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Override & Flag Rates by Translated Chapter")
    style_ax(ax, "y")

    # --- Panel 2: Current QA Flag Breakdown (from qa_notes) ---
    ax = axes[0, 1]
    flag_counts = Counter()
    for tl in tl_map.values():
        if (tl.get("status") or "").lower() == "flagged" and tl.get("qa_notes"):
            for part in str(tl["qa_notes"]).split(";"):
                tok = part.strip().split("(")[0].split(":")[0].strip()
                if tok:
                    flag_counts[tok] += 1
    if flag_counts:
        items = flag_counts.most_common(12)
        names = [k for k, _ in items]
        vals = [v for _, v in items]
        y = np.arange(len(names))
        ax.barh(y, vals, color=PALETTE["amber"])
        ax.set_yticks(y, names)
        ax.invert_yaxis()
        ax.set_xlabel("Flagged Lines")
        xmax = max(vals) * 1.18
        ax.set_xlim(0, xmax)
        for i, v in enumerate(vals):
            ax.text(v + xmax * 0.015, i, f"{v:,}", va="center", fontsize=8.5)
    else:
        ax.text(0.5, 0.5, "Zero flagged rows in translations.db!", ha="center", va="center", transform=ax.transAxes, color=PALETTE["teal"], fontsize=11)
    ax.set_title("Active QA Flags Breakdown (qa_notes)")
    style_ax(ax, "x")

    # --- Panel 3: Top 15 Hotspot .ing Files (Overrides + Flags) ---
    ax = axes[1, 0]
    hot_ov = Counter()
    hot_fl = Counter()
    for d in dialogues:
        fn = d["file_name"]
        if d["id"] in ov_ids:
            hot_ov[fn] += 1
        tl = tl_map.get(d["id"])
        if tl and (tl.get("status") or "").lower() == "flagged":
            hot_fl[fn] += 1
    hot_tot = hot_ov + hot_fl
    top_hot = [f for f, _ in hot_tot.most_common(15)]
    if top_hot:
        y = np.arange(len(top_hot))
        ov_v = np.array([hot_ov[f] for f in top_hot])
        fl_v = np.array([hot_fl[f] for f in top_hot])
        ax.barh(y, ov_v, color=PALETTE["rose"], label="Overrides")
        ax.barh(y, fl_v, left=ov_v, color=PALETTE["amber"], label="Active Flags")
        ax.set_yticks(y, top_hot)
        ax.invert_yaxis()
        ax.set_xlabel("Lines Patched / Flagged")
        xmax = max((ov_v + fl_v).max(), 1) * 1.16
        ax.set_xlim(0, xmax)
        for i, tot in enumerate(ov_v + fl_v):
            ax.text(tot + xmax * 0.015, i, f"{tot:,}", va="center", fontsize=8.5)
        ax.legend(loc="lower right")
    else:
        ax.text(0.5, 0.5, "No overrides or flags found", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Top 15 Hotspot Script Files (Overrides + Flags)")
    style_ax(ax, "x")

    # --- Panel 4: Overrides per JSON File ---
    ax = axes[1, 1]
    if ov_file_counts:
        sorted_files = sorted(ov_file_counts.items(), key=lambda kv: kv[1], reverse=True)[:15]
        names = [k for k, _ in sorted_files]
        vals = [v for _, v in sorted_files]
        y = np.arange(len(names))
        ax.barh(y, vals, color=PALETTE["violet"])
        ax.set_yticks(y, names)
        ax.invert_yaxis()
        ax.set_xlabel("Override Entries")
        xmax = max(vals) * 1.18
        ax.set_xlim(0, xmax)
        for i, v in enumerate(vals):
            ax.text(v + xmax * 0.015, i, f"{v:,}", va="center", fontsize=8.5)
    else:
        ax.text(0.5, 0.5, "No override JSON files found in --overrides dir", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Patch Volume by Override File")
    style_ax(ax, "x")

    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Dashboard 3: Speaker & Script Analytics
# ---------------------------------------------------------------------------
def plot_character_analytics(data: dict, out_path: Path) -> None:
    dialogues = data["dialogues"]
    active_voices = data["active_voices"]
    tl_map = data["tl_map"]
    av_tl_map = data["av_tl_map"]

    fig, axes = plt.subplots(2, 2, figsize=(15.5, 9.8), constrained_layout=True)
    fig.suptitle("Trails through Daybreak — Character & Script Analytics", fontsize=15, fontweight="bold")

    # Exclude Narration / generic IDs for cast charts
    def is_named_speaker(sp: str) -> bool:
        return bool(sp) and sp not in {"Narration", "System"} and not sp.startswith("ID:")

    # --- Panel 1: Top 20 Named Speakers (Voiced vs Unvoiced) ---
    ax = axes[0, 0]
    sp_voiced = Counter()
    sp_unvoiced = Counter()
    for d in dialogues:
        sp = d["speaker_en"]
        if not is_named_speaker(sp):
            continue
        if d["is_voiced"]:
            sp_voiced[sp] += 1
        else:
            sp_unvoiced[sp] += 1
    sp_tot = sp_voiced + sp_unvoiced
    top20 = [s for s, _ in sp_tot.most_common(20)]
    if top20:
        y = np.arange(len(top20))
        v_arr = np.array([sp_voiced[s] for s in top20])
        u_arr = np.array([sp_unvoiced[s] for s in top20])
        ax.barh(y, v_arr, color=PALETTE["blue"], label="Voiced")
        ax.barh(y, u_arr, left=v_arr, color=PALETTE["violet"], label="Unvoiced")
        ax.set_yticks(y, top20)
        ax.invert_yaxis()
        ax.set_xlabel("Lines")
        xmax = max((v_arr + u_arr).max(), 1) * 1.15
        ax.set_xlim(0, xmax)
        for i, tot in enumerate(v_arr + u_arr):
            ax.text(tot + xmax * 0.012, i, f"{tot:,}", va="center", fontsize=8)
        ax.legend(loc="lower right")
    ax.set_title("Top 20 Named Speakers (Voiced vs. Unvoiced)")
    style_ax(ax, "x")

    # --- Panel 2: Main Cast x Chapter Heatmap ---
    ax = axes[0, 1]
    top12 = [s for s, _ in sp_tot.most_common(12)]
    ch_cols = [c for c in ["00", "01", "02", "03", "04", "05", "06", "08", "other"]
               if any(d["chapter"] == c for d in dialogues)]
    if top12 and ch_cols:
        mat = np.zeros((len(top12), len(ch_cols)), dtype=int)
        sp_idx = {s: i for i, s in enumerate(top12)}
        ch_idx = {c: j for j, c in enumerate(ch_cols)}
        for d in dialogues:
            i = sp_idx.get(d["speaker_en"])
            j = ch_idx.get(d["chapter"])
            if i is not None and j is not None:
                mat[i, j] += 1
        im = ax.imshow(np.log1p(mat), cmap="magma", aspect="auto")
        ax.set_xticks(np.arange(len(ch_cols)), ch_cols)
        ax.set_yticks(np.arange(len(top12)), top12)
        max_log = np.log1p(mat).max() or 1.0
        for i in range(len(top12)):
            for j in range(len(ch_cols)):
                val = mat[i, j]
                if val > 0:
                    txt_color = "#0F172A" if np.log1p(val) > max_log * 0.65 else PALETTE["text"]
                    ax.text(j, i, f"{val:,}", ha="center", va="center", fontsize=7.5, color=txt_color)
        cbar = fig.colorbar(im, ax=ax, fraction=0.04, pad=0.02)
        cbar.set_label("log(1 + lines)", color=PALETTE["muted"], fontsize=8.5)
    ax.set_title("Main Cast × Chapter Dialogue Heatmap")

    # --- Panel 3: Translation Progress for Top 15 Speakers ---
    ax = axes[1, 0]
    top15 = [s for s, _ in sp_tot.most_common(15)]
    if top15:
        sp_done = Counter(d["speaker_en"] for d in dialogues if d["speaker_en"] in set(top15) and d["id"] in tl_map)
        y = np.arange(len(top15))
        d_arr = np.array([sp_done[s] for s in top15])
        r_arr = np.array([sp_tot[s] - sp_done[s] for s in top15])
        ax.barh(y, d_arr, color=PALETTE["teal"], label="Translated")
        ax.barh(y, r_arr, left=d_arr, color=PALETTE["slate"], label="Remaining")
        ax.set_yticks(y, top15)
        ax.invert_yaxis()
        ax.set_xlabel("Lines")
        xmax = max((d_arr + r_arr).max(), 1) * 1.18
        ax.set_xlim(0, xmax)
        for i, s in enumerate(top15):
            tot = sp_tot[s]
            pct = 100.0 * sp_done[s] / tot if tot else 0.0
            ax.text(tot + xmax * 0.012, i, f"{pct:.0f}%", va="center", fontsize=8)
        ax.legend(loc="lower right")
    ax.set_title("Translation Coverage for Top 15 Speakers")
    style_ax(ax, "x")

    # --- Panel 4: Active Voice Banter Group-Size Distribution ---
    ax = axes[1, 1]
    if active_voices:
        grp_sizes = Counter(av["group_id"] for av in active_voices)
        size_hist = Counter(grp_sizes.values())
        xs = sorted(size_hist.keys())
        ys = [size_hist[k] for k in xs]
        ax.bar([str(k) for k in xs], ys, color=PALETTE["emerald"], width=0.62)
        ax.set_xlabel("Lines per Active Voice Banter Group")
        ax.set_ylabel("Number of Groups")
        ymax = max(ys) * 1.18
        ax.set_ylim(0, ymax)
        for i, v in enumerate(ys):
            ax.text(i, v + ymax * 0.02, f"{v}", ha="center", va="bottom", fontsize=8.5)
        av_done = sum(1 for av in active_voices if (av["group_id"], av["seq_idx"], av["voice_id"]) in av_tl_map)
        ax.text(
            0.97, 0.93,
            f"Groups: {len(grp_sizes):,}\nLines: {len(active_voices):,}\nTranslated: {av_done:,}",
            transform=ax.transAxes, ha="right", va="top", fontsize=9, family="monospace",
            bbox={"boxstyle": "round,pad=0.45", "facecolor": PALETTE["bg"], "edgecolor": PALETTE["grid"]},
        )
    else:
        ax.text(0.5, 0.5, "No active_voices table in daybreak.db", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Active Voice Banter Group Sizes")
    style_ax(ax, "y")

    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Dashboard 4: Translation Fidelity & Length Check
# ---------------------------------------------------------------------------
def plot_translation_fidelity(data: dict, out_path: Path) -> None:
    dialogues = data["dialogues"]
    tl_map = data["tl_map"]
    ov_ids = data["ov_id_to_file"]

    fig, axes = plt.subplots(2, 2, figsize=(15.5, 9.5), constrained_layout=True)
    fig.suptitle("Trails through Daybreak — Translation Fidelity & Length Checks", fontsize=15, fontweight="bold")

    jp_lens, en_lens = [], []
    ch_ratios: dict[str, list[float]] = defaultdict(list)
    ref_ratios = []
    vs_ref_ratios = []
    tag_buckets_tot = Counter()
    tag_buckets_issue = Counter()

    for d in dialogues:
        tl = tl_map.get(d["id"])
        jp_c = len(strip_tags(d["jp_clean"] or d["jp_raw"]))
        ref_c = len(strip_tags(d["en_clean"] or ""))
        if jp_c >= 4 and ref_c > 0:
            r = ref_c / jp_c
            if 0.5 <= r <= 12.0:
                ref_ratios.append(r)

        if not tl:
            continue
        en_c = len(strip_tags(tl.get("en_text") or ""))
        if jp_c > 0 and en_c > 0:
            jp_lens.append(jp_c)
            en_lens.append(en_c)
            if jp_c >= 4:
                ratio = en_c / jp_c
                if 0.5 <= ratio <= 12.0:
                    ch_ratios[d["chapter"]].append(ratio)
            if ref_c >= 10:
                vs_r = en_c / ref_c
                if 0.2 <= vs_r <= 2.5:
                    vs_ref_ratios.append(vs_r)

        tb = min(d["tag_count"], 4)
        tag_buckets_tot[tb] += 1
        if d["id"] in ov_ids or (tl.get("status") or "").lower() == "flagged":
            tag_buckets_issue[tb] += 1

    # --- Panel 1: JP vs EN Character Density (Hexbin) ---
    ax = axes[0, 0]
    if jp_lens:
        jp_arr = np.array(jp_lens)
        en_arr = np.array(en_lens)
        x_lim = np.percentile(jp_arr, 99.2)
        y_lim = np.percentile(en_arr, 99.2)
        hb = ax.hexbin(jp_arr, en_arr, gridsize=38, cmap="viridis", bins="log", mincnt=1, extent=(0, x_lim, 0, y_lim))
        med_ratio = float(np.median(en_arr / np.maximum(jp_arr, 1)))
        xs = np.linspace(0, x_lim, 100)
        ax.plot(xs, xs * med_ratio, color=PALETTE["rose"], linestyle="--", linewidth=1.6, label=f"Median EN/JP = {med_ratio:.2f}x")
        ax.set_xlim(0, x_lim)
        ax.set_ylim(0, y_lim)
        ax.set_xlabel("Japanese Characters (tag-stripped)")
        ax.set_ylabel("Translated English Characters (tag-stripped)")
        ax.legend(loc="upper left")
        cbar = fig.colorbar(hb, ax=ax, fraction=0.04, pad=0.02)
        cbar.set_label("log10(lines)", color=PALETTE["muted"], fontsize=8.5)
    else:
        ax.text(0.5, 0.5, "No translated lines yet", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("JP vs. Translated EN Length Density")
    style_ax(ax, "both")

    # --- Panel 2: EN/JP Expansion Ratio by Chapter ---
    ax = axes[0, 1]
    chs = [c for c in CHAPTER_ORDER if c in ch_ratios and len(ch_ratios[c]) >= 5]
    if chs:
        bp = ax.boxplot(
            [ch_ratios[c] for c in chs],
            tick_labels=[CHAPTER_LABELS.get(c, c) for c in chs],
            patch_artist=True,
            showfliers=False,
            medianprops={"color": PALETTE["amber"], "linewidth": 2},
            whiskerprops={"color": PALETTE["muted"]},
            capprops={"color": PALETTE["muted"]},
        )
        for patch in bp["boxes"]:
            patch.set_facecolor(PALETTE["blue"])
            patch.set_alpha(0.65)
            patch.set_edgecolor(PALETTE["text"])
        if ref_ratios:
            ref_med = float(np.median(ref_ratios))
            ax.axhline(ref_med, color=PALETTE["emerald"], linestyle="--", linewidth=1.5, label=f"Official EN median ({ref_med:.2f}x)")
            ax.legend(loc="upper right")
        ax.tick_params(axis="x", rotation=20)
        ax.set_ylabel("EN Chars / JP Chars")
    else:
        ax.text(0.5, 0.5, "Not enough translated lines yet", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("EN/JP Expansion Ratio by Chapter (Outliers Hidden)")
    style_ax(ax, "y")

    # --- Panel 3: Model EN vs Official Reference EN Ratio ---
    ax = axes[1, 0]
    if vs_ref_ratios:
        arr = np.array(vs_ref_ratios)
        ax.hist(arr, bins=40, color=PALETTE["teal"], edgecolor=PALETTE["bg"], alpha=0.88)
        med = float(np.median(arr))
        ax.axvline(1.0, color=PALETTE["emerald"], linestyle="--", linewidth=1.5, label="Exact parity (1.00x)")
        ax.axvline(med, color=PALETTE["amber"], linestyle="-", linewidth=1.8, label=f"Model median ({med:.2f}x)")
        ax.set_xlabel("Translated EN Length / Official Reference EN Length")
        ax.set_ylabel("Lines")
        ax.legend(loc="upper right")
    else:
        ax.text(0.5, 0.5, "No aligned reference EN lines translated yet", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Pacing Check: Model EN vs. Reference EN Length")
    style_ax(ax, "y")

    # --- Panel 4: Falcom Control-Tag Density vs QA Issue/Override Rate ---
    ax = axes[1, 1]
    buckets = [0, 1, 2, 3, 4]
    b_labels = ["0 tags", "1 tag", "2 tags", "3 tags", "4+ tags"]
    if sum(tag_buckets_tot.values()) > 0:
        rates = [100.0 * tag_buckets_issue[b] / max(tag_buckets_tot[b], 1) for b in buckets]
        counts = [tag_buckets_tot[b] for b in buckets]
        x = np.arange(len(buckets))
        ax.bar(x, rates, color=PALETTE["rose"], width=0.56)
        ax.set_xticks(x, b_labels)
        ax.set_ylabel("Override / Flag Rate (%)")
        ymax = max(max(rates, default=1.0) * 1.24, 1.0)
        ax.set_ylim(0, ymax)
        for i, (r, c) in enumerate(zip(rates, counts)):
            ax.text(i, r + ymax * 0.025, f"{r:.2f}%\n(n={c:,})", ha="center", va="bottom", fontsize=8.3)
    else:
        ax.text(0.5, 0.5, "No translated lines yet", ha="center", va="center", transform=ax.transAxes, color=PALETTE["muted"])
    ax.set_title("Control-Tag Complexity vs. QA/Override Rate")
    style_ax(ax, "y")

    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate 4-panel kuro-tl visual analytics dashboards.")
    ap.add_argument("--db", type=Path, default=Path("db/daybreak.db"), help="Path to daybreak.db")
    ap.add_argument("--tl", type=Path, default=Path("db/translations.db"), help="Path to translations.db")
    ap.add_argument("--overrides", type=Path, default=Path("overrides"), help="Directory containing override *.json files")
    ap.add_argument("--run-log", type=Path, default=Path("run_log.txt"), help="Optional Colab run_log.txt for GPU/CU metrics")
    ap.add_argument("--out-dir", type=Path, default=Path("charts"), help="Output directory for generated PNG charts")
    args = ap.parse_args()

    configure_style()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    log_path = args.run_log if args.run_log and args.run_log.exists() else None
    data = load_data(args.db, args.tl, args.overrides, log_path)

    outputs = [
        (args.out_dir / "01_progress_overview.png", plot_progress_overview),
        (args.out_dir / "02_qa_and_overrides.png", plot_qa_and_overrides),
        (args.out_dir / "03_character_analytics.png", plot_character_analytics),
        (args.out_dir / "04_translation_fidelity.png", plot_translation_fidelity),
    ]
    for path, fn in outputs:
        fn(data, path)
        print(f"[SAVED] {path}")

    vol = data["volume"]
    rs = data.get("run_stats")
    n_tl = len(data["tl_map"]) + len(data["av_tl_map"])
    print("\n=== KURO-TL CORPUS SUMMARY ===")
    print(f"Translated Lines  : {n_tl:,} ({len(data['tl_map']):,} script + {len(data['av_tl_map']):,} active voice)")
    print(f"JP Chars (TL)     : {vol['jp_chars_tl']:,} (avg {vol['jp_chars_tl'] / max(n_tl, 1):.1f} chars/line)")
    print(f"EN Words (TL)     : {vol['en_words_tl']:,} (~{vol['en_words_tl'] / 80_000:.1f} average novels | {vol['en_words_tl'] / 481_103:.2f}x Lord of the Rings)")
    print(f"EN Chars (TL)     : {vol['en_chars_tl']:,}")
    print(f"Manual Overrides  : {vol['total_overrides']:,} across {vol['override_files']} files ({100.0 * vol['total_overrides'] / max(n_tl, 1):.2f}% of corpus)")
    if rs:
        print(f"GPU Compute (L4)  : {rs['active_hours']:.2f}h active ({rs['wall_hours']:.2f}h wall-clock) across {rs['sessions']} sessions | ~{rs['est_cu']:.2f} CU | {rs['median_toks']:.1f} tok/s median")


if __name__ == "__main__":
    main()