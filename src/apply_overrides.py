#!/usr/bin/env python3
"""Safely apply audited translation overrides (single file, multiple files, or --dir) to db/translations.db."""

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
    r"<(?:[Kk]|KL|KR|C\d+|S\d+|E\d+|/?B|[wW]\d+|#[^>]+)>|\{(?:item:[^}]+|global_work\([^)]+\))\}"
)
JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
BAD_COLOR_END_RE = re.compile(r"</C\d+>")


def load_override_files(paths: list[Path]) -> tuple[dict[int, str], list[str]]:
    merged: dict[int, str] = {}
    owners: dict[int, str] = {}
    warnings: list[str] = []

    for fp in paths:
        if not fp.exists():
            raise SystemExit(f"Overrides file not found: {fp}")
        raw = json.loads(fp.read_text(encoding="utf-8"))
        ov_map = raw["overrides"] if isinstance(raw, dict) and "overrides" in raw else raw
        if not isinstance(ov_map, dict):
            raise SystemExit(f"Invalid overrides JSON format in {fp}")
        for k, v in ov_map.items():
            row_id = int(k)
            if row_id in merged and merged[row_id] != v:
                warnings.append(f"Duplicate #{row_id}: {owners[row_id]} -> overridden by {fp.name}")
            merged[row_id] = str(v)
            owners[row_id] = fp.name

    return merged, warnings


def validate_overrides(
    overrides: dict[int, str],
    src_db: Path,
) -> list[str]:
    errors: list[str] = []
    jp_raw_map: dict[int, str] = {}

    if src_db.exists():
        sconn = sqlite3.connect(src_db)
        ids = sorted(overrides.keys())
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for r in sconn.execute(f"SELECT id, jp_raw FROM dialogues WHERE id IN ({ph})", chunk):
                jp_raw_map[int(r[0])] = r[1] or ""
        sconn.close()

    for row_id, en_text in sorted(overrides.items()):
        if not en_text or not en_text.strip():
            errors.append(f"#{row_id}: empty translation")
            continue
        if JP_CHAR_RE.search(en_text):
            errors.append(f"#{row_id}: Japanese character leak -> {en_text!r}")
        if BAD_COLOR_END_RE.search(en_text):
            errors.append(f"#{row_id}: invalid closing color tag </C*> -> {en_text!r}")
        if en_text.count("<B>") != en_text.count("</B>"):
            errors.append(f"#{row_id}: unbalanced <B>/</B> tags -> {en_text!r}")
        if row_id in jp_raw_map:
            exp_tags = Counter(TAG_RE.findall(jp_raw_map[row_id]))
            got_tags = Counter(TAG_RE.findall(en_text))
            if exp_tags != got_tags:
                errors.append(
                    f"#{row_id}: Falcom tag mismatch exp={dict(exp_tags)} got={dict(got_tags)}"
                )

    return errors


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Apply audited override JSON file(s) or directory to db/translations.db."
    )
    ap.add_argument("overrides", nargs="*", help="One or more override JSON files")
    ap.add_argument("--dir", dest="ov_dir", type=Path, default=None, help="Directory of *.json override files to apply in sorted order")
    ap.add_argument("--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db")
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db (for tag validation and inserting missing rows)")
    ap.add_argument("--no-backup", action="store_true", help="Skip automatic .bak backup")
    ap.add_argument("--force", action="store_true", help="Apply even if pre-write tag/sanity validation reports errors")
    ap.add_argument("--dry-run", action="store_true", help="Validate and preview changes without modifying translations.db")
    args = ap.parse_args()

    file_paths: list[Path] = []
    if args.ov_dir:
        if not args.ov_dir.is_dir():
            raise SystemExit(f"Overrides directory not found: {args.ov_dir}")
        file_paths.extend(sorted(args.ov_dir.glob("*.json")))
    file_paths.extend(Path(p) for p in args.overrides)

    if not file_paths:
        raise SystemExit("Provide at least one override JSON file or --dir overrides/")
    if not args.tl.exists():
        raise SystemExit(f"Database not found: {args.tl}")

    overrides, dup_warnings = load_override_files(file_paths)
    print(f"Loaded {len(overrides)} overrides from {len(file_paths)} file(s): {', '.join(p.name for p in file_paths)}")
    for w in dup_warnings:
        print(f"  WARN: {w}")

    val_errors = validate_overrides(overrides, args.db)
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

    existing_ids = {r[0] for r in cur.execute("SELECT id FROM translations")}
    missing_from_db = [row_id for row_id in overrides if row_id not in existing_ids]

    src_meta: dict[int, tuple[str, str, str]] = {}
    if missing_from_db and args.db.exists():
        src_conn = sqlite3.connect(args.db)
        for i in range(0, len(missing_from_db), 500):
            chunk = missing_from_db[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for r in src_conn.execute(
                f"SELECT id, category, file_name, fn_name FROM dialogues WHERE id IN ({ph})",
                chunk,
            ):
                src_meta[int(r[0])] = (r[1], r[2], r[3])
        src_conn.close()

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    updated = 0
    inserted = 0
    skipped = 0

    for row_id, en_text in sorted(overrides.items()):
        if row_id in existing_ids:
            if not args.dry_run:
                cur.execute(
                    "UPDATE translations "
                    "SET en_text = ?, status = 'ok', qa_notes = 'audited_fix', updated_at = ? "
                    "WHERE id = ?",
                    (en_text, now_iso, row_id),
                )
            updated += 1
        elif row_id in src_meta:
            cat, fname, fn = src_meta[row_id]
            if not args.dry_run:
                cur.execute(
                    "INSERT INTO translations (id, category, file_name, fn_name, en_text, status, qa_notes, model, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'ok', 'audited_fix', 'audited_override', ?)",
                    (row_id, cat, fname, fn, en_text, now_iso),
                )
            inserted += 1
        else:
            skipped += 1

    if not args.dry_run:
        conn.commit()
    conn.close()

    mode = "DRY RUN" if args.dry_run else "APPLIED"
    print(f"[{mode}] overrides={len(overrides)} | updated={updated} | inserted={inserted} | skipped={skipped}")


if __name__ == "__main__":
    main()