#!/usr/bin/env python3
"""
Auto-generate glossary/cast_sheet.json directly from db/daybreak.db and
glossary/base_glossary.json.

Analyzes every named speaker's actual Japanese lines to extract:
  - Total & voiced line counts
  - Dominant Japanese first-person pronoun (俺, 私, 僕, あたし, わし, うち, etc.)
  - Politeness / rough / soft / archaic / Kansai-ben speech ratios
  - Exact honorifics & nickname forms they actually speak (e.g., ヴァンさん, ユメ坊)
  - Representative voiced JP+EN sample lines (saved to glossary/cast_samples.json)

Preserves existing core_terms from glossary/cast_sheet.json if present.

Run from the kuro-tl repo root:
    uv run python src/build_cast_sheet.py
    uv run python src/build_cast_sheet.py --top 60 --min-lines 40
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path.cwd()
DB_PATH = ROOT / "db" / "daybreak.db"
BASE_GLOSSARY_PATH = ROOT / "glossary" / "base_glossary.json"
CAST_SHEET_PATH = ROOT / "glossary" / "cast_sheet.json"
SAMPLES_OUT_PATH = ROOT / "glossary" / "cast_samples.json"

DEFAULT_STYLE_RULES = [
    "Translate faithfully from Japanese (jp) into natural, idiomatic English that matches the speaker's tone, emotion, and pacing for Japanese-audio playthroughs.",
    "Use 'ref' ONLY as a secondary reference to verify proper-noun spellings, speaker/target pronouns (he/she, I/you), and context. NEVER copy unprompted slang, profanity, jokes, or added filler from 'ref' that are absent in 'jp'.",
    "Preserve the EXACT Japanese honorific or nickname suffix spoken in 'jp' (-san, -kun, -chan, -sama, -bo for 坊, senpai, sensei, etc.) ONLY when that exact suffix appears in 'jp'. NEVER substitute -chan for another suffix like 坊, and never drop or invent honorifics.",
    "Keep Japanese vocalizations, fillers, and laughs in romaji when they appear in 'jp' and match the speaker's tone (e.g., 'e-etto...', 'fufu...', 'kusukusu...'), matching the actual Japanese sound rather than changing the vibe (never turn soft クスクス into villainous 'kukuku').",
    "Keep dialogue concise and punchy for in-game text boxes (roughly similar length to 'ref').",
    "Preserve ONLY control tags that literally appear in 'jp' (<k>, <K>, <KR>, <S5>, <s40>, <C0>, <C1>, <C2>, <w1000>, <w2500>, <w4000>, {item:...}) verbatim. NEVER invent new tags.",
    "NEVER output Markdown (*, _, `), raw <R> ruby tags, or Japanese kana/kanji. Use standard ASCII English punctuation (..., —, straight quotes, !) rather than full-width Japanese punctuation (……, ──, ！, 《》, 『』).",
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
    "ホロウコア": "Hollow Core",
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

# Japanese first-person pronoun detectors (guarded against verb substrings like かわし/まわし)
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

# Capture real name + honorific/suffix combinations spoken in dialogue
ADDRESS_RE = re.compile(
    r"([\u30a1-\u30f6ー]{2,8}|[\u4e00-\u9fff]{2,4})"
    r"(さん|ちゃん|くん|君|様|さま|先輩|先生|師匠|所長|坊|嬢|殿(?!下)|氏|にいちゃん|兄ちゃん|姉ちゃん|ねえちゃん)"
)

# Common non-name false positives before さん/坊/殿/etc.
ADDRESS_STOPWORDS = {
    "お客",
    "お前",
    "皆",
    "みな",
    "みんな",
    "どなた",
    "誰",
    "オッ",
    "おっ",
    "おじ",
    "おば",
    "お兄",
    "お姉",
    "お嬢",
    "奥",
    "旦那",
    "ご主人",
    "あんた",
    "そっち",
    "こっち",
    "あっち",
    "本当",
    "自分",
    "相手",
    "人間",
    "連中",
    "奴ら",
    "学校",
    "警察",
    "協会",
    "事務所",
    "遊撃士",
    "苦労",
    "親父",
    "曾祖父",
    "祖母",
    "公太子",
}


def load_en_to_jp_names() -> dict[str, str]:
    mapping: dict[str, str] = {}
    if BASE_GLOSSARY_PATH.exists():
        base = json.loads(BASE_GLOSSARY_PATH.read_text(encoding="utf-8"))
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
    polite_hits = 0
    rough_hits = 0
    soft_hits = 0
    archaic_hits = 0
    kansai_hits = 0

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
            if base in ADDRESS_STOPWORDS:
                continue
            if suffix == "さん" and len(base) <= 1:
                continue
            address_counts[f"{base}{suffix}"] += 1

    polite_pct = round(100 * polite_hits / max(1, total))
    rough_pct = round(100 * rough_hits / max(1, total))
    soft_pct = round(100 * soft_hits / max(1, total))
    archaic_pct = round(100 * archaic_hits / max(1, total))
    kansai_pct = round(100 * kansai_hits / max(1, total))

    # Determine speech tone label from corpus ratios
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

    # Only include secondary pronoun if it's >= 10% of the primary pronoun count
    top_pronouns: list[str] = []
    if pronoun_counts:
        most_common = pronoun_counts.most_common(2)
        p1, c1 = most_common[0]
        if c1 >= 3:
            top_pronouns.append(p1)
            if len(most_common) > 1:
                p2, c2 = most_common[1]
                if c2 >= 5 and c2 >= 0.10 * c1:
                    top_pronouns.append(p2)
    pronoun_str = f"Uses {'/'.join(top_pronouns)}" if top_pronouns else "No dominant 1st-person pronoun"

    top_addresses = [addr for addr, c in address_counts.most_common(8) if c >= 2]

    register_parts = [
        f"{tone} ({pronoun_str}; {polite_pct}% polite, {rough_pct}% rough across {total} lines).",
    ]
    if top_addresses:
        register_parts.append(f"Spoken address forms: {', '.join(top_addresses)}.")

    voice_entry = {
        "jp_name": en_to_jp.get(speaker_en, ""),
        "line_count": total,
        "voiced_count": voiced,
        "register": " ".join(register_parts),
    }

    voiced_candidates = [
        r for r in rows
        if r["voice_id"] is not None and 12 <= len(r["jp_clean"] or "") <= 70
    ]
    pool = voiced_candidates if len(voiced_candidates) >= 5 else [
        r for r in rows if 12 <= len(r["jp_clean"] or "") <= 70
    ]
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
            "polite": polite_pct,
            "rough": rough_pct,
            "soft": soft_pct,
            "archaic": archaic_pct,
            "kansai": kansai_pct,
        },
        "top_addresses": dict(address_counts.most_common(12)),
        "samples": samples,
    }
    return voice_entry, debug_entry


def main() -> None:
    parser = argparse.ArgumentParser(description="Auto-generate cast_sheet.json from db/daybreak.db")
    parser.add_argument("--top", type=int, default=60, help="Max number of speakers to include (default: 60)")
    parser.add_argument("--min-lines", type=int, default=40, help="Minimum lines to include a speaker (default: 40)")
    args = parser.parse_args()

    if not DB_PATH.exists():
        raise FileNotFoundError(f"Database not found at {DB_PATH}. Run from the kuro-tl repo root.")

    en_to_jp = load_en_to_jp_names()

    core_terms = dict(DEFAULT_CORE_TERMS)
    if CAST_SHEET_PATH.exists():
        existing = json.loads(CAST_SHEET_PATH.read_text(encoding="utf-8"))
        core_terms.update(existing.get("core_terms", {}))

    conn = sqlite3.connect(DB_PATH)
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
            """
            SELECT id, file_name, fn_name, voice_id, jp_clean, en_clean
            FROM dialogues
            WHERE speaker_en = ?
            ORDER BY id
            """,
            (speaker_en,),
        ).fetchall()
        voice_entry, debug_entry = analyze_speaker(speaker_en, rows, en_to_jp)
        cast_voices[speaker_en] = voice_entry
        debug_profiles[speaker_en] = debug_entry

    conn.close()

    CAST_SHEET_PATH.parent.mkdir(parents=True, exist_ok=True)
    cast_payload = {
        "style_rules": DEFAULT_STYLE_RULES,
        "core_terms": core_terms,
        "cast_voices": cast_voices,
    }
    CAST_SHEET_PATH.write_text(
        json.dumps(cast_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    SAMPLES_OUT_PATH.write_text(
        json.dumps(debug_profiles, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("=== Auto-Generated Cast Sheet Summary ===")
    print(f"Speakers profiled : {len(cast_voices)} (min_lines={args.min_lines}, top={args.top})")
    print(f"Saved cast sheet  : {CAST_SHEET_PATH}")
    print(f"Saved debug file  : {SAMPLES_OUT_PATH}\n")
    print(f"{'Speaker':<18} {'JP Name':<14} {'Lines':>6} {'Voiced':>6}  Profile")
    print("-" * 96)
    for sp, info in list(cast_voices.items())[:25]:
        print(
            f"{sp:<18} {info['jp_name']:<14} {info['line_count']:>6} "
            f"{info['voiced_count']:>6}  {info['register'][:68]}"
        )


if __name__ == "__main__":
    main()