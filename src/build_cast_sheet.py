#!/usr/bin/env python3
"""Auto-generate glossary/cast_sheet.json directly from db/daybreak.db and base_glossary.json.

Analyzes every named speaker's Japanese lines to extract line counts, dominant
first-person pronoun, register ratios, spoken address forms, and voiced samples.

Usage:
    uv run python src/build_cast_sheet.py
    uv run python src/build_cast_sheet.py --top 90 --min-lines 25
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

DEFAULT_STYLE_RULES = [
    "Translate faithfully from Japanese (jp) into natural, idiomatic English that matches the speaker's tone, emotion, and pacing for Japanese-audio playthroughs.",
    "Use 'ref' ONLY as a secondary reference to verify proper-noun spellings, speaker/target pronouns (he/she, I/you), and context. NEVER copy unprompted slang, profanity, jokes, or added filler from 'ref' that are absent in 'jp'.",
    "Preserve the EXACT Japanese honorific or nickname suffix spoken in 'jp' (-san, -kun, -chan, -sama, -bo for 坊, senpai, sensei, -dono, etc.) ONLY when that exact suffix appears in 'jp'. Use English title-before-name for titles (Director Kilika, Chief Kasim, Aide Kincaid, Professor Cronkite, Prince Sherid).",
    "Keep expressive laughs ('fufu', 'ehehe', 'ufufu') when appropriate, but translate plain romaji fillers and reactions into natural English ('Um...', 'Phew...', 'Heh...', 'Good grief...', 'Eek!').",
    "Keep dialogue concise and punchy for in-game text boxes (roughly similar length to 'ref', <= 52 chars per line).",
    "Preserve ONLY control tags that literally appear in 'jp' (<k>, <K>, <KL>, <KR>, <S5>, <s40>, <C0>-<C8>, <B>, </B>, <w1000>, {item:...}) verbatim. NEVER invent new tags.",
    "NEVER output Markdown (*, _, `), raw <R> ruby tags, or Japanese kana/kanji. Use standard ASCII English punctuation (..., —, straight quotes, !) rather than full-width Japanese punctuation.",
]

DEFAULT_CORE_TERMS = {
    "裏解決屋": "Spriggan",
    "アークライド解決事務所": "Arkride Solutions Office",
    "アークライド": "Arkride",
    "クローデル": "Claudel",
    "ゲネシス": "Genesis",
    "オクト＝ゲネシス": "Oct-Genesis",
    "導力器": "orbment",
    "導力ネット": "orbal network",
    "戦術オーブメント": "tactical orbment",
    "ザイファ": "Xipha",
    "ホロウコア": "Holo Core",
    "メア": "Mare",
    "グレンデル": "Grendel",
    "魔装鬼": "Grendel",
    "遊撃士": "Bracer",
    "遊撃士協会": "Bracer Guild",
    "猟兵": "Jaeger",
    "猟兵団": "Jaeger Corps",
    "結社": "Ouroboros",
    "身喰らう蛇": "Ouroboros",
    "アルマータ": "Almata",
    "黒月": "Heiyue",
    "アラミス高等学校": "Aramis Academy",
    "オーベル地区": "Auber District",
    "リバーサイド": "Riverside",
    "アンダルシア": "Andalucía",
    "オレド": "Ored",
    "モンマルト": "Montmart",
    "イーディス": "Edith",
    "カルバード": "Calvard",
    "ミラ": "mira",
    "セピス": "sepith",
    "4spg": "4SPG",
    "４ｓｐｇ": "4SPG",
}

PRONOUN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("俺", re.compile(r"(?:俺|オレ)(?![々ヶ])")),
    ("僕", re.compile(r"(?:僕|ボク)")),
    ("私", re.compile(r"(?:私|わたし|ワタシ)(?!立)")),
    ("あたし", re.compile(r"(?:あたし|アタシ)")),
    ("わし", re.compile(r"(?<![ぁ-んァ-ヶ一-龥])(?:わし|ワシ|儂)(?![ぁ-ん])")),
    ("うち", re.compile(r"(?<![ぁ-んァ-ヶ一-龥])(?:うち|ウチ)(?:ら|は|が|も|の|に|を)")),
    ("自分", re.compile(r"自分(?:は|が|も|の|に|を)")),
]

POLITE_RE = re.compile(
    r"(?:です|ます|ません|でした|ました|でしょう|ください|下さい|ございます|ですか|ますか|ですね|ですよ|ますね|ますよ)(?:[。！？…\s\n」』）]|$)"
)
ROUGH_RE = re.compile(
    r"(?:だぜ|だぞ|ねえ|ねぇ|やがる|じゃねえ|じゃねぇ|だろ[う？]?|くれよ|てめえ|てめぇ|くそ|クソ|ちくしょう|チクショウ|なんだよ|っての|じゃねー)"
)
SOFT_RE = re.compile(
    r"(?:かしら|だわ|なのよ|のよ|わね|わよ|ちょうだい|ですわ|ますわ)(?:[。！？…\s\n」』）]|$)"
)
ARCHAIC_RE = re.compile(
    r"(?:おぬし|じゃな|じゃろ|おる[ぞよな]?|のう|である|ござる|ぬか|足らぬ|叶わぬ|ぬな|ぬだろう)(?:[。！？…\s\n」』）、]|$)"
)
KANSAI_RE = re.compile(
    r"(?:さかい|やろし|やなんて|はった|はる|やねん|なんよ|とるん|おかなぁ|こないな|あらまぁ)"
)

ADDRESS_RE = re.compile(
    r"([\u30a1-\u30f6ー]{2,8}|[\u4e00-\u9fff]{2,4})"
    r"(さん|ちゃん|くん|君|様|さま|先輩|先生|師匠|所長|坊|嬢|殿(?!下)|氏|にいちゃん|兄ちゃん|姉ちゃん|ねえちゃん)"
)

ADDRESS_STOPWORDS = {
    "お客", "お前", "皆", "みな", "みんな", "どなた", "誰", "オッ", "おっ",
    "おじ", "おば", "お兄", "お姉", "お嬢", "奥", "旦那", "ご主人", "あんた",
    "そっち", "こっち", "あっち", "本当", "自分", "相手", "人間", "連中",
    "奴ら", "学校", "警察", "協会", "事務所", "遊撃士", "苦労", "親父",
    "曾祖父", "祖母", "公太子",
}


def load_en_to_jp_names(glossary_path: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if glossary_path.exists():
        base = json.loads(glossary_path.read_text(encoding="utf-8"))
        for entry in base.get("entries", []):
            if entry.get("category") == "character":
                en = entry["en"].strip()
                jp = entry["jp"].strip()
                if en not in mapping or len(jp) < len(mapping[en]):
                    mapping[en] = jp
    return mapping


def analyze_speaker(
    speaker_en: str,
    rows: list[sqlite3.Row],
    en_to_jp: dict[str, str],
) -> tuple[dict, dict]:
    total = len(rows)
    voiced = sum(1 for r in rows if r["voice_id"] is not None)

    pronoun_counts: Counter[str] = Counter()
    address_counts: Counter[str] = Counter()
    polite_hits = rough_hits = soft_hits = archaic_hits = kansai_hits = 0

    for r in rows:
        jp = r["jp_clean"] or ""
        if not jp:
            continue
        for label, pat in PRONOUN_PATTERNS:
            hits = len(pat.findall(jp))
            if hits:
                pronoun_counts[label] += hits
        if POLITE_RE.search(jp):
            polite_hits += 1
        if ROUGH_RE.search(jp):
            rough_hits += 1
        if SOFT_RE.search(jp):
            soft_hits += 1
        if ARCHAIC_RE.search(jp):
            archaic_hits += 1
        if KANSAI_RE.search(jp):
            kansai_hits += 1

        for base, suffix in ADDRESS_RE.findall(jp):
            if base in ADDRESS_STOPWORDS or (suffix == "さん" and len(base) <= 1):
                continue
            address_counts[f"{base}{suffix}"] += 1

    polite_pct = round(100 * polite_hits / max(1, total))
    rough_pct = round(100 * rough_hits / max(1, total))
    soft_pct = round(100 * soft_hits / max(1, total))
    archaic_pct = round(100 * archaic_hits / max(1, total))
    kansai_pct = round(100 * kansai_hits / max(1, total))

    if kansai_pct >= 8:
        tone = "Playful Kansai-ben"
    elif polite_pct >= 45:
        tone = "Polite/formal (desu/masu)"
    elif polite_pct >= 22:
        tone = "Polite-casual mix"
    elif archaic_pct >= 5:
        tone = "Measured, dignified/veteran"
    elif rough_pct >= 12:
        tone = "Casual, rough/blunt"
    elif soft_pct >= 8:
        tone = "Warm/feminine casual"
    else:
        tone = "Casual, direct"

    top_pronouns: list[str] = []
    if pronoun_counts:
        mc = pronoun_counts.most_common(2)
        p1, c1 = mc[0]
        if c1 >= 3:
            top_pronouns.append(p1)
            if len(mc) > 1 and mc[1][1] >= 5 and mc[1][1] >= 0.10 * c1:
                top_pronouns.append(mc[1][0])
    pronoun_str = f"Uses {'/'.join(top_pronouns)}" if top_pronouns else "No dominant 1st-person pronoun"
    top_addresses = [addr for addr, c in address_counts.most_common(8) if c >= 2]

    register_parts = [f"{tone} ({pronoun_str}; {polite_pct}% polite, {rough_pct}% rough across {total} lines)."]
    if top_addresses:
        register_parts.append(f"Spoken address forms: {', '.join(top_addresses)}.")

    voice_entry = {
        "jp_name": en_to_jp.get(speaker_en, ""),
        "line_count": total,
        "voiced_count": voiced,
        "register": " ".join(register_parts),
    }

    voiced_cands = [r for r in rows if r["voice_id"] is not None and 12 <= len(r["jp_clean"] or "") <= 70]
    pool = voiced_cands if len(voiced_cands) >= 5 else [r for r in rows if 12 <= len(r["jp_clean"] or "") <= 70]
    step = max(1, len(pool) // 6)
    samples = [
        {
            "id": r["id"],
            "scene": f"{r['file_name']}::{r['fn_name']}",
            "jp": (r["jp_clean"] or "").replace("\n", " "),
            "nisa": (r["en_clean"] or "").replace("\n", " "),
        }
        for r in pool[::step][:6]
    ]

    debug_entry = {
        **voice_entry,
        "pronouns": dict(pronoun_counts.most_common(5)),
        "stats_pct": {
            "polite": polite_pct, "rough": rough_pct, "soft": soft_pct,
            "archaic": archaic_pct, "kansai": kansai_pct,
        },
        "top_addresses": dict(address_counts.most_common(12)),
        "samples": samples,
    }
    return voice_entry, debug_entry


def main() -> None:
    ap = argparse.ArgumentParser(description="Auto-generate glossary/cast_sheet.json from db/daybreak.db.")
    ap.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    ap.add_argument("--glossary", default=Path("glossary/base_glossary.json"), type=Path, help="Path to base_glossary.json")
    ap.add_argument("--out", default=Path("glossary/cast_sheet.json"), type=Path, help="Output cast_sheet.json path")
    ap.add_argument("--samples-out", default=Path("glossary/cast_samples.json"), type=Path, help="Output cast_samples.json path")
    ap.add_argument("--top", type=int, default=90, help="Max number of speakers to include (default: 90)")
    ap.add_argument("--min-lines", type=int, default=25, help="Minimum lines to include a speaker (default: 25)")
    args = ap.parse_args()

    if not args.db.exists():
        raise SystemExit(f"Database not found: {args.db}")

    en_to_jp = load_en_to_jp_names(args.glossary)

    core_terms = dict(DEFAULT_CORE_TERMS)
    if args.out.exists():
        existing = json.loads(args.out.read_text(encoding="utf-8"))
        core_terms.update(existing.get("core_terms", {}))
        # Ensure Holo Core fix stays enforced
        if core_terms.get("ホロウコア") == "Hollow Core":
            core_terms["ホロウコア"] = "Holo Core"

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    speaker_rows = conn.execute(
        """
        SELECT speaker_en, COUNT(*) AS cnt
        FROM dialogues
        WHERE speaker_en IS NOT NULL
          AND TRIM(speaker_en) != ''
          AND speaker_en NOT LIKE 'ID:%'
          AND speaker_en NOT IN ('System', 'Narration', 'Unknown', '???')
        GROUP BY speaker_en
        HAVING cnt >= ?
        ORDER BY cnt DESC
        LIMIT ?
        """,
        (args.min_lines, args.top),
    ).fetchall()

    cast_voices: dict[str, dict] = {}
    debug_profiles: dict[str, dict] = {}

    for sp_row in speaker_rows:
        speaker_en = sp_row["speaker_en"]
        rows = conn.execute(
            "SELECT id, file_name, fn_name, voice_id, jp_clean, en_clean FROM dialogues WHERE speaker_en = ? ORDER BY id",
            (speaker_en,),
        ).fetchall()
        voice_entry, debug_entry = analyze_speaker(speaker_en, rows, en_to_jp)
        cast_voices[speaker_en] = voice_entry
        debug_profiles[speaker_en] = debug_entry

    conn.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.samples_out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps({"style_rules": DEFAULT_STYLE_RULES, "core_terms": core_terms, "cast_voices": cast_voices}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    args.samples_out.write_text(
        json.dumps(debug_profiles, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print("=== Auto-Generated Cast Sheet Summary ===")
    print(f"Speakers profiled : {len(cast_voices)} (min_lines={args.min_lines}, top={args.top})")
    print(f"Saved cast sheet  : {args.out}")
    print(f"Saved debug file  : {args.samples_out}")


if __name__ == "__main__":
    main()