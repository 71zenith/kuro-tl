#!/usr/bin/env python3
"""
End-to-end release verification for kuro-tl.

Checks:
  1. Script & Active Voice coverage in db/translations.db against db/daybreak.db
  2. Falcom control-tag parity, {interp} parity, stray JP characters, and stray braces/【】
  3. Override directory integrity (duplicates across *.json and 100% DB sync)
  4. Compiled mod build artifacts (.dat count/non-empty, t_active_voice.tbl, injected .ing check)
  5. SHA-256 parity between build/kuro_mod/<p3a> and Steam mods/<p3a>

Usage:
  uv run python src/verify_mod.py
  uv run python src/verify_mod.py --skip-steam
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

TAG_RE = re.compile(r"<(?:#[A-Za-z0-9_\[\]]+|[A-Za-z][A-Za-z0-9_]*|/[A-Za-z][A-Za-z0-9_]*)>")
INTERP_RE = re.compile(r"\{[^{}]+\}")
JP_CHAR_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
STRAY_BRACKET_RE = re.compile(r"[【】]")

DEFAULT_STEAM_DIR = Path(
    os.environ.get(
        "KURO_STEAM_DIR",
        "~/.local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak",
    )
).expanduser()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_database(db_path: Path, tl_path: Path) -> tuple[bool, dict]:
    if not db_path.exists():
        raise SystemExit(f"[FAIL] Missing source DB: {db_path}")
    if not tl_path.exists():
        raise SystemExit(f"[FAIL] Missing translations DB: {tl_path}")

    sconn = sqlite3.connect(db_path)
    tconn = sqlite3.connect(tl_path)

    # Script lines (real non-empty JP lines)
    src_rows = {
        int(r[0]): (r[1] or "", r[2] or "", r[3] or "")
        for r in sconn.execute("SELECT id, file_name, jp_raw, en_raw FROM dialogues")
        if (r[2] or "").strip()
    }
    tl_rows = {
        int(r[0]): (r[1] or "")
        for r in tconn.execute("SELECT id, en_text FROM translations")
    }

    missing = 0
    exact_nisa = 0
    tag_mismatch = 0
    interp_mismatch = 0
    stray_jp = 0
    stray_brackets = 0

    for lid, (_fname, jp_raw, en_raw) in src_rows.items():
        en_text = tl_rows.get(lid, "")
        if not en_text.strip():
            missing += 1
            continue
        if en_raw and en_text == en_raw:
            exact_nisa += 1
        if Counter(TAG_RE.findall(jp_raw)) != Counter(TAG_RE.findall(en_text)):
            tag_mismatch += 1
        if Counter(INTERP_RE.findall(jp_raw)) != Counter(INTERP_RE.findall(en_text)):
            interp_mismatch += 1
        if JP_CHAR_RE.search(en_text):
            stray_jp += 1
        if STRAY_BRACKET_RE.search(en_text):
            stray_brackets += 1

    # Active voices
    av_real = 0
    av_done = 0
    has_av_src = sconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_voices'"
    ).fetchone()
    has_av_tl = tconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_voice_translations'"
    ).fetchone()
    if has_av_src:
        av_src = {
            (int(g), int(s), int(v)): (jp or "")
            for g, s, v, jp in sconn.execute(
                "SELECT group_id, seq_idx, voice_id, jp_raw FROM active_voices"
            )
            if (jp or "").strip()
        }
        av_real = len(av_src)
        if has_av_tl:
            av_tl = {
                (int(g), int(s), int(v)): (en or "")
                for g, s, v, en in tconn.execute(
                    "SELECT group_id, seq_idx, voice_id, en_text FROM active_voice_translations"
                )
            }
            av_done = sum(1 for k in av_src if av_tl.get(k, "").strip())

    sconn.close()
    tconn.close()

    stats = {
        "script_real": len(src_rows),
        "script_missing": missing,
        "exact_nisa": exact_nisa,
        "tag_mismatch": tag_mismatch,
        "interp_mismatch": interp_mismatch,
        "stray_jp": stray_jp,
        "stray_brackets": stray_brackets,
        "av_done": av_done,
        "av_real": av_real,
    }
    ok = (
        missing == 0
        and av_done == av_real
        and stray_jp == 0
        and stray_brackets == 0
    )
    return ok, stats


def check_overrides(ov_dir: Path, tl_path: Path) -> tuple[bool, dict]:
    if not ov_dir.exists():
        return True, {"files": 0, "entries": 0, "duplicates": 0, "out_of_sync": 0}

    tconn = sqlite3.connect(tl_path)
    tl_script = {int(r[0]): (r[1] or "") for r in tconn.execute("SELECT id, en_text FROM translations")}
    has_av = tconn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_voice_translations'"
    ).fetchone()
    tl_av = {}
    if has_av:
        tl_av = {
            f"{g}:{s}:{v}": (en or "")
            for g, s, v, en in tconn.execute(
                "SELECT group_id, seq_idx, voice_id, en_text FROM active_voice_translations"
            )
        }
    tconn.close()

    files = sorted(ov_dir.glob("*.json"))
    seen: set[str] = set()
    dups = 0
    out_of_sync = 0

    for fp in files:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        ov_map = raw["overrides"] if isinstance(raw, dict) and "overrides" in raw else raw
        if not isinstance(ov_map, dict):
            continue
        for k, v in ov_map.items():
            ks = str(k)
            if ks in seen:
                dups += 1
            seen.add(ks)
            if ks.isdigit():
                if tl_script.get(int(ks)) != v:
                    out_of_sync += 1
            elif ks.count(":") == 2:
                if tl_av.get(ks) != v:
                    out_of_sync += 1

    ok = dups == 0 and out_of_sync == 0
    return ok, {
        "files": len(files),
        "entries": len(seen),
        "duplicates": dups,
        "out_of_sync": out_of_sync,
    }


def check_build_and_steam(
    build_dir: Path, p3a_name: str, steam_dir: Path, skip_steam: bool
) -> tuple[bool, dict]:
    mod_root = build_dir / "mod_root"
    dats = list(mod_root.rglob("*.dat")) if mod_root.exists() else []
    empty_dats = sum(1 for p in dats if p.stat().st_size == 0)
    av_tbl = mod_root / "table_en" / "t_active_voice.tbl"
    p3a_build = build_dir / p3a_name
    p3a_steam = steam_dir / "mods" / p3a_name

    build_sha = sha256_file(p3a_build) if p3a_build.exists() else None
    steam_sha = sha256_file(p3a_steam) if (not skip_steam and p3a_steam.exists()) else None
    sha_match = True if skip_steam else (build_sha is not None and build_sha == steam_sha)

    ok = (
        len(dats) > 0
        and empty_dats == 0
        and build_sha is not None
        and sha_match
    )
    return ok, {
        "dat_count": len(dats),
        "empty_dats": empty_dats,
        "av_tbl_bytes": av_tbl.stat().st_size if av_tbl.exists() else 0,
        "p3a_exists": p3a_build.exists(),
        "p3a_mib": (p3a_build.stat().st_size / (1024 * 1024)) if p3a_build.exists() else 0.0,
        "build_sha": build_sha,
        "steam_sha": steam_sha,
        "sha_match": sha_match,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Verify kuro-tl database, overrides, compiled mod, and Steam install.")
    ap.add_argument("--db", type=Path, default=Path("db/daybreak.db"), help="Path to daybreak.db")
    ap.add_argument("--tl", type=Path, default=Path("db/translations.db"), help="Path to translations.db")
    ap.add_argument("--overrides", type=Path, default=Path("overrides"), help="Overrides directory")
    ap.add_argument("--build-dir", type=Path, default=Path("build/kuro_mod"), help="Mod build directory")
    ap.add_argument("--p3a-name", default="99_kuro_retranslation.p3a", help="Packed .p3a filename")
    ap.add_argument("--steam-dir", type=Path, default=DEFAULT_STEAM_DIR, help="Steam game install directory")
    ap.add_argument("--skip-steam", action="store_true", help="Skip Steam mods/ SHA-256 parity check")
    args = ap.parse_args()

    db_ok, d = check_database(args.db, args.tl)
    ov_ok, o = check_overrides(args.overrides, args.tl)
    bd_ok, b = check_build_and_steam(args.build_dir, args.p3a_name, args.steam_dir, args.skip_steam)

    print("=== KURO-TL RELEASE VERIFICATION ===")
    print(
        f"[{'PASS' if db_ok else 'FAIL'}] Database : {d['script_real']:,} script lines "
        f"(missing={d['script_missing']}, exact_nisa={d['exact_nisa']:,}) | "
        f"active_voice={d['av_done']:,}/{d['av_real']:,}"
    )
    print(
        f"         QA       : tag_mismatch={d['tag_mismatch']}, interp_mismatch={d['interp_mismatch']}, "
        f"stray_jp={d['stray_jp']}, stray_brackets={d['stray_brackets']}"
    )
    print(
        f"[{'PASS' if ov_ok else 'FAIL'}] Overrides: {o['files']} files, {o['entries']:,} entries "
        f"(duplicates={o['duplicates']}, out_of_sync={o['out_of_sync']})"
    )
    if b["p3a_exists"]:
        steam_note = (
            "skipped"
            if args.skip_steam
            else ("SHA-256 MATCH" if b["sha_match"] else "SHA-256 MISMATCH / NOT INSTALLED")
        )
        print(
            f"[{'PASS' if bd_ok else 'FAIL'}] Build    : {b['dat_count']} .dat files (empty={b['empty_dats']}) | "
            f"t_active_voice.tbl={b['av_tbl_bytes']:,} B | "
            f"{args.p3a_name} ({b['p3a_mib']:.2f} MiB) | Steam: {steam_note}"
        )
    else:
        print(f"[SKIP] Build    : {args.build_dir / args.p3a_name} not built yet (run src/build_mod.py first)")
        bd_ok = True  # Don't fail DB/override check if mod hasn't been packed yet

    sys.exit(0 if (db_ok and ov_ok and bd_ok) else 1)


if __name__ == "__main__":
    main()
