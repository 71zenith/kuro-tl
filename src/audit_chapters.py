#!/usr/bin/env python3
"""Audit translated chapters in translations.db against daybreak.db and export actionable fixes."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
BAD_COLOR_END_RE = re.compile(r"</C\d+>")
LEAKED_RUBY_RE = re.compile(r"\s*\[[A-Za-z0-9\-' ]{2,24}\]")
STRAY_ROMAJI_RE = re.compile(r"\b(?:H+a+i+|O+u+h+|Ooh|Hooh|U+u+n+|A+a+a+n+|Ara(?:\s+maa)?|Kusukusu|[Ee]-?e*tto|Yare yare)\b")
HOLLOW_RE = re.compile(r"\bHollow(?:\s+Core)?\b")
KATAKANA_ONLY_RE = re.compile(r"^[ァ-ヶー・＝]+$")

EXTRA_AUDIT_TERMS = {
    "煌都": "Langport",
    "理科大学": "Institute of Science",
    "準Ｓ級": "Quasi-S-rank",
    "戦士団": "Warrior Corps",
    "大地の竜": "Jormungandr",
    "レン": "Renne",
    "ホロウコア": "Holo Core",
}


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


def norm_en(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return s.lower()


def compile_term_rx(jp: str) -> re.Pattern:
    if KATAKANA_ONLY_RE.match(jp):
        return re.compile(rf"(?<![ァ-ヶー]){re.escape(jp)}(?![ァ-ヶー])")
    return re.compile(re.escape(jp))


def main() -> None:
    ap = argparse.ArgumentParser(description="Audit translated chapters and export actionable issues.")
    ap.add_argument("--chapters", nargs="+", default=None, help="Chapters to audit (default: all translated chapters)")
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    ap.add_argument("--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db")
    ap.add_argument("--out", default=Path("build/audit.json"), type=Path, help="Output JSON path (default: build/audit.json)")
    ap.add_argument("--include-short", action="store_true", help="Also include TOO_SHORT-only lines in export")
    args = ap.parse_args()

    target_chapters = set(args.chapters) if args.chapters else None
    term_checks = [(jp, en, compile_term_rx(jp)) for jp, en in EXTRA_AUDIT_TERMS.items()]

    src_conn = sqlite3.connect(args.db)
    src_conn.row_factory = sqlite3.Row
    tl_conn = sqlite3.connect(args.tl)
    tl_conn.row_factory = sqlite3.Row

    tl_rows = {
        r["id"]: dict(r)
        for r in tl_conn.execute(
            "SELECT id, en_text, status, qa_notes, model FROM translations"
        )
    }

    # Load all dialogue rows for target chapters, grouped by scene for context
    scene_rows: dict[tuple[str, str], list[dict]] = defaultdict(list)
    total_in_chapters = 0
    translated_in_chapters = 0

    if target_chapters is None:
        target_chapters = set()
        for r in tl_conn.execute("SELECT DISTINCT file_name, fn_name FROM translations"):
            target_chapters.add(infer_chapter(r["file_name"] or "", r["fn_name"] or ""))

    for r in src_conn.execute(
        "SELECT id, category, file_name, fn_name, fn_seq, speaker_en, jp_raw, jp_clean, en_clean "
        "FROM dialogues ORDER BY file_name, fn_name, fn_seq, id"
    ):
        ch = infer_chapter(r["file_name"], r["fn_name"])
        if ch not in target_chapters:
            continue
        total_in_chapters += 1
        d = dict(r)
        d["chapter"] = ch
        for k in ("jp_raw", "jp_clean", "en_clean", "speaker_en"):
            if d[k] is None:
                d[k] = ""
        tl = tl_rows.get(d["id"])
        if tl:
            translated_in_chapters += 1
            d["en_text"] = tl["en_text"] or ""
            d["status"] = tl["status"] or ""
            d["qa_notes"] = tl["qa_notes"] or ""
        else:
            d["en_text"] = ""
            d["status"] = "UNTRANSLATED"
            d["qa_notes"] = "UNTRANSLATED"
        scene_rows[(d["file_name"], d["fn_name"])].append(d)

    reason_counts = Counter()
    chapter_counts = Counter()
    export_items = []

    for (file_name, fn_name), rows in scene_rows.items():
        for idx, d in enumerate(rows):
            reasons: list[str] = []
            en_text = d["en_text"]
            jp_clean = d["jp_clean"]
            status = d["status"]
            qa_notes = d["qa_notes"]

            if status == "UNTRANSLATED":
                reasons.append("UNTRANSLATED")
            elif status == "flagged":
                for part in [p.strip() for p in qa_notes.split(";") if p.strip()]:
                    tag = part.split("(")[0].strip()
                    reasons.append(f"FLAG:{tag}")

            # Silent deterministic checks on translated text
            if en_text:
                if BAD_COLOR_END_RE.search(en_text):
                    reasons.append("SILENT:BAD_COLOR_END")
                if LEAKED_RUBY_RE.search(en_text):
                    reasons.append("SILENT:LEAKED_RUBY")
                if STRAY_ROMAJI_RE.search(en_text):
                    reasons.append("SILENT:STRAY_ROMAJI")
                if HOLLOW_RE.search(en_text):
                    reasons.append("SILENT:HOLLOW")
                if JP_CHAR_RE.search(en_text) and not any(r.startswith("FLAG:JP_LEAK") for r in reasons):
                    reasons.append("SILENT:JP_LEAK")
                if en_text.count("<B>") != en_text.count("</B>"):
                    reasons.append("SILENT:UNBALANCED_B")
                if re.search(r"\bImperial Capital\b", en_text, re.I) and "帝都" not in (d["jp_raw"] or ""):
                    reasons.append("SILENT:IMPERIAL_CAPITAL")
                if any(sym in en_text for sym in ("※", "【", "】")):
                    reasons.append("SILENT:JP_SYMBOL")
                en_norm = norm_en(en_text)
                for jp_term, en_term, rx in term_checks:
                    if rx.search(jp_clean) and norm_en(en_term) not in en_norm:
                        reasons.append(f"SILENT:TERM({jp_term}->{en_term})")

            if not reasons:
                continue

            for r_code in reasons:
                reason_counts[r_code] += 1
            chapter_counts[d["chapter"]] += 1

            # Decide whether to include in actionable export
            only_short = all(r in {"FLAG:TOO_SHORT", "FLAG:TOO_LONG"} for r in reasons)
            if only_short and not args.include_short:
                continue

            ctx_before = [
                {"id": rows[j]["id"], "sp": rows[j]["speaker_en"], "jp": rows[j]["jp_clean"], "en": rows[j]["en_text"]}
                for j in range(max(0, idx - 2), idx)
            ]
            ctx_after = [
                {"id": rows[j]["id"], "sp": rows[j]["speaker_en"], "jp": rows[j]["jp_clean"], "en": rows[j]["en_text"]}
                for j in range(idx + 1, min(len(rows), idx + 3))
            ]
            export_items.append({
                "id": d["id"],
                "chapter": d["chapter"],
                "file_name": file_name,
                "fn_name": fn_name,
                "speaker": d["speaker_en"],
                "status": status,
                "qa_notes": qa_notes,
                "reasons": reasons,
                "jp_raw": d["jp_raw"],
                "jp_clean": jp_clean,
                "ref_en": d["en_clean"],
                "cur_en": en_text,
                "ctx_before": ctx_before,
                "ctx_after": ctx_after,
            })

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "chapters": sorted(target_chapters),
                "total_lines": total_in_chapters,
                "translated_lines": translated_in_chapters,
                "reason_counts": dict(reason_counts.most_common()),
                "actionable_count": len(export_items),
                "items": export_items,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    print(f"=== AUDIT SUMMARY (Chapters {', '.join(sorted(target_chapters))}) ===")
    print(f"Total lines: {total_in_chapters:,} | Translated: {translated_in_chapters:,}")
    print("Issues by chapter:", dict(sorted(chapter_counts.items())))
    print("\nBreakdown by issue type:")
    for k, v in reason_counts.most_common():
        print(f"  {k:36s}: {v}")
    print(f"\nExported {len(export_items)} actionable rows -> {out_path}")


if __name__ == "__main__":
    main()