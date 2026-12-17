#!/usr/bin/env python3
"""
Export the Prologue pilot scenes from db/daybreak.db together with scene-matched
glossary entries from glossary/base_glossary.json and glossary/cast_sheet.json.

Run from the kuro-tl repo root:
    uv run python src/export_pilot.py
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path.cwd()
DB_PATH = ROOT / "db" / "daybreak.db"
BASE_GLOSSARY_PATH = ROOT / "glossary" / "base_glossary.json"
CAST_SHEET_PATH = ROOT / "glossary" / "cast_sheet.json"
OUT_PATH = ROOT / "pilot" / "prologue_input.json"

# Four consecutive opening scenes in c0000.ing (105 lines, 84 voiced)
PILOT_SCENES = [
    ("c0000.ing", "EV_00_00_02"),
    ("c0000.ing", "EV_00_01_00"),
    ("c0000.ing", "EV_00_01_01"),
    ("c0000.ing", "EV_00_01_02"),
]


def load_glossary_terms() -> list[tuple[str, str, str]]:
    terms: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    if CAST_SHEET_PATH.exists():
        cast = json.loads(CAST_SHEET_PATH.read_text(encoding="utf-8"))
        for jp, en in cast.get("core_terms", {}).items():
            terms.append((jp, en, "core_term"))
            seen.add(jp)

    if BASE_GLOSSARY_PATH.exists():
        base = json.loads(BASE_GLOSSARY_PATH.read_text(encoding="utf-8"))
        for item in base.get("entries", []):
            jp = item["jp"]
            if jp not in seen:
                terms.append((jp, item["en"], item["category"]))
                seen.add(jp)

    return terms


def match_terms(text_blob: str, terms: list[tuple[str, str, str]]) -> list[dict]:
    matched = []
    for jp, en, cat in terms:
        if jp in text_blob:
            matched.append({"jp": jp, "en": en, "category": cat})
    return matched


def main() -> None:
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    terms = load_glossary_terms()
    cast_sheet = (
        json.loads(CAST_SHEET_PATH.read_text(encoding="utf-8"))
        if CAST_SHEET_PATH.exists()
        else {}
    )

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    scenes_out = []
    total_lines = 0
    total_voiced = 0

    for file_name, fn_name in PILOT_SCENES:
        rows = conn.execute(
            """
            SELECT
                id, file_name, fn_name, fn_seq, opcode,
                speaker_id, speaker_en, voice_id,
                jp_raw, en_raw, jp_clean, en_clean
            FROM dialogues
            WHERE file_name = ? AND fn_name = ?
            ORDER BY fn_seq
            """,
            (file_name, fn_name),
        ).fetchall()

        lines = [dict(r) for r in rows]
        total_lines += len(lines)
        total_voiced += sum(1 for r in lines if r["voice_id"] is not None)

        jp_blob = "\n".join(r["jp_clean"] for r in lines)
        speakers_in_scene = sorted(
            {r["speaker_en"] for r in lines if r["speaker_en"]}
        )

        scenes_out.append(
            {
                "file_name": file_name,
                "fn_name": fn_name,
                "line_count": len(lines),
                "voiced_count": sum(1 for r in lines if r["voice_id"] is not None),
                "speakers": speakers_in_scene,
                "matched_glossary": match_terms(jp_blob, terms),
                "lines": lines,
            }
        )

    conn.close()

    payload = {
        "pilot_name": "Prologue Opening (c0000.ing)",
        "total_lines": total_lines,
        "total_voiced": total_voiced,
        "style_rules": cast_sheet.get("style_rules", []),
        "cast_voices": cast_sheet.get("cast_voices", {}),
        "scenes": scenes_out,
    }
    OUT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=== Pilot Export Summary ===")
    print(f"Exported scenes : {len(scenes_out)}")
    print(f"Total lines     : {total_lines} ({total_voiced} voiced)")
    for sc in scenes_out:
        print(
            f"  {sc['fn_name']:<14} | {sc['line_count']:>3} lines "
            f"({sc['voiced_count']:>2} voiced) | "
            f"{len(sc['matched_glossary']):>2} glossary hits | "
            f"speakers: {', '.join(sc['speakers'][:5])}"
        )
    print(f"Saved payload   : {OUT_PATH}")


if __name__ == "__main__":
    main()