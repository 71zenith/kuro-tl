#!/usr/bin/env python3
"""Harvest a canonical JP -> EN terminology glossary from .tbl JSONs and daybreak.db.

Usage:
    uv run python src/build_glossary.py
    uv run python src/build_glossary.py --db db/daybreak.db --out glossary/base_glossary.json
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

SYSTEM_SPEAKER_IDS = {65534, 65535}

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
    return re.sub(r"\s+", " ", text).strip()


def is_valid_pair(jp: str, en: str) -> bool:
    if not jp or not en:
        return False
    if len(jp) < 2 and not re.search(r"[\u4e00-\u9fff]", jp):
        return False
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
    jp_tbl_dir: Path,
    en_tbl_dir: Path,
    filename: str,
    id_key: str,
    text_keys: list[tuple[str, str]],
) -> list[dict]:
    jp_rows = load_tbl_rows(jp_tbl_dir / filename)
    en_rows = load_tbl_rows(en_tbl_dir / filename)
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


def harvest_status_enemies(jp_tbl_dir: Path, en_tbl_dir: Path) -> list[dict]:
    jp_rows = load_tbl_rows(jp_tbl_dir / "t_status.json")
    en_rows = load_tbl_rows(en_tbl_dir / "t_status.json")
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
    priority = {
        "character": 0,
        "place": 1,
        "holo_core": 2,
        "s_boost": 3,
        "skill": 4,
        "item": 5,
        "enemy": 6,
    }
    best: dict[str, dict] = {}
    for item in entries:
        jp = item["jp"]
        if jp not in best or priority.get(item["category"], 99) < priority.get(
            best[jp]["category"], 99
        ):
            best[jp] = item
    return sorted(best.values(), key=lambda x: (-len(x["jp"]), x["jp"]))


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Build glossary/base_glossary.json from decompiled .tbl JSONs and db/daybreak.db."
    )
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    ap.add_argument("--jp-tbl", default=Path("decompiled/jp_tbl"), type=Path, help="Decompiled JP .tbl JSON directory")
    ap.add_argument("--en-tbl", default=Path("decompiled/en_tbl"), type=Path, help="Decompiled EN .tbl JSON directory")
    ap.add_argument("--out", default=Path("glossary/base_glossary.json"), type=Path, help="Output glossary JSON path")
    args = ap.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)

    raw_entries: list[dict] = []
    raw_entries.extend(harvest_characters(args.db))
    raw_entries.extend(
        harvest_by_id(args.jp_tbl, args.en_tbl, "t_place.json", "id", [("utf8text", "place")])
    )
    raw_entries.extend(
        harvest_by_id(
            args.jp_tbl,
            args.en_tbl,
            "t_hollowcore.json",
            "item_id",
            [("name2", "holo_core"), ("s_boost_ability_name", "s_boost")],
        )
    )
    raw_entries.extend(
        harvest_by_id(args.jp_tbl, args.en_tbl, "t_skill.json", "id", [("name", "skill")])
    )
    raw_entries.extend(
        harvest_by_id(args.jp_tbl, args.en_tbl, "t_item.json", "id", [("name", "item")])
    )
    raw_entries.extend(harvest_status_enemies(args.jp_tbl, args.en_tbl))

    glossary = deduplicate(raw_entries)
    counts = Counter(e["category"] for e in glossary)

    payload = {
        "game": "Trails through Daybreak (Kuro 1)",
        "total_terms": len(glossary),
        "counts_by_category": dict(counts),
        "entries": glossary,
    }
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("=== Auto-Glossary Summary ===")
    print(f"Total unique JP->EN terms : {len(glossary):,}")
    for cat, n in counts.most_common():
        print(f"  {cat:<14}: {n:,}")
    print(f"Saved glossary            : {args.out}")


if __name__ == "__main__":
    main()