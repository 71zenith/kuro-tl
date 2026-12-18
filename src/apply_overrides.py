#!/usr/bin/env python3
"""Safely apply audited script AND active-voice override JSONs to db/translations.db.

Automatically detects and applies both:
  - Script dialogue overrides (integer row IDs -> `translations` table)
  - Active Voice overrides (`"gid:seq:vid"` keys or `"table": "active_voice_translations"`
    -> `active_voice_translations` table)

Usage:
    uv run python src/apply_overrides.py --overrides overrides/
    uv run python src/apply_overrides.py overrides/ch04_overrides.json overrides/active_voice_overrides.json
    uv run python src/apply_overrides.py --overrides overrides/ --dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

TAG_RE = re.compile(
    r"<(?:[Kk]|KL|KR|C\d+|S\d+|s\d+|E\d+|/?B|[wW]\d+|#[^>]+)>|\{(?:item:[^}]+|global_work\([^)]+\))\}"
)
JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
BAD_COLOR_END_RE = re.compile(r"</C\d+>")
AV_KEY_RE = re.compile(r"^(\d+):(\d+):(\d+)$")


def load_override_files(
    paths: list[Path],
) -> tuple[dict[int, str], dict[tuple[int, int, int], str], list[str]]:
    script_ov: dict[int, str] = {}
    av_ov: dict[tuple[int, int, int], str] = {}
    owners_s: dict[int, str] = {}
    owners_a: dict[tuple[int, int, int], str] = {}
    warnings: list[str] = []

    for fp in paths:
        if not fp.exists():
            raise SystemExit(f"Overrides file not found: {fp}")
        raw = json.loads(fp.read_text(encoding="utf-8"))
        is_av_file = isinstance(raw, dict) and raw.get("table") == "active_voice_translations"
        ov_map = raw["overrides"] if isinstance(raw, dict) and "overrides" in raw else raw
        if not isinstance(ov_map, dict):
            raise SystemExit(f"Invalid overrides JSON format in {fp}")

        for k, v in ov_map.items():
            ks = str(k).strip()
            m_av = AV_KEY_RE.match(ks)
            if is_av_file or m_av:
                if not m_av:
                    raise SystemExit(f"Invalid active-voice key {ks!r} in {fp} (expected 'gid:seq:vid')")
                key = (int(m_av.group(1)), int(m_av.group(2)), int(m_av.group(3)))
                if key in av_ov and av_ov[key] != str(v):
                    warnings.append(f"Duplicate AV {ks}: {owners_a[key]} -> overridden by {fp.name}")
                av_ov[key] = str(v)
                owners_a[key] = fp.name
            else:
                row_id = int(ks)
                if row_id in script_ov and script_ov[row_id] != str(v):
                    warnings.append(f"Duplicate #{row_id}: {owners_s[row_id]} -> overridden by {fp.name}")
                script_ov[row_id] = str(v)
                owners_s[row_id] = fp.name

    return script_ov, av_ov, warnings


def validate_overrides(
    script_ov: dict[int, str],
    av_ov: dict[tuple[int, int, int], str],
    src_db: Path,
) -> list[str]:
    errors: list[str] = []
    jp_script: dict[int, str] = {}
    jp_av: dict[tuple[int, int, int], str] = {}

    if src_db.exists():
        sconn = sqlite3.connect(src_db)
        if script_ov:
            ids = sorted(script_ov.keys())
            for i in range(0, len(ids), 500):
                chunk = ids[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                for r in sconn.execute(f"SELECT id, jp_raw FROM dialogues WHERE id IN ({ph})", chunk):
                    jp_script[int(r[0])] = r[1] or ""
        if av_ov:
            has_av = sconn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_voices'"
            ).fetchone()
            if has_av:
                for gid, seq, vid, jp in sconn.execute(
                    "SELECT group_id, seq_idx, voice_id, jp_raw FROM active_voices"
                ):
                    jp_av[(int(gid), int(seq), int(vid))] = jp or ""
        sconn.close()

    def check_one(label: str, en_text: str, jp_raw: str | None) -> None:
        if not en_text or not en_text.strip():
            errors.append(f"{label}: empty translation")
            return
        if JP_CHAR_RE.search(en_text):
            errors.append(f"{label}: Japanese character leak -> {en_text!r}")
        if BAD_COLOR_END_RE.search(en_text):
            errors.append(f"{label}: invalid closing color tag </C*> -> {en_text!r}")
        if en_text.count("<B>") != en_text.count("</B>"):
            errors.append(f"{label}: unbalanced <B>/</B> tags -> {en_text!r}")
        if jp_raw is not None:
            exp_tags = Counter(TAG_RE.findall(jp_raw))
            got_tags = Counter(TAG_RE.findall(en_text))
            if exp_tags != got_tags:
                errors.append(f"{label}: Falcom tag mismatch exp={dict(exp_tags)} got={dict(got_tags)}")

    for row_id, en_text in sorted(script_ov.items()):
        check_one(f"#{row_id}", en_text, jp_script.get(row_id))
    for k, en_text in sorted(av_ov.items()):
        check_one(f"AV {k[0]}:{k[1]}:{k[2]}", en_text, jp_av.get(k))

    return errors


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Apply audited script and active-voice override JSONs to db/translations.db."
    )
    ap.add_argument("files", nargs="*", help="One or more override JSON files")
    ap.add_argument(
        "--overrides", "--dir", dest="ov_path", type=Path, default=None,
        help="Override JSON file or directory of *.json files (applied in sorted order)",
    )
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    ap.add_argument("--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db")
    ap.add_argument("--no-backup", action="store_true", help="Skip automatic .bak backup")
    ap.add_argument("--force", action="store_true", help="Apply even if tag/sanity validation reports errors")
    ap.add_argument("--dry-run", action="store_true", help="Validate and preview changes without modifying DB")
    args = ap.parse_args()

    file_paths: list[Path] = []
    if args.ov_path:
        if args.ov_path.is_dir():
            file_paths.extend(sorted(args.ov_path.glob("*.json")))
        elif args.ov_path.is_file():
            file_paths.append(args.ov_path)
        else:
            raise SystemExit(f"Overrides path not found: {args.ov_path}")
    file_paths.extend(Path(p) for p in args.files)

    if not file_paths:
        default_dir = Path("overrides")
        if default_dir.is_dir() and any(default_dir.glob("*.json")):
            file_paths.extend(sorted(default_dir.glob("*.json")))
        else:
            raise SystemExit("Provide override JSON file(s) or --overrides overrides/")
    if not args.tl.exists():
        raise SystemExit(f"Database not found: {args.tl}")

    script_ov, av_ov, dup_warnings = load_override_files(file_paths)
    print(
        f"Loaded {len(script_ov)} script + {len(av_ov)} active-voice overrides "
        f"from {len(file_paths)} file(s): {', '.join(p.name for p in file_paths)}"
    )
    for w in dup_warnings:
        print(f"  WARN: {w}")

    val_errors = validate_overrides(script_ov, av_ov, args.db)
    if val_errors:
        print(f"VALIDATION FAILED ({len(val_errors)} issue(s)):")
        for err in val_errors[:30]:
            print(f"  - {err}")
        if not args.force:
            raise SystemExit("Aborting before DB write. Fix issues or pass --force to override.")
        print("Proceeding anyway due to --force.")

    if not args.dry_run and not args.no_backup:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak_path = args.tl.with_name(f"{args.tl.name}.{ts}.bak")
        shutil.copy2(args.tl, bak_path)
        print(f"Backup created: {bak_path}")

    conn = sqlite3.connect(args.tl)
    cur = conn.cursor()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # --- Apply script overrides ---
    existing_ids = {r[0] for r in cur.execute("SELECT id FROM translations")}
    missing_from_db = [rid for rid in script_ov if rid not in existing_ids]
    src_meta: dict[int, tuple[str, str, str]] = {}
    if missing_from_db and args.db.exists():
        src_conn = sqlite3.connect(args.db)
        for i in range(0, len(missing_from_db), 500):
            chunk = missing_from_db[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for r in src_conn.execute(
                f"SELECT id, category, file_name, fn_name FROM dialogues WHERE id IN ({ph})", chunk
            ):
                src_meta[int(r[0])] = (r[1], r[2], r[3])
        src_conn.close()

    s_upd = s_ins = s_skip = 0
    for row_id, en_text in sorted(script_ov.items()):
        if row_id in existing_ids:
            if not args.dry_run:
                cur.execute(
                    "UPDATE translations SET en_text=?, status='ok', qa_notes='audited_fix', updated_at=? WHERE id=?",
                    (en_text, now_iso, row_id),
                )
            s_upd += 1
        elif row_id in src_meta:
            cat, fname, fn = src_meta[row_id]
            if not args.dry_run:
                cur.execute(
                    "INSERT INTO translations (id, category, file_name, fn_name, en_text, status, qa_notes, model, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'ok', 'audited_fix', 'audited_override', ?)",
                    (row_id, cat, fname, fn, en_text, now_iso),
                )
            s_ins += 1
        else:
            s_skip += 1

    # --- Apply active-voice overrides ---
    av_applied = 0
    if av_ov:
        if not args.dry_run:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS active_voice_translations (
                    group_id INTEGER,
                    seq_idx INTEGER,
                    voice_id INTEGER,
                    en_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ok',
                    qa_notes TEXT DEFAULT '',
                    model TEXT DEFAULT '',
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (group_id, seq_idx, voice_id)
                )
                """
            )
            cur.executemany(
                "INSERT OR REPLACE INTO active_voice_translations "
                "(group_id, seq_idx, voice_id, en_text, status, qa_notes, model, updated_at) "
                "VALUES (?, ?, ?, ?, 'ok', 'audited_fix', 'audited_override', ?)",
                [(g, s, v, txt, now_iso) for (g, s, v), txt in sorted(av_ov.items())],
            )
        av_applied = len(av_ov)

    if not args.dry_run:
        conn.commit()
    conn.close()

    mode = "DRY RUN" if args.dry_run else "APPLIED"
    print(
        f"[{mode}] script: updated={s_upd}, inserted={s_ins}, skipped={s_skip} | "
        f"active_voice: applied={av_applied}"
    )


if __name__ == "__main__":
    main()