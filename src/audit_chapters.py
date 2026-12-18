#!/usr/bin/env python3
"""Audit translated chapters (and active voices) in translations.db against daybreak.db.

Checks both pipeline QA flags and deterministic forensic rules (stray romaji,
speaker-prefix leaks, Hollow/Holo terminology, unbalanced tags, Japanese leaks,
and dialogue-box line-width overflows) and exports actionable issues with
surrounding scene context to JSON.

Usage:
    python src/audit_chapters.py --status
    python src/audit_chapters.py --chapters 04 05 --out build/audit_ch04_05.json
    python src/audit_chapters.py --include-active-voice --max-width 52 --portrait-max-width 46
"""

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
LEAKED_RUBY_RE = re.compile(r"\s*\[(?!#\d+\])[A-Za-z0-9\-' ]{2,24}\]")
STRAY_ROMAJI_RE = re.compile(
    r"\b(?:"
    r"H+a+i+|O+u+h+|Ooh|Hooh|U+u+n+|A+a+a+n+|"
    r"Ara(?:\s+maa)?|Kusukusu|Kukuku|Fuu+|Kyaa+|Ttakku|Wara\s+wara|"
    r"[Ee]-?e*tto|Yare\s+yare"
    r")\b"
)
SPEAKER_PREFIX_RE = re.compile(r"^(?:<[^>]+>)*([A-Z][A-Za-z0-9 .'\-]{1,22}):\s+")
HOLLOW_RE = re.compile(r"\bHollow(?:\s+Core)?\b")
KATAKANA_ONLY_RE = re.compile(r"^[ァ-ヶー・＝]+$")
TAG_RE = re.compile(r"<[^>]+>")
PORTRAIT_TAG_RE = re.compile(r"<(?:KL|KR|K|k)>")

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
    if fn.startswith(("DEV_", "TEST_", "DEBUG_")) or (file_name or "").lower().startswith(
        ("dev", "test", "debug")
    ):
        return "dev_test"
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


def max_visible_line_len(text: str) -> int:
    if not text:
        return 0
    return max((len(TAG_RE.sub("", ln)) for ln in text.split("\n")), default=0)


def print_status_table(src_conn: sqlite3.Connection, tl_conn: sqlite3.Connection) -> None:
    """Print chapter-by-chapter translation progress including active_voices."""
    tl_status = {
        r["id"]: (r["status"] or "ok")
        for r in tl_conn.execute(
            "SELECT id, status FROM translations WHERE en_text IS NOT NULL AND TRIM(en_text) != ''"
        )
    }

    totals: Counter[str] = Counter()
    done: Counter[str] = Counter()
    flagged: Counter[str] = Counter()
    missing_by_file: Counter[str] = Counter()

    for r in src_conn.execute("SELECT id, file_name, fn_name FROM dialogues"):
        ch = infer_chapter(r["file_name"] or "", r["fn_name"] or "")
        totals[ch] += 1
        st = tl_status.get(r["id"])
        if st is not None:
            done[ch] += 1
            if st == "flagged":
                flagged[ch] += 1
        else:
            missing_by_file[r["file_name"] or "<unknown>"] += 1

    # Active voices summary (if tables exist)
    src_tables = {
        r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    tl_tables = {
        r[0] for r in tl_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    av_total = av_done = av_flag = 0
    if "active_voices" in src_tables:
        av_total = src_conn.execute(
            "SELECT COUNT(*) FROM active_voices WHERE jp_clean IS NOT NULL AND TRIM(jp_clean) != ''"
        ).fetchone()[0]
    if "active_voice_translations" in tl_tables:
        for st, cnt in tl_conn.execute(
            "SELECT COALESCE(status, 'ok'), COUNT(*) FROM active_voice_translations "
            "WHERE en_text IS NOT NULL AND TRIM(en_text) != '' GROUP BY status"
        ):
            av_done += cnt
            if st == "flagged":
                av_flag += cnt

    order = sorted(
        totals.keys(),
        key=lambda c: (0, int(c)) if c.isdigit() else (1, c),
    )

    print(f"{'Chapter':<10} {'Translated':>10} {'Total':>8} {'Missing':>8} {'Flagged':>8} {'Done %':>8}")
    print("-" * 58)
    for ch in order:
        tot = totals[ch]
        tr = done[ch]
        miss = tot - tr
        flg = flagged[ch]
        pct = (100.0 * tr / tot) if tot else 0.0
        print(f"{ch:<10} {tr:>10,} {tot:>8,} {miss:>8,} {flg:>8,} {pct:>7.2f}%")
    if av_total:
        av_miss = max(0, av_total - av_done)
        av_pct = (100.0 * av_done / av_total) if av_total else 0.0
        print(
            f"{'active_v':<10} {av_done:>10,} {av_total:>8,} {av_miss:>8,} {av_flag:>8,} {av_pct:>7.2f}%"
        )
    print("-" * 58)
    grand_tot = sum(totals.values()) + av_total
    grand_done = sum(done.values()) + av_done
    grand_miss = max(0, grand_tot - grand_done)
    grand_flag = sum(flagged.values()) + av_flag
    grand_pct = (100.0 * grand_done / grand_tot) if grand_tot else 0.0
    print(
        f"{'TOTAL':<10} {grand_done:>10,} {grand_tot:>8,} {grand_miss:>8,} {grand_flag:>8,} {grand_pct:>7.2f}%"
    )
    if missing_by_file:
        print("\nTop files with missing lines:", missing_by_file.most_common(10))


def check_text_issues(
    en_text: str,
    jp_raw: str,
    jp_clean: str,
    en_raw: str,
    existing_reasons: list[str],
    term_checks: list[tuple[str, str, re.Pattern]],
    max_width: int,
    portrait_max_width: int,
) -> list[str]:
    """Run deterministic forensic checks on a single translated string."""
    reasons: list[str] = []
    if not en_text:
        return reasons

    if BAD_COLOR_END_RE.search(en_text):
        reasons.append("SILENT:BAD_COLOR_END")
    if LEAKED_RUBY_RE.search(en_text):
        reasons.append("SILENT:LEAKED_RUBY")
    if STRAY_ROMAJI_RE.search(en_text):
        reasons.append("SILENT:STRAY_ROMAJI")
    if SPEAKER_PREFIX_RE.match(en_text) and not re.match(r"^[^:：]{1,16}[：:]", jp_clean or ""):
        reasons.append("SILENT:SPEAKER_PREFIX")
    if HOLLOW_RE.search(en_text):
        reasons.append("SILENT:HOLLOW")
    if JP_CHAR_RE.search(en_text) and not any(
        r.startswith("FLAG:JP_LEAK") for r in existing_reasons
    ):
        reasons.append("SILENT:JP_LEAK")
    if en_text.count("<B>") != en_text.count("</B>"):
        reasons.append("SILENT:UNBALANCED_B")
    if re.search(r"\bImperial Capital\b", en_text, re.I) and "帝都" not in (jp_raw or ""):
        reasons.append("SILENT:IMPERIAL_CAPITAL")
    if any(sym in en_text for sym in ("※", "【", "】", "「", "」")):
        reasons.append("SILENT:JP_SYMBOL")

    # Line-width / dialogue-box overflow check
    has_portrait = bool(
        PORTRAIT_TAG_RE.search(en_text)
        or PORTRAIT_TAG_RE.search(en_raw or "")
        or PORTRAIT_TAG_RE.search(jp_raw or "")
    )
    width = max_visible_line_len(en_text)
    if has_portrait and portrait_max_width > 0 and width > portrait_max_width:
        reasons.append(f"SILENT:PORTRAIT_OVERFLOW({width}>{portrait_max_width})")
    elif max_width > 0 and width > max_width:
        reasons.append(f"SILENT:LINE_OVERFLOW({width}>{max_width})")

    en_norm = norm_en(en_text)
    for jp_term, en_term, rx in term_checks:
        if rx.search(jp_clean or "") and norm_en(en_term) not in en_norm:
            reasons.append(f"SILENT:TERM({jp_term}->{en_term})")

    return reasons


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Audit translated chapters (and active voices) and export actionable issues."
    )
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    ap.add_argument(
        "--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db"
    )
    ap.add_argument(
        "--chapters",
        nargs="+",
        default=None,
        help="Chapters to audit (e.g. 04 05; default: all translated chapters)",
    )
    ap.add_argument(
        "--out",
        default=Path("build/audit.json"),
        type=Path,
        help="Output JSON path (default: build/audit.json)",
    )
    ap.add_argument(
        "--status",
        action="store_true",
        help="Print chapter-by-chapter translation progress table and exit",
    )
    ap.add_argument(
        "--include-short",
        action="store_true",
        help="Also include TOO_SHORT/TOO_LONG-only lines in export",
    )
    ap.add_argument(
        "--include-active-voice",
        action="store_true",
        help="Also audit active_voice_translations against active_voices",
    )
    ap.add_argument(
        "--max-width",
        type=int,
        default=0,
        help="Flag visible lines wider than N chars (0 = disabled; try 54)",
    )
    ap.add_argument(
        "--portrait-max-width",
        type=int,
        default=0,
        help="Flag portrait-box (<KL>/<KR>/<K>/<k>) lines wider than N chars (0 = disabled; try 48)",
    )
    args = ap.parse_args()

    if not args.db.exists():
        raise SystemExit(f"Missing corpus DB: {args.db}")
    if not args.tl.exists():
        raise SystemExit(f"Missing translations DB: {args.tl}")

    src_conn = sqlite3.connect(args.db)
    src_conn.row_factory = sqlite3.Row
    tl_conn = sqlite3.connect(args.tl)
    tl_conn.row_factory = sqlite3.Row

    if args.status:
        print_status_table(src_conn, tl_conn)
        src_conn.close()
        tl_conn.close()
        return

    target_chapters = set(args.chapters) if args.chapters else None
    term_checks = [(jp, en, compile_term_rx(jp)) for jp, en in EXTRA_AUDIT_TERMS.items()]

    tl_rows = {
        r["id"]: dict(r)
        for r in tl_conn.execute(
            "SELECT id, en_text, status, qa_notes, model FROM translations"
        )
    }

    if target_chapters is None:
        target_chapters = set()
        for r in tl_conn.execute("SELECT DISTINCT file_name, fn_name FROM translations"):
            target_chapters.add(infer_chapter(r["file_name"] or "", r["fn_name"] or ""))

    scene_rows: dict[tuple[str, str], list[dict]] = defaultdict(list)
    total_in_chapters = 0
    translated_in_chapters = 0

    for r in src_conn.execute(
        "SELECT id, category, file_name, fn_name, fn_seq, speaker_en, jp_raw, en_raw, jp_clean, en_clean "
        "FROM dialogues ORDER BY file_name, fn_name, fn_seq, id"
    ):
        ch = infer_chapter(r["file_name"] or "", r["fn_name"] or "")
        if ch not in target_chapters:
            continue
        total_in_chapters += 1
        d = dict(r)
        d["chapter"] = ch
        for k in ("jp_raw", "en_raw", "jp_clean", "en_clean", "speaker_en"):
            if d[k] is None:
                d[k] = ""
        tl = tl_rows.get(d["id"])
        if tl and (tl["en_text"] or "").strip():
            translated_in_chapters += 1
            d["en_text"] = tl["en_text"] or ""
            d["status"] = tl["status"] or ""
            d["qa_notes"] = tl["qa_notes"] or ""
        else:
            d["en_text"] = ""
            d["status"] = "UNTRANSLATED"
            d["qa_notes"] = "UNTRANSLATED"
        scene_rows[(d["file_name"], d["fn_name"])].append(d)

    reason_counts: Counter[str] = Counter()
    chapter_counts: Counter[str] = Counter()
    export_items: list[dict] = []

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

            reasons.extend(
                check_text_issues(
                    en_text=en_text,
                    jp_raw=d["jp_raw"],
                    jp_clean=jp_clean,
                    en_raw=d["en_raw"],
                    existing_reasons=reasons,
                    term_checks=term_checks,
                    max_width=args.max_width,
                    portrait_max_width=args.portrait_max_width,
                )
            )

            if not reasons:
                continue

            for r_code in reasons:
                base_code = r_code.split("(")[0] if "OVERFLOW" in r_code else r_code
                reason_counts[base_code] += 1
            chapter_counts[d["chapter"]] += 1

            only_short = all(r in {"FLAG:TOO_SHORT", "FLAG:TOO_LONG"} for r in reasons)
            if only_short and not args.include_short:
                continue

            ctx_before = [
                {
                    "id": rows[j]["id"],
                    "sp": rows[j]["speaker_en"],
                    "jp": rows[j]["jp_clean"],
                    "en": rows[j]["en_text"],
                }
                for j in range(max(0, idx - 2), idx)
            ]
            ctx_after = [
                {
                    "id": rows[j]["id"],
                    "sp": rows[j]["speaker_en"],
                    "jp": rows[j]["jp_clean"],
                    "en": rows[j]["en_text"],
                }
                for j in range(idx + 1, min(len(rows), idx + 3))
            ]
            export_items.append(
                {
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
                }
            )

    # Optional Active Voices audit
    av_audited = 0
    if args.include_active_voice:
        src_tables = {
            r[0] for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        tl_tables = {
            r[0] for r in tl_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if "active_voices" in src_tables and "active_voice_translations" in tl_tables:
            av_tl = {
                (int(r["group_id"]), int(r["seq_idx"]), int(r["voice_id"])): dict(r)
                for r in tl_conn.execute(
                    "SELECT group_id, seq_idx, voice_id, en_text, status, qa_notes "
                    "FROM active_voice_translations"
                )
            }
            for r in src_conn.execute(
                "SELECT group_id, seq_idx, voice_id, jp_raw, en_raw, jp_clean, en_clean "
                "FROM active_voices WHERE jp_clean IS NOT NULL AND TRIM(jp_clean) != '' "
                "ORDER BY group_id, seq_idx, voice_id"
            ):
                av_audited += 1
                key = (int(r["group_id"]), int(r["seq_idx"]), int(r["voice_id"]))
                key_str = f"{key[0]}:{key[1]}:{key[2]}"
                tl = av_tl.get(key)
                en_text = (tl["en_text"] or "") if tl else ""
                status = (tl["status"] or "ok") if (tl and en_text.strip()) else "UNTRANSLATED"
                qa_notes = (tl["qa_notes"] or "") if tl else ""
                reasons = []
                if status == "UNTRANSLATED":
                    reasons.append("UNTRANSLATED")
                elif status == "flagged":
                    for part in [p.strip() for p in qa_notes.split(";") if p.strip()]:
                        reasons.append(f"FLAG:{part.split('(')[0].strip()}")
                reasons.extend(
                    check_text_issues(
                        en_text=en_text,
                        jp_raw=r["jp_raw"] or "",
                        jp_clean=r["jp_clean"] or "",
                        en_raw=r["en_raw"] or "",
                        existing_reasons=reasons,
                        term_checks=term_checks,
                        max_width=args.max_width,
                        portrait_max_width=0,
                    )
                )
                if not reasons:
                    continue
                for r_code in reasons:
                    base_code = r_code.split("(")[0] if "OVERFLOW" in r_code else r_code
                    reason_counts[base_code] += 1
                chapter_counts["active_v"] += 1
                export_items.append(
                    {
                        "id": key_str,
                        "table": "active_voice_translations",
                        "chapter": "active_v",
                        "file_name": "t_active_voice.tbl",
                        "fn_name": f"group_{key[0]}",
                        "speaker": "",
                        "status": status,
                        "qa_notes": qa_notes,
                        "reasons": reasons,
                        "jp_raw": r["jp_raw"] or "",
                        "jp_clean": r["jp_clean"] or "",
                        "ref_en": r["en_clean"] or "",
                        "cur_en": en_text,
                        "ctx_before": [],
                        "ctx_after": [],
                    }
                )

    src_conn.close()
    tl_conn.close()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "chapters": sorted(target_chapters),
                "total_lines": total_in_chapters,
                "translated_lines": translated_in_chapters,
                "active_voices_audited": av_audited,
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
    if args.include_active_voice:
        print(f"Active voices audited: {av_audited:,}")
    print("Issues by chapter:", dict(sorted(chapter_counts.items())))
    print("\nBreakdown by issue type:")
    for k, v in reason_counts.most_common():
        print(f"  {k:36s}: {v}")
    print(f"\nExported {len(export_items)} actionable rows -> {out_path}")


if __name__ == "__main__":
    main()