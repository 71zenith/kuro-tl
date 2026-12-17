#!/usr/bin/env python3
"""
Incremental one-command mod builder for Trails through Daybreak.

Reads db/translations.db (+ optional db/overrides.json), injects translated
dialogue into modified .ing files, hashes each .ing so Ingert ONLY recompiles
files that changed since the last build, optionally patches t_active_voice.tbl,
packs 99_kuro_retranslation.p3a, and installs to Steam's mods/ folder.

Usage (from repo root):
    uv run python src/build_mod.py --install
    uv run python src/build_mod.py --wrap-width 0 --install
    uv run python src/build_mod.py --include-active-voice --install
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

# Import inject_ing from the same src/ directory
sys.path.insert(0, str(Path(__file__).resolve().parent))
import inject_ing

DEFAULT_STEAM_DIR = (
    Path.home()
    / ".local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak"
)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def patch_active_voice_tbl(
    tl_db: Path,
    en_tbl_json: Path,
    out_tbl_path: Path,
    kuro_tools_dir: Path,
) -> int:
    """Patch t_active_voice.json with translated active_voice rows and compile to .tbl."""
    conn = sqlite3.connect(tl_db)
    av_map: dict[tuple[int, int, int], str] = {}
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "active_voice_translations" in tables:
            for gid, seq, vid, en_text in conn.execute(
                """
                SELECT group_id, seq_idx, voice_id, en_text
                FROM active_voice_translations
                WHERE en_text IS NOT NULL AND TRIM(en_text) != ''
                """
            ):
                av_map[(int(gid), int(seq), int(vid))] = inject_ing.normalize_for_ed9(
                    str(en_text)
                )
    finally:
        conn.close()

    if not av_map:
        print("Active voice: 0 translated rows in DB (skipping t_active_voice.tbl)")
        return 0

    if not en_tbl_json.exists():
        print(f"[WARN] Missing {en_tbl_json}; skipping active voice patch.")
        return 0

    blob = json.loads(en_tbl_json.read_text(encoding="utf-8"))
    patched = 0
    for block in blob.get("data", []):
        if block.get("name") == "ActiveVoiceTableData":
            for row in block.get("data", []):
                k = (int(row.get("id", 0)), int(row.get("int1", 0)), int(row.get("long2", 0)))
                if k in av_map:
                    row["voice_subtitle"] = av_map[k]
                    patched += 1

    tmp_json = out_tbl_path.with_suffix(".json")
    tmp_json.parent.mkdir(parents=True, exist_ok=True)
    tmp_json.write_text(json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8")

    json2tbl = kuro_tools_dir / "json2tbl.py"
    if not json2tbl.exists():
        print(f"[WARN] Missing {json2tbl}; wrote patched JSON to {tmp_json} only.")
        return 0

    subprocess.run(
        [sys.executable, str(json2tbl), str(tmp_json)],
        check=True,
    )
    generated_tbl = tmp_json.with_suffix(".tbl")
    if generated_tbl.exists() and generated_tbl != out_tbl_path:
        shutil.move(str(generated_tbl), str(out_tbl_path))
    tmp_json.unlink(missing_ok=True)
    print(f"Active voice: patched {patched:,} rows -> {out_tbl_path}")
    return patched


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Incrementally inject, compile, pack, and install Trails through Daybreak mod."
    )
    parser.add_argument(
        "--tl-db",
        default=Path("db/translations.db"),
        type=Path,
        help="Path to translations SQLite DB (default: db/translations.db)",
    )
    parser.add_argument(
        "--overrides",
        default=Path("db/overrides.json"),
        type=Path,
        help="Optional manual overrides JSON (default: db/overrides.json if present)",
    )
    parser.add_argument(
        "--db",
        default=Path("db/daybreak.db"),
        type=Path,
        help="Path to corpus SQLite DB (default: db/daybreak.db)",
    )
    parser.add_argument(
        "--en-dir",
        default=Path("decompiled/en_script.ing"),
        type=Path,
        help="Decompiled English .ing root (default: decompiled/en_script.ing)",
    )
    parser.add_argument(
        "--build-dir",
        default=Path("build/kuro_mod"),
        type=Path,
        help="Incremental build workspace (default: build/kuro_mod)",
    )
    parser.add_argument(
        "--p3a-name",
        default="99_kuro_retranslation.p3a",
        help="Output .p3a archive filename (bare name, no slashes)",
    )
    parser.add_argument(
        "--wrap-width",
        default=64,
        type=int,
        help="Soft-wrap width in visible chars (default: 64; 0 to disable)",
    )
    parser.add_argument(
        "--include-active-voice",
        action="store_true",
        help="Also patch and bundle table_en/t_active_voice.tbl via KuroTools/json2tbl.py",
    )
    parser.add_argument(
        "--force-recompile",
        action="store_true",
        help="Ignore .ing hash cache and recompile all modified scripts",
    )
    parser.add_argument(
        "--install",
        action="store_true",
        help="Copy packed .p3a directly into Steam's Daybreak mods/ directory",
    )
    parser.add_argument(
        "--steam-dir",
        default=DEFAULT_STEAM_DIR,
        type=Path,
        help="Path to Trails through Daybreak Steam install directory",
    )
    args = parser.parse_args()

    if "/" in args.p3a_name:
        raise SystemExit("--p3a-name must be a bare filename (p3a_archive.py mangles slashes)")

    if not args.tl_db.exists():
        raise SystemExit(f"Missing {args.tl_db}. Pull it first with: rclone copy gdrive:kuro-tl/translations.db db/")

    ingert_bin = Path("tools/Ingert/target/release/ingert")
    p3a_script = Path("tools/kuro_dlc_tool/p3a_archive.py")
    if not ingert_bin.exists():
        raise SystemExit(f"Missing Ingert binary at {ingert_bin}")
    if not p3a_script.exists():
        raise SystemExit(f"Missing p3a_archive.py at {p3a_script}")

    overrides = args.overrides if args.overrides and args.overrides.exists() else None
    translations = inject_ing.load_translations(args.tl_db, overrides)
    if not translations:
        raise SystemExit(f"No translations found in {args.tl_db}")

    grouped = inject_ing.fetch_db_rows(args.db, sorted(translations.keys()))
    print(f"Loaded {len(translations):,} translated lines across {len(grouped)} .ing file(s)")

    ing_out_root = args.build_dir / "ing"
    mod_root = args.build_dir / "mod_root"
    hash_cache_path = args.build_dir / ".ing_hashes.json"
    hash_cache: dict[str, str] = (
        json.loads(hash_cache_path.read_text(encoding="utf-8"))
        if hash_cache_path.exists() and not args.force_recompile
        else {}
    )

    compiled_cnt = 0
    cached_cnt = 0
    total_injected = 0
    total_warnings = 0

    for (category, file_name), target_rows in sorted(grouped.items()):
        src_path = args.en_dir / category / file_name
        if not src_path.exists():
            print(f"[WARN] Missing source .ing: {src_path}")
            continue

        new_content, stats = inject_ing.inject_file(
            src_path=src_path,
            target_rows=target_rows,
            translations=translations,
            wrap_width=args.wrap_width,
            do_restore_tags=True,
        )
        total_injected += stats["injected"]
        total_warnings += len(stats["warnings"])

        rel_key = f"{category}/{file_name}"
        content_hash = sha256_text(new_content)
        dat_path = mod_root / "script_en" / category / Path(file_name).with_suffix(".dat").name

        if hash_cache.get(rel_key) == content_hash and dat_path.exists():
            cached_cnt += 1
            continue

        dst_ing = ing_out_root / category / file_name
        dst_ing.parent.mkdir(parents=True, exist_ok=True)
        dst_ing.write_text(new_content, encoding="utf-8")

        dat_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(ingert_bin), str(dst_ing), "-o", str(dat_path)], check=True)
        hash_cache[rel_key] = content_hash
        compiled_cnt += 1
        print(f"  [compiled] {rel_key:<22} ({stats['injected']:>4} lines)")

    hash_cache_path.parent.mkdir(parents=True, exist_ok=True)
    hash_cache_path.write_text(json.dumps(hash_cache, indent=2), encoding="utf-8")

    print(
        f"\nInjected {total_injected:,} lines | "
        f"Compiled {compiled_cnt} .dat file(s), reused {cached_cnt} cached | "
        f"Warnings: {total_warnings}"
    )

    if args.include_active_voice:
        patch_active_voice_tbl(
            tl_db=args.tl_db,
            en_tbl_json=Path("decompiled/en_tbl/t_active_voice.json"),
            out_tbl_path=mod_root / "table_en" / "t_active_voice.tbl",
            kuro_tools_dir=Path("tools/KuroTools"),
        )

    # Pack .p3a archive (p3a_archive.py writes into tools/kuro_dlc_tool/)
    print(f"\nPacking {args.p3a_name}...")
    subprocess.run(
        [
            sys.executable,
            str(p3a_script),
            "-o",
            "-c",
            "lz4",
            "-a",
            args.p3a_name,
            str(mod_root.resolve()),
        ],
        check=True,
    )
    produced_p3a = Path("tools/kuro_dlc_tool") / args.p3a_name
    final_p3a = args.build_dir / args.p3a_name
    shutil.move(str(produced_p3a), str(final_p3a))
    size_mb = final_p3a.stat().st_size / (1024 * 1024)
    print(f"Packed: {final_p3a} ({size_mb:.2f} MiB)")

    if args.install:
        mods_dir = args.steam_dir / "mods"
        mods_dir.mkdir(parents=True, exist_ok=True)
        dst_mod = mods_dir / args.p3a_name
        shutil.copy2(final_p3a, dst_mod)
        print(f"Installed to Steam mods/: {dst_mod}")


if __name__ == "__main__":
    main()