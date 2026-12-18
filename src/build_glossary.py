#!/usr/bin/env python3
"""
Harvest a canonical JP -> EN terminology glossary from read-only Trails through
Daybreak .tbl JSONs and SQLite character mappings, and summarize Prologue EV_00_*
scenes for the translation pilot.

Run from the kuro-tl repo root:
    uv run python src/build_glossary.py
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path.cwd()
JP_TBL_DIR = ROOT / "decompiled" / "jp_tbl"
EN_TBL_DIR = ROOT / "decompiled" / "en_tbl"
DB_PATH = ROOT / "db" / "daybreak.db"
OUT_DIR = ROOT / "glossary"
GLOSSARY_PATH = OUT_DIR / "base_glossary.json"

SYSTEM_SPEAKER_IDS = {65534, 65535}

# Filter out obvious debug/dummy/punctuation-only terms
DUMMY_RE = re.compile(
    r"^(?:dummy|test|none|reserve|unused|ダミー|テスト|未使用|仮|―+|-+|\?+|・+)$",
    re.IGNORECASE,
)
STRIP_TAGS_RE = re.compile(r"<[^>]+>")
VARIANT_SUFFIX_RE = re.compile(r"\s*[\(（][^)）]*[\)）]\s*$")
PURE_KANA_RE = re.compile(r"^[\u3040-\u30ffー]+$")


def load_tbl_rows(path: Path, block_index: int = 0) -> list[dict]:
    if not path.exists():
        return []
    blob = json.loads(path.read_text(encoding="utf-8"))
    blocks = blob.get("data", [])
    if block_index >= len(blocks):
        return []
    return blocks[block_index].get("data", [])


def clean_term(text: object, strip_variants: bool = False) -> str:
    if not isinstance(text, str):
        return ""
    text = STRIP_TAGS_RE.sub("", text)
    if strip_variants:
        text = VARIANT_SUFFIX_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def is_valid_pair(jp: str, en: str) -> bool:
    if not jp or not en:
        return False
    if len(jp) < 2 and not re.search(r"[\u4e00-\u9fff]", jp):
        return False
    # Filter noisy <=2-char pure kana terms (e.g. サン=San, カン=Kan, バス=Bius)
    if len(jp) <= 2 and PURE_KANA_RE.fullmatch(jp):
        return False
    if jp == en:
        return False
    if DUMMY_RE.match(jp) or DUMMY_RE.match(en):
        return False
    if "ダミー" in jp or "DUMMY" in en.upper() or "未使用" in jp:
        return False
    return True


def harvest_characters(db_path: Path) -> list[dict]:
    entries: list[dict] = []
    if not db_path.exists():
        return entries
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT char_id, jp_name, en_name FROM characters ORDER BY char_id"
    ).fetchall()
    conn.close()

    for cid, jp_raw, en_raw in rows:
        if cid in SYSTEM_SPEAKER_IDS:
            continue
        jp = clean_term(jp_raw, strip_variants=True)
        en = clean_term(en_raw, strip_variants=True)
        if is_valid_pair(jp, en):
            entries.append(
                {
                    "jp": jp,
                    "en": en,
                    "category": "character",
                    "source": f"t_name:{cid}",
                }
            )
    return entries


def harvest_by_id(
    filename: str,
    id_key: str,
    text_keys: list[tuple[str, str]],
) -> list[dict]:
    """Align JP and EN rows by id_key and extract (field, category) pairs."""
    jp_rows = load_tbl_rows(JP_TBL_DIR / filename)
    en_rows = load_tbl_rows(EN_TBL_DIR / filename)
    en_by_id = {r.get(id_key): r for r in en_rows if id_key in r}

    entries: list[dict] = []
    stem = Path(filename).stem
    for jr in jp_rows:
        rid = jr.get(id_key)
        er = en_by_id.get(rid)
        if not er:
            continue
        for field, category in text_keys:
            jp = clean_term(jr.get(field, ""))
            en = clean_term(er.get(field, ""))
            if is_valid_pair(jp, en):
                entries.append(
                    {
                        "jp": jp,
                        "en": en,
                        "category": category,
                        "source": f"{stem}:{rid}",
                    }
                )
    return entries


def harvest_status_enemies() -> list[dict]:
    """Align t_status rows by index (only rows with non-empty enemy names)."""
    jp_rows = load_tbl_rows(JP_TBL_DIR / "t_status.json")
    en_rows = load_tbl_rows(EN_TBL_DIR / "t_status.json")
    entries: list[dict] = []
    for idx, (jr, er) in enumerate(zip(jp_rows, en_rows)):
        jp = clean_term(jr.get("name", ""))
        en = clean_term(er.get("name", ""))
        if is_valid_pair(jp, en):
            entries.append(
                {
                    "jp": jp,
                    "en": en,
                    "category": "enemy",
                    "source": f"t_status:{idx}",
                }
            )
    return entries


def deduplicate(entries: list[dict]) -> list[dict]:
    """
    Deduplicate by JP term while preferring higher-priority categories
    (character > place > hollow_core > skill > item > enemy).
    """
    priority = {
        "character": 0,
        "place": 1,
        "hollow_core": 2,
        "s_boost": 3,
        "skill": 4,
        "item": 5,
        "enemy": 6,
    }
    best: dict[str, dict] = {}
    for item in entries:
        jp = item["jp"]
        if jp not in best:
            best[jp] = item
        else:
            if priority.get(item["category"], 99) < priority.get(
                best[jp]["category"], 99
            ):
                best[jp] = item

    # Sort longest JP term first (useful for greedy substring matching in prompts)
    return sorted(best.values(), key=lambda x: (-len(x["jp"]), x["jp"]))


def summarize_prologue_scenes(db_path: Path) -> None:
    if not db_path.exists():
        return
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        """
        SELECT
            file_name,
            fn_name,
            COUNT(*) AS total_lines,
            SUM(CASE WHEN voice_id IS NOT NULL THEN 1 ELSE 0 END) AS voiced_lines,
            SUM(jp_chars) AS jp_chars
        FROM dialogues
        WHERE fn_name LIKE 'EV_00_%'
        GROUP BY file_name, fn_name
        ORDER BY fn_name
        """
    ).fetchall()
    conn.close()

    print("\n=== Prologue Cutscenes (EV_00_*) ===")
    print(f"{'file':<12} {'function':<18} {'lines':>6} {'voiced':>7} {'jp_chars':>9}")
    for fname, fn, total, voiced, chars in rows[:20]:
        print(f"{fname:<12} {fn:<18} {total:>6} {voiced:>7} {chars:>9}")
    if len(rows) > 20:
        print(f"... ({len(rows)} EV_00_* scenes total)")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build glossary/base_glossary.json from decompiled .tbl JSONs and db/daybreak.db."
    )
    ap.add_argument("--db", default=DB_PATH, type=Path, help="Path to daybreak.db (default: db/daybreak.db)")
    ap.add_argument("--out", default=GLOSSARY_PATH, type=Path, help="Output glossary JSON (default: glossary/base_glossary.json)")
    args = ap.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)

    raw_entries: list[dict] = []
    raw_entries.extend(harvest_characters(args.db))
    raw_entries.extend(
        harvest_by_id("t_place.json", "id", [("utf8text", "place")])
    )
    raw_entries.extend(
        harvest_by_id(
            "t_hollowcore.json",
            "item_id",
            [("name2", "hollow_core"), ("s_boost_ability_name", "s_boost")],
        )
    )
    raw_entries.extend(
        harvest_by_id("t_skill.json", "id", [("name", "skill")])
    )
    raw_entries.extend(
        harvest_by_id("t_item.json", "id", [("name", "item")])
    )
    raw_entries.extend(harvest_status_enemies())

    glossary = deduplicate(raw_entries)
    counts = Counter(e["category"] for e in glossary)

    payload = {
        "game": "Trails through Daybreak (Kuro1)",
        "total_terms": len(glossary),
        "counts_by_category": dict(counts),
        "entries": glossary,
    }
    args.out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=== Auto-Glossary Summary ===")
    print(f"Total unique JP->EN terms : {len(glossary):,}")
    for cat, n in counts.most_common():
        print(f"  {cat:<14}: {n:,}")
    print(f"Saved glossary            : {args.out}")


if __name__ == "__main__":
    main()