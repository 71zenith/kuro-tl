#!/usr/bin/env python3
"""
In-place dialogue reinjector for Trails through Daybreak (.ing scripts).

Accepts either a translation JSON (pilot output) or a SQLite checkpoint DB
(db/translations.db from the full-game Colab runner), plus optional manual
overrides JSON exported from src/inspect_tl.py.

Rewrites ONLY the text, line-break (10), page-break (12), and interpolation
(17/18) arguments inside matching system[5,{6,8,12,13}](...) calls in
decompiled/en_script.ing/, leaving speaker IDs, expression tags (<#E_...>),
inline voice IDs (11, <voice_id>), and display flags untouched.

Usage (from repo root):
    uv run python src/inject_ing.py \
        --input db/translations.db \
        --overrides db/overrides.json \
        --out-dir build/kuro_mod/ing
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

# Match function declarations like `fn EV_00_01_00(...) {`
FN_RE = re.compile(r"^\s*(?:prelude\s+)?fn\s+([A-Za-z0-9_]+)\s*\(")
# Match system[5,X](...) calls
SYS5_START_RE = re.compile(r"system\[5,(6|8|12|13)\]\(")
# Strip angle-bracket control/expression/ruby tags for empty-line check
RUBY_RE = re.compile(r"<R>([^<]*)</R[^>]*>")
TAG_RE = re.compile(r"<[^>]+>")
# Leading box/scale/advance tags across the full 73k-line corpus
LEADING_TAG_RE = re.compile(r"^(?:<(?:KR|KL|K|k|S\d+|s\d+)>)+")
# All functional inline tags across the full 73k-line corpus
AUDIT_TAG_RE = re.compile(
    r"<(?:KR|KL|K|k|S\d+|s\d+|C\d+|/C|B|/B|W\d+|w\d+|E\d+|I\d+|#[^>]+)>|\{item:\d+\}"
)
# Inline item / variable interpolation tokens
INTERP_TOKEN_RE = re.compile(r"(\{item:\d+\}|\{[^{}]+\})")
# Detect stray Japanese characters
JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def split_top_level_args(arg_str: str) -> list[str]:
    """Split a call's argument list on commas outside quotes and parentheses."""
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    escape = False
    for ch in arg_str:
        if escape:
            cur.append(ch)
            escape = False
            continue
        if in_str:
            cur.append(ch)
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
        elif ch in "([":
            depth += 1
            cur.append(ch)
        elif ch in ")]":
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def unquote_ing_str(token: str) -> str | None:
    """Extract string literal from an Ingert arg (stripping optional `123@` prefix)."""
    m = re.match(r'^(?:\d+@)?("(?:\\.|[^"\\])*")$', token)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return m.group(1)[1:-1]


def strip_tags(text: str) -> str:
    text = RUBY_RE.sub(r"\1", text)
    text = TAG_RE.sub("", text)
    return text.strip()


def normalize_for_ed9(text: str) -> str:
    """Normalize punctuation to ED9-safe UTF-8 while preserving tags and diacritics."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("“", '"').replace("”", '"')
    text = text.replace("‘", "'").replace("’", "'")
    text = text.replace("……", "...").replace("…", "...")
    text = text.replace("──", "—")
    text = text.replace("～", "~").replace("〜", "~")
    text = re.sub(r"([❤♪])\.", r"\1", text)
    # Collapse stray double spaces while preserving newlines
    lines = [re.sub(r" {2,}", " ", ln).rstrip() for ln in text.split("\n")]
    return "\n".join(lines).strip()


def restore_leading_tags(
    translated: str, en_raw: str | None, jp_raw: str | None
) -> tuple[str, str | None]:
    """
    Deterministically restore leading box/scale tags (<KR>, <KL>, <K>, <k>, <S#>, <s#>)
    present at the start of the source line if dropped.
    """
    src = en_raw or jp_raw or ""
    m = LEADING_TAG_RE.match(src)
    if not m:
        return translated, None
    lead = m.group(0)
    if translated.startswith(lead):
        return translated, None
    tags = re.findall(r"<[^>]+>", lead)
    missing = [t for t in tags if t not in translated]
    if not missing:
        return translated, None
    prefix = "".join(missing)
    return prefix + translated, prefix


def visible_len(s: str) -> int:
    """Length of string excluding ED9 <...> control/color/wait tags."""
    return len(TAG_RE.sub("", s))


def soft_wrap_page(page_text: str, max_width: int) -> str:
    """
    Soft-wrap lines exceeding max_width visible characters without splitting
    ED9 <...> tags or {item:...} placeholders. Preserves existing short lines.
    """
    if max_width <= 0:
        return page_text
    out_lines: list[str] = []
    for raw_line in page_text.split("\n"):
        if visible_len(raw_line) <= max_width:
            out_lines.append(raw_line)
            continue
        words = raw_line.split(" ")
        cur = ""
        for w in words:
            if not cur:
                cur = w
            elif visible_len(cur) + 1 + visible_len(w) <= max_width:
                cur += " " + w
            else:
                out_lines.append(cur)
                cur = w
        if cur:
            out_lines.append(cur)
    return "\n".join(out_lines)


def classify_call_args(args: list[str]) -> tuple[list[str], list[str], set[str], str]:
    """
    Inspect a system[5,X](...) call's arguments to match build_db.py's clean_text
    check and separate non-text tokens (speaker_id, expression tags, inline voice
    IDs, box flags) from the replaceable dialogue body.
    """
    if not args:
        return [], [], set(), ""

    items: list[tuple[str, list[str], str]] = []
    items.append(("meta", [args[0]], ""))
    valid_var_exprs: set[str] = set()

    k = 1
    while k < len(args):
        tok = args[k]
        s = unquote_ing_str(tok)
        if s is not None:
            if s.startswith("<#") and s.endswith(">"):
                items.append(("meta", [tok], ""))
            else:
                items.append(("text", [tok], s))
        else:
            clean_tok = re.sub(r"^\d+@", "", tok)
            if clean_tok == "10":
                items.append(("text", [tok], "\n"))
            elif clean_tok == "12":
                items.append(("text", [tok], "\n\n"))
            elif clean_tok == "11" and k + 1 < len(args):
                nxt = re.sub(r"^\d+@", "", args[k + 1])
                if re.fullmatch(r"\d+", nxt):
                    items.append(("meta", [tok, args[k + 1]], ""))
                    k += 1
                else:
                    items.append(("meta", [tok], ""))
            elif clean_tok == "17" and k + 1 < len(args):
                nxt = re.sub(r"^\d+@", "", args[k + 1])
                items.append(("text", [tok, args[k + 1]], f"{{item:{nxt}}}"))
                k += 1
            elif clean_tok == "18" and k + 1 < len(args):
                expr = args[k + 1]
                valid_var_exprs.add(expr)
                items.append(("text", [tok, expr], f"{{{expr}}}"))
                k += 1
            else:
                items.append(("meta", [tok], ""))
        k += 1

    raw_text = "".join(t for kind, _, t in items if kind == "text")
    clean_text = strip_tags(raw_text)

    text_indices = [idx for idx, (kind, _, _) in enumerate(items) if kind == "text"]
    if not text_indices:
        all_meta = [t for _, toks, _ in items for t in toks]
        return all_meta, [], valid_var_exprs, clean_text

    first_t, last_t = text_indices[0], text_indices[-1]
    prefix_tokens: list[str] = []
    suffix_tokens: list[str] = []

    for idx, (kind, toks, _) in enumerate(items):
        if idx < first_t:
            prefix_tokens.extend(toks)
        elif idx > last_t:
            suffix_tokens.extend(toks)
        elif kind == "meta":
            prefix_tokens.extend(toks)

    return prefix_tokens, suffix_tokens, valid_var_exprs, clean_text


def encode_text_to_ing_tokens(text: str, valid_var_exprs: set[str]) -> list[str]:
    """Encode translated dialogue text into ED9 .ing argument tokens."""
    tokens: list[str] = []
    pages = text.split("\n\n")
    for p_idx, page in enumerate(pages):
        if p_idx > 0:
            tokens.append("12")
        lines = page.split("\n")
        for l_idx, line in enumerate(lines):
            if l_idx > 0:
                tokens.append("10")
            if not line:
                continue
            parts = INTERP_TOKEN_RE.split(line)
            for part in parts:
                if not part:
                    continue
                m_item = re.fullmatch(r"\{item:(\d+)\}", part)
                if m_item:
                    tokens.extend(["17", m_item.group(1)])
                elif part.startswith("{") and part.endswith("}") and part[1:-1] in valid_var_exprs:
                    tokens.extend(["18", part[1:-1]])
                else:
                    tokens.append(json.dumps(part, ensure_ascii=False))
    return tokens


def load_translations(path: Path, overrides_path: Path | None = None) -> dict[int, str]:
    """Load translations from a SQLite checkpoint DB (.db/.sqlite) or JSON file."""
    out: dict[int, str] = {}
    if path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
        conn = sqlite3.connect(path)
        try:
            for lid, en_text in conn.execute(
                "SELECT id, en_text FROM translations WHERE en_text IS NOT NULL AND TRIM(en_text) != ''"
            ):
                out[int(lid)] = str(en_text)
        finally:
            conn.close()
    else:
        blob = json.loads(path.read_text(encoding="utf-8"))
        raw = blob["translations"] if isinstance(blob, dict) and "translations" in blob else blob
        for k, v in raw.items():
            if str(v).strip():
                out[int(k)] = str(v)

    if overrides_path and overrides_path.exists():
        ov = json.loads(overrides_path.read_text(encoding="utf-8"))
        raw_ov = ov["overrides"] if isinstance(ov, dict) and "overrides" in ov else ov
        applied = 0
        for k, v in raw_ov.items():
            if str(v).strip():
                out[int(k)] = str(v)
                applied += 1
        if applied:
            print(f"Applied {applied:,} manual override(s) from {overrides_path}")

    return out


def fetch_db_rows(db_path: Path, ids: list[int]) -> dict[tuple[str, str], dict[tuple[str, int], dict]]:
    """Group DB dialogue metadata by (category, file_name) -> {(fn_name, fn_seq): row_dict}."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    grouped: dict[tuple[str, str], dict[tuple[str, int], dict]] = defaultdict(dict)
    try:
        for i in range(0, len(ids), 900):
            batch = ids[i : i + 900]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT id, category, file_name, fn_name, fn_seq, opcode,
                       speaker_en, jp_raw, en_raw
                FROM dialogues
                WHERE id IN ({placeholders})
                """,
                batch,
            ).fetchall()
            for r in rows:
                d = dict(r)
                grouped[(d["category"], d["file_name"])][(d["fn_name"], d["fn_seq"])] = d
    finally:
        conn.close()
    return grouped


def inject_file(
    src_path: Path,
    target_rows: dict[tuple[str, int], dict],
    translations: dict[int, str],
    wrap_width: int,
    do_restore_tags: bool,
) -> tuple[str, dict]:
    """Rewrite matching system[5,X] calls in a single .ing file."""
    lines = src_path.read_text(encoding="utf-8", errors="replace").splitlines()
    out_lines: list[str] = []

    current_fn = "<top>"
    fn_call_counts: Counter[str] = Counter()

    stats = {
        "injected": 0,
        "restored_tags": [],
        "warnings": [],
        "matched_ids": set(),
    }

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        fn_m = FN_RE.match(line)
        if fn_m:
            current_fn = fn_m.group(1)

        m = SYS5_START_RE.search(line)
        if not m:
            out_lines.append(line)
            i += 1
            continue

        prefix_before_call = line[: m.end()]
        buf = line[m.end() :]
        j = i
        while ");" not in buf and j + 1 < n:
            j += 1
            buf += "\n" + lines[j]

        end_idx = buf.rfind(");")
        if end_idx == -1:
            out_lines.extend(lines[i : j + 1])
            i = j + 1
            continue

        arg_str = buf[:end_idx]
        trailing_after_call = buf[end_idx:]
        args = split_top_level_args(arg_str)
        prefix_toks, suffix_toks, valid_var_exprs, clean_text = classify_call_args(args)

        if not clean_text:
            out_lines.extend(lines[i : j + 1])
            i = j + 1
            continue

        fn_call_counts[current_fn] += 1
        key = (current_fn, fn_call_counts[current_fn])
        row = target_rows.get(key)

        if row is None or row["id"] not in translations:
            out_lines.extend(lines[i : j + 1])
            i = j + 1
            continue

        lid = row["id"]
        tr = normalize_for_ed9(translations[lid])

        if do_restore_tags:
            tr, restored = restore_leading_tags(tr, row["en_raw"], row["jp_raw"])
            if restored:
                stats["restored_tags"].append((lid, restored))

        if wrap_width > 0:
            tr = "\n\n".join(soft_wrap_page(p, wrap_width) for p in tr.split("\n\n"))

        src_for_audit = row["jp_raw"] or row["en_raw"] or ""
        exp_tags = sorted(AUDIT_TAG_RE.findall(src_for_audit))
        got_tags = sorted(AUDIT_TAG_RE.findall(tr))
        if exp_tags != got_tags:
            stats["warnings"].append(
                (lid, f"tag mismatch (expected={exp_tags}, got={got_tags})")
            )
        if JP_CHAR_RE.search(tr):
            stats["warnings"].append((lid, "Japanese characters detected in output"))
        for p_idx, page in enumerate(tr.split("\n\n")):
            line_cnt = len(page.split("\n"))
            if line_cnt > 3:
                stats["warnings"].append(
                    (lid, f"page {p_idx + 1} has {line_cnt} lines (>3 may crowd box)")
                )

        body_toks = encode_text_to_ing_tokens(tr, valid_var_exprs)
        new_args = prefix_toks + body_toks + suffix_toks
        rebuilt = f"{prefix_before_call}{', '.join(new_args)}{trailing_after_call}"

        out_lines.append(rebuilt)
        stats["injected"] += 1
        stats["matched_ids"].add(lid)
        i = j + 1

    return "\n".join(out_lines) + "\n", stats


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Inject translated dialogue (SQLite or JSON) into Trails through Daybreak .ing scripts."
    )
    parser.add_argument(
        "--input",
        required=True,
        type=Path,
        help="Path to translation SQLite DB (db/translations.db) or JSON",
    )
    parser.add_argument(
        "--overrides",
        default=None,
        type=Path,
        help="Optional manual overrides JSON (e.g. db/overrides.json)",
    )
    parser.add_argument(
        "--db",
        default=Path("db/daybreak.db"),
        type=Path,
        help="Path to SQLite corpus DB (default: db/daybreak.db)",
    )
    parser.add_argument(
        "--en-dir",
        default=Path("decompiled/en_script.ing"),
        type=Path,
        help="Root of decompiled English .ing scripts (default: decompiled/en_script.ing)",
    )
    parser.add_argument(
        "--out-dir",
        default=Path("build/kuro_mod/ing"),
        type=Path,
        help="Output directory for modified .ing files (default: build/kuro_mod/ing)",
    )
    parser.add_argument(
        "--wrap-width",
        default=64,
        type=int,
        help="Soft-wrap lines exceeding N visible chars (default: 64; 0 to disable)",
    )
    parser.add_argument(
        "--no-restore-tags",
        action="store_true",
        help="Disable automatic restoration of dropped leading tags",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print report without writing any .ing files",
    )
    args = parser.parse_args()

    translations = load_translations(args.input, args.overrides)
    if not translations:
        raise SystemExit(f"No translations found in {args.input}")

    grouped = fetch_db_rows(args.db, sorted(translations.keys()))
    total_expected = sum(len(v) for v in grouped.values())

    print(f"Loaded {len(translations):,} translations from {args.input}")
    print(f"Matched {total_expected:,} DB rows across {len(grouped)} .ing file(s)\n")

    total_injected = 0
    all_restored: list[tuple[int, str]] = []
    all_warnings: list[tuple[int, str]] = []
    written_files: list[Path] = []

    for (category, file_name), target_rows in sorted(grouped.items()):
        src_path = args.en_dir / category / file_name
        if not src_path.exists():
            print(f"[ERROR] Missing source file: {src_path}")
            continue

        new_content, stats = inject_file(
            src_path=src_path,
            target_rows=target_rows,
            translations=translations,
            wrap_width=args.wrap_width,
            do_restore_tags=not args.no_restore_tags,
        )

        total_injected += stats["injected"]
        all_restored.extend(stats["restored_tags"])
        all_warnings.extend(stats["warnings"])

        missing_ids = {r["id"] for r in target_rows.values()} - stats["matched_ids"]
        status = "OK" if not missing_ids else f"MISSING {len(missing_ids)}: {sorted(missing_ids)}"
        print(
            f"  {category}/{file_name:<16} -> {stats['injected']:>4}/{len(target_rows):<4} lines injected ({status})"
        )

        if not args.dry_run:
            dst_path = args.out_dir / category / file_name
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            dst_path.write_text(new_content, encoding="utf-8")
            written_files.append(dst_path)

    print(f"\nTotal injected: {total_injected:,}/{total_expected:,}")

    if all_restored:
        print(f"\nAuto-restored leading tags ({len(all_restored)}):")
        for lid, tag in all_restored[:25]:
            print(f"  #{lid}: +{tag}")
        if len(all_restored) > 25:
            print(f"  ... and {len(all_restored) - 25} more")

    if all_warnings:
        print(f"\nWarnings ({len(all_warnings)}):")
        for lid, msg in all_warnings[:30]:
            print(f"  #{lid}: {msg}")
        if len(all_warnings) > 30:
            print(f"  ... and {len(all_warnings) - 30} more")
    else:
        print("\nWarnings: 0 (all tags and line counts clean)")

    if not args.dry_run and written_files:
        print(f"\nWrote {len(written_files)} modified .ing file(s) to {args.out_dir}/")


if __name__ == "__main__":
    main()