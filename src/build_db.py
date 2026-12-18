#!/usr/bin/env python3
"""
Ingest decompiled Trails through Daybreak (.ing scripts + .json tables) into a
local SQLite database and generate a corpus overview visualization.

Run from the kuro-tl repo root:
    uv run python src/build_db.py
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path.cwd()
JP_SCRIPT_DIR = ROOT / "decompiled" / "jp_script.ing"
EN_SCRIPT_DIR = ROOT / "decompiled" / "en_script.ing"
JP_TBL_DIR = ROOT / "decompiled" / "jp_tbl"
EN_TBL_DIR = ROOT / "decompiled" / "en_tbl"
DB_PATH = ROOT / "db" / "daybreak.db"
PLOT_PATH = ROOT / "db" / "daybreak_overview.png"

SCRIPT_SUBDIRS = ("scena", "battle", "cutscene")
DIALOGUE_OPCODES = {"6", "8", "12", "13"}
# Falcom ED9 sentinel speaker IDs (0xFFFE / 0xFFFF = narration / off-screen / radio)
SYSTEM_SPEAKER_IDS = {65534, 65535}

# Match function declarations like `fn EV_00_01_00(...) {`
FN_RE = re.compile(r"^\s*(?:prelude\s+)?fn\s+([A-Za-z0-9_]+)\s*\(")
# Match system[5,X](...) calls (handles optional `1234@` bytecode-offset prefixes)
SYS5_START_RE = re.compile(r"system\[5,(6|8|12|13)\]\(")
# Match preceding voice playback calls
VOICE_CALL_RE = re.compile(r"sound_play_voice(?:3D)?\(\s*\d+\s*,\s*(\d+)")
# Match inline voice tags if present (e.g. #12345V or <#V12345> or v12345)
INLINE_VOICE_RE = re.compile(r"#(\d+)V|<v(\d+)>")
# Strip angle-bracket control/expression/ruby tags for clean text metrics
RUBY_RE = re.compile(r"<R>([^<]*)</R[^>]*>")
TAG_RE = re.compile(r"<[^>]+>")
# Strip trailing costume/model variant annotations from t_name.tbl entries
VARIANT_SUFFIX_RE = re.compile(r"\s*[\(（][^)）]*[\)）]\s*$")


def split_top_level_args(arg_str: str) -> list[str]:
    """Split a call's argument list on commas outside quotes and parentheses."""
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    escape = False
    for ch in arg_str:
        if escape:
            cur.append(ch)
            escape = False
            continue
        if in_str:
            cur.append(ch)
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
        elif ch in "([":
            depth += 1
            cur.append(ch)
        elif ch in ")]":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def unquote_ing_str(token: str) -> str | None:
    """Extract string literal from an Ingert arg (stripping optional `123@` prefix)."""
    m = re.match(r'^(?:\d+@)?("(?:\\.|[^"\\])*")$', token)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return m.group(1)[1:-1]


def strip_tags(text: str) -> str:
    """Remove ED9 markup/expression tags while keeping readable text."""
    text = RUBY_RE.sub(r"\1", text)
    text = TAG_RE.sub("", text)
    return text.strip()


def clean_char_name(name: str) -> str:
    """Strip trailing costume/state annotations like '(Pole Dancer)' from t_name rows."""
    cleaned = VARIANT_SUFFIX_RE.sub("", name.strip()).strip()
    return cleaned or name.strip()


def parse_ing_file(path: Path) -> list[dict]:
    """Extract all system[5,{6,8,12,13}] dialogue/message calls from an .ing file."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    records: list[dict] = []
    current_fn = "<top>"
    fn_call_counts: Counter[str] = Counter()
    recent_voice: tuple[int, int] | None = None  # (line_no, voice_id)

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        fn_m = FN_RE.match(line)
        if fn_m:
            current_fn = fn_m.group(1)
            recent_voice = None

        vm = VOICE_CALL_RE.search(line)
        if vm:
            recent_voice = (i + 1, int(vm.group(1)))

        m = SYS5_START_RE.search(line)
        if not m:
            i += 1
            continue

        opcode = f"5,{m.group(1)}"
        start_line = i + 1
        # Accumulate until the matching closing `);` (handles multi-line calls)
        buf = line[m.end():]
        j = i
        while ");" not in buf and j + 1 < n:
            j += 1
            buf += "\n" + lines[j]
        end_idx = buf.rfind(");")
        arg_str = buf[:end_idx] if end_idx != -1 else buf
        args = split_top_level_args(arg_str)

        speaker_id: int | None = None
        voice_id: int | None = None
        if args:
            first = re.sub(r"^\d+@", "", args[0])
            if re.fullmatch(r"-?\d+", first):
                speaker_id = int(first)

        parts: list[str] = []
        tags: list[str] = []
        k = 1
        while k < len(args):
            tok = args[k]
            s = unquote_ing_str(tok)
            if s is not None:
                # Check for inline voice markers
                iv = INLINE_VOICE_RE.search(s)
                if iv:
                    voice_id = int(iv.group(1) or iv.group(2))
                # Separate pure expression/control strings vs text
                if s.startswith("<#") and s.endswith(">"):
                    tags.append(s)
                else:
                    parts.append(s)
            else:
                clean_tok = re.sub(r"^\d+@", "", tok)
                if clean_tok == "10":
                    parts.append("\n")
                elif clean_tok == "12":
                    parts.append("\n\n")
                elif clean_tok == "11" and k + 1 < len(args):
                    # ED9 inline voice opcode (11, <voice_id>)
                    nxt = re.sub(r"^\d+@", "", args[k + 1])
                    if re.fullmatch(r"\d+", nxt):
                        voice_id = int(nxt)
                        k += 1
                elif clean_tok == "17" and k + 1 < len(args):
                    # ED9 inline item-name interpolation (17, <item_id>)
                    nxt = re.sub(r"^\d+@", "", args[k + 1])
                    parts.append(f"{{item:{nxt}}}")
                    k += 1
                elif clean_tok == "18" and k + 1 < len(args):
                    # Dynamic variable interpolation (e.g. global_work(202))
                    parts.append(f"{{{args[k + 1]}}}")
                    k += 1
            k += 1

        if voice_id is None and recent_voice and (start_line - recent_voice[0]) <= 8:
            voice_id = recent_voice[1]

        raw_text = "".join(parts)
        clean_text = strip_tags(raw_text)
        if clean_text:
            fn_call_counts[current_fn] += 1
            records.append(
                {
                    "fn_name": current_fn,
                    "fn_seq": fn_call_counts[current_fn],
                    "line_no": start_line,
                    "opcode": opcode,
                    "speaker_id": speaker_id,
                    "voice_id": voice_id,
                    "tags": "".join(tags),
                    "raw_text": raw_text,
                    "clean_text": clean_text,
                }
            )
        i = j + 1

    return records


def load_tbl_rows(path: Path, section_name: str | None = None) -> list[dict]:
    if not path.exists():
        return []
    blob = json.loads(path.read_text(encoding="utf-8"))
    for block in blob.get("data", []):
        if section_name is None or block.get("name") == section_name:
            return block.get("data", [])
    return []


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP TABLE IF EXISTS dialogue_fts;
        DROP TABLE IF EXISTS dialogues;
        DROP TABLE IF EXISTS active_voices;
        DROP TABLE IF EXISTS characters;
        DROP TABLE IF EXISTS voice_meta;

        CREATE TABLE characters (
            char_id INTEGER PRIMARY KEY,
            jp_name TEXT,
            en_name TEXT
        );

        CREATE TABLE voice_meta (
            voice_id INTEGER PRIMARY KEY,
            raw_json TEXT
        );

        CREATE TABLE active_voices (
            group_id INTEGER,
            seq_idx INTEGER,
            voice_id INTEGER,
            jp_raw TEXT,
            en_raw TEXT,
            jp_clean TEXT,
            en_clean TEXT,
            jp_chars INTEGER,
            en_words INTEGER,
            PRIMARY KEY (group_id, seq_idx, voice_id)
        );

        CREATE TABLE dialogues (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            file_name TEXT NOT NULL,
            fn_name TEXT NOT NULL,
            fn_seq INTEGER NOT NULL,
            opcode TEXT NOT NULL,
            speaker_id INTEGER,
            speaker_en TEXT,
            voice_id INTEGER,
            is_voiced INTEGER NOT NULL,
            jp_line_no INTEGER,
            en_line_no INTEGER,
            jp_raw TEXT,
            en_raw TEXT,
            jp_clean TEXT,
            en_clean TEXT,
            jp_chars INTEGER NOT NULL,
            en_chars INTEGER NOT NULL,
            en_words INTEGER NOT NULL,
            aligned INTEGER NOT NULL
        );

        CREATE INDEX idx_dialogues_file ON dialogues(category, file_name);
        CREATE INDEX idx_dialogues_speaker ON dialogues(speaker_id);
        CREATE INDEX idx_dialogues_voiced ON dialogues(is_voiced);
        """
    )


def _build_name_map(rows: list[dict]) -> dict[int, str]:
    """
    Map character_id -> canonical name while:
      1. Skipping sentinel IDs (65534/65535) that collide with prop rows.
      2. Keeping the first clean (non-parenthetical) entry per character_id
         so costume/state variants later in t_name.tbl never overwrite the base name.
    """
    raw_map: dict[int, str] = {}
    for row in rows:
        cid = row.get("character_id", row.get("id"))
        if cid is None:
            continue
        cid_int = int(cid)
        if cid_int in SYSTEM_SPEAKER_IDS:
            continue
        name = str(row.get("name", row.get("text", ""))).strip()
        if not name:
            continue
        if cid_int not in raw_map:
            raw_map[cid_int] = name
        else:
            # Only replace if existing had a parenthetical variant and new one doesn't
            existing = raw_map[cid_int]
            if VARIANT_SUFFIX_RE.search(existing) and not VARIANT_SUFFIX_RE.search(name):
                raw_map[cid_int] = name
    return {cid: clean_char_name(name) for cid, name in raw_map.items()}


def populate_characters(conn: sqlite3.Connection) -> dict[int, str]:
    jp_rows = load_tbl_rows(JP_TBL_DIR / "t_name.json", "NameTableData")
    en_rows = load_tbl_rows(EN_TBL_DIR / "t_name.json", "NameTableData")

    jp_map = _build_name_map(jp_rows)
    en_map = _build_name_map(en_rows)

    all_ids = sorted(set(jp_map) | set(en_map))
    conn.executemany(
        "INSERT INTO characters (char_id, jp_name, en_name) VALUES (?, ?, ?)",
        [(cid, jp_map.get(cid, ""), en_map.get(cid, "")) for cid in all_ids],
    )
    return en_map


def populate_active_voices(conn: sqlite3.Connection) -> int:
    jp_rows = load_tbl_rows(JP_TBL_DIR / "t_active_voice.json", "ActiveVoiceTableData")
    en_rows = load_tbl_rows(EN_TBL_DIR / "t_active_voice.json", "ActiveVoiceTableData")

    def key(r: dict) -> tuple[int, int, int]:
        return (int(r.get("id", 0)), int(r.get("int1", 0)), int(r.get("long2", 0)))

    jp_by_k = {key(r): r.get("voice_subtitle", "") for r in jp_rows}
    en_by_k = {key(r): r.get("voice_subtitle", "") for r in en_rows}
    all_keys = sorted(set(jp_by_k) | set(en_by_k))

    batch = []
    for k in all_keys:
        jp_raw = jp_by_k.get(k, "")
        en_raw = en_by_k.get(k, "")
        jp_clean = strip_tags(jp_raw)
        en_clean = strip_tags(en_raw)
        batch.append(
            (
                k[0],
                k[1],
                k[2],
                jp_raw,
                en_raw,
                jp_clean,
                en_clean,
                len(jp_clean.replace("\n", "")),
                len(en_clean.split()),
            )
        )
    conn.executemany(
        """
        INSERT OR REPLACE INTO active_voices
        (group_id, seq_idx, voice_id, jp_raw, en_raw, jp_clean, en_clean, jp_chars, en_words)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        batch,
    )
    return len(batch)


def populate_dialogues(conn: sqlite3.Connection, char_en: dict[int, str]) -> None:
    rows_to_insert = []
    for subdir in SCRIPT_SUBDIRS:
        jp_dir = JP_SCRIPT_DIR / subdir
        en_dir = EN_SCRIPT_DIR / subdir
        if not jp_dir.exists() or not en_dir.exists():
            continue

        jp_files = {p.name: p for p in jp_dir.glob("*.ing")}
        en_files = {p.name: p for p in en_dir.glob("*.ing")}
        shared = sorted(set(jp_files) & set(en_files))

        for fname in shared:
            jp_recs = parse_ing_file(jp_files[fname])
            en_recs = parse_ing_file(en_files[fname])

            jp_by_key = {(r["fn_name"], r["fn_seq"]): r for r in jp_recs}
            en_by_key = {(r["fn_name"], r["fn_seq"]): r for r in en_recs}

            seen_keys = list(jp_by_key.keys())
            for k in en_by_key:
                if k not in jp_by_key:
                    seen_keys.append(k)

            for k in seen_keys:
                jr = jp_by_key.get(k)
                er = en_by_key.get(k)
                ref = jr or er
                spk = ref["speaker_id"]
                if spk in SYSTEM_SPEAKER_IDS:
                    spk_name = "Narration"
                else:
                    spk_name = char_en.get(spk, f"ID:{spk}" if spk is not None else "Unknown")
                vid = (jr["voice_id"] if jr else None) or (er["voice_id"] if er else None)
                jp_clean = jr["clean_text"] if jr else ""
                en_clean = er["clean_text"] if er else ""
                rows_to_insert.append(
                    (
                        subdir,
                        fname,
                        k[0],
                        k[1],
                        ref["opcode"],
                        spk,
                        spk_name,
                        vid,
                        1 if vid is not None else 0,
                        jr["line_no"] if jr else None,
                        er["line_no"] if er else None,
                        jr["raw_text"] if jr else None,
                        er["raw_text"] if er else None,
                        jp_clean,
                        en_clean,
                        len(jp_clean.replace("\n", "")),
                        len(en_clean.replace("\n", "")),
                        len(en_clean.split()),
                        1 if (jr is not None and er is not None) else 0,
                    )
                )

    conn.executemany(
        """
        INSERT INTO dialogues (
            category, file_name, fn_name, fn_seq, opcode, speaker_id, speaker_en,
            voice_id, is_voiced, jp_line_no, en_line_no, jp_raw, en_raw,
            jp_clean, en_clean, jp_chars, en_chars, en_words, aligned
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows_to_insert,
    )

    conn.executescript(
        """
        CREATE VIRTUAL TABLE dialogue_fts USING fts5(
            file_name, speaker_en, jp_clean, en_clean,
            content='dialogues', content_rowid='id'
        );
        INSERT INTO dialogue_fts(dialogue_fts) VALUES('rebuild');
        """
    )


def generate_dashboard(conn: sqlite3.Connection) -> None:
    df = pd.read_sql_query("SELECT * FROM dialogues", conn)
    av_df = pd.read_sql_query("SELECT * FROM active_voices", conn)

    total_lines = len(df) + len(av_df)
    total_jp_chars = int(df["jp_chars"].sum() + av_df["jp_chars"].sum())
    voiced_scena = int(df["is_voiced"].sum())
    aligned_pct = 100.0 * df["aligned"].mean() if len(df) else 0.0

    print("\n=== Trails through Daybreak Corpus Summary ===")
    print(f"Script dialogue rows : {len(df):,}  (aligned JP+EN: {aligned_pct:.1f}%)")
    print(f"Active voice rows    : {len(av_df):,}")
    print(f"Total dialogue rows  : {total_lines:,}")
    print(f"Total JP characters  : {total_jp_chars:,}")
    print(f"Voiced script rows   : {voiced_scena:,} (+ {len(av_df):,} active voice)")
    print("\nBreakdown by category & opcode:")
    print(
        df.groupby(["category", "opcode"])
        .agg(rows=("id", "count"), jp_chars=("jp_chars", "sum"), voiced=("is_voiced", "sum"))
        .to_string()
    )

    fig, axes = plt.subplots(2, 2, figsize=(15, 10))
    fig.suptitle("Trails through Daybreak (Kuro 1) — Dialogue Corpus Overview", fontsize=15, fontweight="bold")

    # Panel 1: Top 15 Speakers by JP Characters (excluding generic 65534/65535)
    spk_df = (
        df[~df["speaker_id"].isin(SYSTEM_SPEAKER_IDS)]
        .groupby("speaker_en")["jp_chars"]
        .sum()
        .sort_values(ascending=False)
        .head(15)
        .iloc[::-1]
    )
    axes[0, 0].barh(spk_df.index, spk_df.values, color="#3b82f6")
    axes[0, 0].set_title("Top 15 Named Speakers (JP Characters)")
    axes[0, 0].set_xlabel("JP Characters")

    # Panel 2: Top 15 Largest Scena Files by JP Characters
    file_df = (
        df[df["category"] == "scena"]
        .groupby("file_name")["jp_chars"]
        .sum()
        .sort_values(ascending=False)
        .head(15)
        .iloc[::-1]
    )
    axes[0, 1].barh(file_df.index, file_df.values, color="#10b981")
    axes[0, 1].set_title("Top 15 Largest Scena Files (JP Characters)")
    axes[0, 1].set_xlabel("JP Characters")

    # Panel 3: Voiced vs Unvoiced Lines (including Active Voice)
    counts = [
        voiced_scena,
        len(av_df),
        len(df) - voiced_scena,
    ]
    labels = ["Voiced Scena", "Active Voice (.tbl)", "Unvoiced Scena"]
    axes[1, 0].bar(labels, counts, color=["#6366f1", "#f59e0b", "#94a3b8"])
    axes[1, 0].set_title("Voiced vs. Unvoiced Dialogue Lines")
    axes[1, 0].set_ylabel("Line Count")
    for idx, val in enumerate(counts):
        axes[1, 0].text(idx, val, f"{val:,}", ha="center", va="bottom", fontsize=9)

    # Panel 4: NISA EN-to-JP Character Length Ratio (aligned dialogue lines >= 10 JP chars)
    ratio_df = df[(df["aligned"] == 1) & (df["jp_chars"] >= 10) & (df["en_chars"] > 0)].copy()
    ratio_df["ratio"] = ratio_df["en_chars"] / ratio_df["jp_chars"]
    clipped = ratio_df["ratio"].clip(upper=6.0)
    axes[1, 1].hist(clipped, bins=40, color="#ec4899", alpha=0.85, edgecolor="white")
    median_r = ratio_df["ratio"].median() if len(ratio_df) else 0
    axes[1, 1].axvline(median_r, color="#111827", linestyle="--", linewidth=1.5, label=f"Median: {median_r:.2f}x")
    axes[1, 1].set_title("NISA EN / JP Character Expansion Ratio")
    axes[1, 1].set_xlabel("EN Chars / JP Chars (clipped at 6.0)")
    axes[1, 1].set_ylabel("Lines")
    axes[1, 1].legend()

    plt.tight_layout(rect=[0, 0, 1, 0.96])
    PLOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(PLOT_PATH, dpi=150)
    print(f"\nSaved SQLite DB : {DB_PATH}")
    print(f"Saved dashboard : {PLOT_PATH}")
    print("Inspect interactively with:")
    print(f"  uv run datasette {DB_PATH}")
    print(f"  visidata {DB_PATH}")


def main() -> None:
    global DB_PATH, PLOT_PATH
    ap = argparse.ArgumentParser(
        description="Ingest decompiled .ing scripts and .tbl JSONs into db/daybreak.db."
    )
    ap.add_argument("--db", default=DB_PATH, type=Path, help="Output corpus SQLite DB (default: db/daybreak.db)")
    ap.add_argument("--plot", default=PLOT_PATH, type=Path, help="Output overview chart PNG (default: db/daybreak_overview.png)")
    ap.add_argument("--no-plot", action="store_true", help="Skip generating the matplotlib overview PNG")
    args = ap.parse_args()

    DB_PATH = args.db
    PLOT_PATH = args.plot

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    try:
        init_db(conn)
        char_en = populate_characters(conn)
        populate_active_voices(conn)
        populate_dialogues(conn, char_en)
        conn.commit()
        if not args.no_plot:
            generate_dashboard(conn)
        else:
            print(f"Saved SQLite DB : {DB_PATH}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()