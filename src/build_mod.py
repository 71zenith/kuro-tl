#!/usr/bin/env python3
"""Incremental mod builder & deployer for Trails through Daybreak (Kuro no Kiseki).

Optionally pulls translations.db via rclone, applies overrides/*.json, backfills
verbatim NISA en_raw for pure UI notifications, pushes translations.db back,
injects translated .ing scripts (with hash-cached Ingert recompilation and
portrait-aware soft-wrapping), bundles t_active_voice.tbl, packs a .p3a mod
archive, and optionally installs or copies it.

Usage:
    python src/build_mod.py --install
    python src/build_mod.py --sync-ui-notifs --include-active-voice --install --push
    python src/build_mod.py --wrap-width 52 --portrait-wrap-width 46 --install
    python src/build_mod.py --debug-ids ruby --install
    python src/build_mod.py --copy-to ./dist
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

DEFAULT_STEAM_DIR = Path(
    os.environ.get(
        "KURO_STEAM_DIR",
        str(
            Path.home()
            / ".local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak"
        ),
    )
)
DEFAULT_REMOTE = os.environ.get("KURO_RCLONE_REMOTE", "gdrive:kuro-tl")
DEFAULT_OVERRIDES_DIR = Path("overrides")
DEFAULT_EN_DIR = Path("decompiled/en_script.ing")
DEFAULT_EN_TBL = Path("decompiled/en_tbl")
DEFAULT_BUILD_DIR = Path("build/kuro_mod")
DEFAULT_P3A_NAME = "99_kuro_retranslation.p3a"
DEFAULT_WRAP_WIDTH = 52
DEFAULT_PORTRAIT_WRAP_WIDTH = 46

# Match function declarations like `fn EV_00_01_00(...) {`
FN_RE = re.compile(r"^\s*(?:prelude\s+)?fn\s+([A-Za-z0-9_]+)\s*\(")
# Match system[5,X](...) calls
SYS5_START_RE = re.compile(r"system\[5,(6|8|12|13)\]\(")
# Strip angle-bracket control/expression/ruby tags for empty-line check
RUBY_RE = re.compile(r"<R>([^<]*)</R[^>]*>")
TAG_RE = re.compile(r"<[^>]+>")
# Leading box/scale/advance tags across the full corpus
LEADING_TAG_RE = re.compile(r"^(?:<(?:KR|KL|K|k|S\d+|s\d+)>)+")
# Portrait / side-portrait box tags (narrower text area)
PORTRAIT_TAG_RE = re.compile(r"<(?:KR|KL|K|k)>")
# All functional inline tags across the full corpus
AUDIT_TAG_RE = re.compile(
    r"<(?:KR|KL|K|k|S\d+|s\d+|C\d+|/C|B|/B|W\d+|w\d+|E\d+|I\d+|#[^>]+)>|\{item:\d+\}"
)
# Inline item / variable interpolation tokens
INTERP_TOKEN_RE = re.compile(r"(\{item:\d+\}|\{[^{}]+\})")
# Detect stray Japanese characters
JP_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
# Pure UI/system popups skipped by --debug-ids so item/mira banners stay clean
UI_NOTIF_RE = re.compile(
    r"(?:クエスト【|メイン４ｓｐｇ【|\{global_work\(|\{item:|"
    r"ミラの振り込みを確認した|ミラが振り込まれた|ＳＰが.*上がった|"
    r"が使えるようになりました|を修得しました|を受け取った|手に入れた|"
    r"同行するようになった|メインストーリーが進むので注意してください)"
)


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


def effective_wrap_width(
    text: str,
    en_raw: str | None,
    jp_raw: str | None,
    wrap_width: int,
    portrait_wrap_width: int,
) -> int:
    """Use portrait_wrap_width when the dialogue uses a side-portrait box (<KL>/<KR>/<K>/<k>)."""
    if portrait_wrap_width > 0 and (
        PORTRAIT_TAG_RE.search(text)
        or PORTRAIT_TAG_RE.search(en_raw or "")
        or PORTRAIT_TAG_RE.search(jp_raw or "")
    ):
        return portrait_wrap_width
    return wrap_width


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
                elif (
                    part.startswith("{")
                    and part.endswith("}")
                    and part[1:-1] in valid_var_exprs
                ):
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
        raw = (
            blob["translations"]
            if isinstance(blob, dict) and "translations" in blob
            else blob
        )
        for k, v in raw.items():
            if str(k).isdigit() and str(v).strip():
                out[int(k)] = str(v)

    if overrides_path and overrides_path.exists():
        ov = json.loads(overrides_path.read_text(encoding="utf-8"))
        raw_ov = ov["overrides"] if isinstance(ov, dict) and "overrides" in ov else ov
        applied = 0
        for k, v in raw_ov.items():
            if str(k).isdigit() and str(v).strip():
                out[int(k)] = str(v)
                applied += 1
        if applied:
            print(f"Applied {applied:,} manual override(s) from {overrides_path}")

    return out


def fetch_db_rows(
    db_path: Path, ids: list[int]
) -> dict[tuple[str, str], dict[tuple[str, int], dict]]:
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
                grouped[(d["category"], d["file_name"])][
                    (d["fn_name"], d["fn_seq"])
                ] = d
    finally:
        conn.close()
    return grouped


def apply_debug_id(
    text: str,
    lid: int,
    row: dict,
    pos: str = "end",
    color: str = "C4",
    scale: str = "S3",
) -> str:
    """Attach a compact ED9-native debug line ID while skipping pure UI popups."""
    sp = (row.get("speaker_en") or "").strip()
    if sp in {"", "Narration", "System"} and UI_NOTIF_RE.search(
        row.get("jp_raw") or ""
    ):
        return text
    if "{item:" in text or "{global_work(" in text:
        return text

    lead_m = re.match(r"^(?:<(?:KR|KL|K|k|S\d+|s\d+|C\d+)>)+", text)
    lead = lead_m.group(0) if lead_m else ""
    rest = text[len(lead) :]
    active_colors = re.findall(r"<C\d+>", lead)
    restore_color = active_colors[-1] if active_colors else "<C0>"

    c_open = f"<{color}>" if color else ""
    c_close = restore_color if color else ""
    s_open = f"<{scale}>" if (scale and pos == "end") else ""
    tag = f"{s_open}{c_open}[#{lid}]{c_close}"

    if pos == "ruby":
        wm = re.match(r"^([\.\-—\(\[\"\'\s]*)([A-Za-z0-9\'’\-]+)(.*)", rest, re.S)
        if wm and not any(ch in wm.group(2) for ch in "<>{}"):
            return f"{lead}{wm.group(1)}<R>{wm.group(2)}</R#{lid}>{wm.group(3)}"
        return f"{text} {tag}"

    if pos == "start":
        return f"{lead}{tag} {rest}"

    return f"{text} {tag}"


def inject_file(
    src_path: Path,
    target_rows: dict[tuple[str, int], dict],
    translations: dict[int, str],
    wrap_width: int,
    portrait_wrap_width: int,
    do_restore_tags: bool,
    debug_ids: bool = False,
    debug_id_pos: str = "end",
    debug_id_color: str = "C4",
    debug_id_scale: str = "S3",
) -> tuple[str, dict]:
    """Rewrite matching system[5,X] calls in a single .ing file."""
    lines = src_path.read_text(encoding="utf-8", errors="replace").splitlines()
    out_lines: list[str] = []

    current_fn = "<top>"
    fn_call_counts: Counter[str] = Counter()

    stats = {
        "injected": 0,
        "portrait_wrapped": 0,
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

        eff_w = effective_wrap_width(
            tr, row["en_raw"], row["jp_raw"], wrap_width, portrait_wrap_width
        )
        if eff_w > 0:
            wrapped = "\n\n".join(soft_wrap_page(p, eff_w) for p in tr.split("\n\n"))
            if wrapped != tr and eff_w == portrait_wrap_width and portrait_wrap_width != wrap_width:
                stats["portrait_wrapped"] += 1
            tr = wrapped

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

        if debug_ids:
            tr = apply_debug_id(
                tr,
                lid=lid,
                row=row,
                pos=debug_id_pos,
                color=debug_id_color,
                scale=debug_id_scale,
            )

        body_toks = encode_text_to_ing_tokens(tr, valid_var_exprs)
        new_args = prefix_toks + body_toks + suffix_toks
        rebuilt = f"{prefix_before_call}{', '.join(new_args)}{trailing_after_call}"

        out_lines.append(rebuilt)
        stats["injected"] += 1
        stats["matched_ids"].add(lid)
        i = j + 1

    return "\n".join(out_lines) + "\n", stats


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def run_step(cmd: list[str], label: str) -> None:
    print(f"\n==> {label}")
    print("    " + " ".join(cmd))
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise SystemExit(f"[ERROR] Step failed ({res.returncode}): {label}")


def sync_ui_notifications(daybreak_db: Path, tl_db: Path, dry_run: bool = False) -> int:
    """Replace already-translated pure UI/system popups in translations.db with NISA en_raw."""
    if not daybreak_db.exists():
        raise SystemExit(f"Missing corpus DB: {daybreak_db}")
    if not tl_db.exists():
        raise SystemExit(f"Missing translations DB: {tl_db}")

    dconn = sqlite3.connect(daybreak_db)
    tconn = sqlite3.connect(tl_db)
    try:
        existing = {
            row[0]: row[1]
            for row in tconn.execute("SELECT id, en_text FROM translations")
        }
        updates: list[tuple[str, str, int]] = []
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()

        for row_id, sp, jp_raw, en_raw in dconn.execute(
            "SELECT id, speaker_en, jp_raw, en_raw FROM dialogues"
        ):
            if row_id not in existing:
                continue
            if (sp or "").strip() not in {"", "Narration", "System"}:
                continue
            en_raw = (en_raw or "").strip()
            if not en_raw or not UI_NOTIF_RE.search(jp_raw or ""):
                continue
            if (existing[row_id] or "").strip() != en_raw:
                updates.append((en_raw, now, row_id))

        print(
            f"\n==> Sync UI notifications from NISA en_raw ({len(updates)} lines to update)"
        )
        if dry_run:
            for en_raw, _, row_id in updates[:10]:
                print(f"    [dry-run] #{row_id} -> {en_raw!r}")
            if len(updates) > 10:
                print(f"    ... and {len(updates) - 10} more")
            return len(updates)

        if updates:
            with tconn:
                tconn.executemany(
                    "UPDATE translations "
                    "SET en_text = ?, status = 'ok', qa_notes = 'ui_passthrough', "
                    "model = 'ui-passthrough', updated_at = ? "
                    "WHERE id = ?",
                    updates,
                )
            print(f"    Updated {len(updates)} UI notification lines to NISA en_raw.")
        else:
            print("    All UI notifications already match NISA en_raw.")
        return len(updates)
    finally:
        dconn.close()
        tconn.close()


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
                av_map[(int(gid), int(seq), int(vid))] = normalize_for_ed9(str(en_text))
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
                k = (
                    int(row.get("id", 0)),
                    int(row.get("int1", 0)),
                    int(row.get("long2", 0)),
                )
                if k in av_map:
                    row["voice_subtitle"] = av_map[k]
                    patched += 1

    tmp_json = out_tbl_path.with_suffix(".json")
    tmp_json.parent.mkdir(parents=True, exist_ok=True)
    tmp_json.write_text(
        json.dumps(blob, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    json2tbl = kuro_tools_dir / "json2tbl.py"
    if not json2tbl.exists():
        print(f"[WARN] Missing {json2tbl}; wrote patched JSON to {tmp_json} only.")
        return 0
    subprocess.run(
        [sys.executable, str(json2tbl.resolve()), str(tmp_json.resolve())],
        cwd=str(kuro_tools_dir),
        check=True,
    )
    candidates = [
        tmp_json.with_suffix(".tbl"),
        kuro_tools_dir / f"{tmp_json.stem}.tbl",
    ]
    generated_tbl = next((p for p in candidates if p.exists()), None)
    if generated_tbl is None:
        raise FileNotFoundError(f"json2tbl.py did not produce {tmp_json.stem}.tbl")
    if generated_tbl.resolve() != out_tbl_path.resolve():
        shutil.move(str(generated_tbl), str(out_tbl_path))
    tmp_json.unlink(missing_ok=True)
    print(f"Active voice: patched {patched:,} rows -> {out_tbl_path}")
    return patched


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Apply overrides, inject .ing (with portrait-aware wrapping), compile .dat, pack .p3a, and optionally install/copy."
    )
    ap.add_argument(
        "--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db"
    )
    ap.add_argument(
        "--tl",
        default=Path("db/translations.db"),
        type=Path,
        help="Path to translations.db",
    )
    ap.add_argument(
        "--overrides",
        default=DEFAULT_OVERRIDES_DIR,
        type=Path,
        help="Overrides directory or single JSON file (default: overrides)",
    )
    ap.add_argument(
        "--en-dir",
        default=DEFAULT_EN_DIR,
        type=Path,
        help="Decompiled EN .ing directory (default: decompiled/en_script.ing)",
    )
    ap.add_argument(
        "--en-tbl",
        default=DEFAULT_EN_TBL,
        type=Path,
        help="Decompiled EN .tbl JSON directory (default: decompiled/en_tbl)",
    )
    ap.add_argument(
        "--build-dir",
        default=DEFAULT_BUILD_DIR,
        type=Path,
        help="Working build output directory (default: build/kuro_mod)",
    )
    ap.add_argument(
        "--p3a-name",
        default=DEFAULT_P3A_NAME,
        help=f"Output .p3a archive filename (default: {DEFAULT_P3A_NAME})",
    )
    ap.add_argument(
        "--wrap-width",
        type=int,
        default=DEFAULT_WRAP_WIDTH,
        help=f"Max visible characters per line for standard boxes; 0 disables (default: {DEFAULT_WRAP_WIDTH})",
    )
    ap.add_argument(
        "--portrait-wrap-width",
        type=int,
        default=DEFAULT_PORTRAIT_WRAP_WIDTH,
        help=f"Max visible characters per line for side-portrait boxes (<KL>/<KR>/<K>/<k>); 0 uses --wrap-width (default: {DEFAULT_PORTRAIT_WRAP_WIDTH})",
    )
    ap.add_argument(
        "--no-restore-tags",
        action="store_true",
        help="Disable automatic restoration of dropped leading box/scale tags",
    )
    ap.add_argument(
        "--pull", action="store_true", help="Pull translations.db from rclone remote first"
    )
    ap.add_argument(
        "--push", action="store_true", help="Push updated translations.db to rclone remote"
    )
    ap.add_argument(
        "--remote",
        default=DEFAULT_REMOTE,
        help=f"rclone remote folder for --pull/--push (default: {DEFAULT_REMOTE}, or KURO_RCLONE_REMOTE env)",
    )
    ap.add_argument(
        "--skip-overrides", action="store_true", help="Skip applying overrides"
    )
    ap.add_argument(
        "--sync-ui-notifs",
        action="store_true",
        help="Backfill verbatim NISA en_raw for UI popups",
    )
    ap.add_argument(
        "--include-active-voice",
        action="store_true",
        help="Bundle table_en/t_active_voice.tbl",
    )
    ap.add_argument(
        "--force-recompile",
        action="store_true",
        help="Ignore hash cache and recompile all .dat",
    )
    ap.add_argument(
        "--debug-ids",
        nargs="?",
        const="end",
        default=None,
        choices=("end", "start", "ruby"),
        help="Embed [#ID] tags in dialogue boxes for QA (end|start|ruby; default: end)",
    )
    ap.add_argument(
        "--install", action="store_true", help="Copy packed .p3a into Steam mods/"
    )
    ap.add_argument(
        "--steam-dir",
        default=DEFAULT_STEAM_DIR,
        type=Path,
        help="Game install directory for --install (or set KURO_STEAM_DIR env)",
    )
    ap.add_argument(
        "--copy-to",
        default=None,
        type=Path,
        help="Copy packed .p3a to a custom directory",
    )
    ap.add_argument(
        "--show-warnings",
        action="store_true",
        help="Print all tag/line-wrap injection warnings",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview overrides/UI sync without writing DB or building",
    )
    args = ap.parse_args()

    if args.pull and not args.dry_run:
        run_step(
            ["rclone", "copyto", f"{args.remote}/translations.db", str(args.tl)],
            f"Pull translations.db from {args.remote}",
        )

    if not args.tl.exists():
        raise SystemExit(f"Missing {args.tl}. Pull it first with --pull or rclone.")

    apply_ov_script = Path(__file__).resolve().parent / "apply_overrides.py"
    if not args.skip_overrides and args.overrides.exists():
        has_ov = (
            any(args.overrides.glob("*.json"))
            if args.overrides.is_dir()
            else args.overrides.is_file()
        )
        if has_ov and apply_ov_script.exists():
            flag = "--dir" if args.overrides.is_dir() else "--overrides"
            ov_cmd = [
                sys.executable,
                str(apply_ov_script),
                flag,
                str(args.overrides),
                "--tl",
                str(args.tl),
                "--db",
                str(args.db),
            ]
            if args.dry_run:
                ov_cmd.append("--dry-run")
            run_step(ov_cmd, f"Apply overrides from {args.overrides}")

    if args.sync_ui_notifs:
        sync_ui_notifications(args.db, args.tl, dry_run=args.dry_run)

    if args.dry_run:
        print("\n[dry-run] Stopping before .ing compilation and .p3a packing.")
        return

    if args.push:
        run_step(
            ["rclone", "copyto", str(args.tl), f"{args.remote}/translations.db"],
            f"Push updated translations.db to {args.remote}",
        )

    ingert_bin = Path("tools/Ingert/target/release/ingert")
    p3a_script = Path("tools/kuro_dlc_tool/p3a_archive.py")
    if not ingert_bin.exists():
        raise SystemExit(f"Missing Ingert binary at {ingert_bin}")
    if not p3a_script.exists():
        raise SystemExit(f"Missing p3a_archive.py at {p3a_script}")

    translations = load_translations(args.tl)
    if not translations:
        raise SystemExit(f"No translations found in {args.tl}")

    grouped = fetch_db_rows(args.db, sorted(translations.keys()))
    print(
        f"\n==> Inject & compile ({len(translations):,} lines across {len(grouped)} .ing files | "
        f"wrap={args.wrap_width}, portrait_wrap={args.portrait_wrap_width})"
    )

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
    total_portrait_wrapped = 0
    all_warnings: list[tuple[int, str]] = []

    for (category, file_name), target_rows in sorted(grouped.items()):
        src_path = args.en_dir / category / file_name
        if not src_path.exists():
            print(f"[WARN] Missing source .ing: {src_path}")
            continue

        new_content, stats = inject_file(
            src_path=src_path,
            target_rows=target_rows,
            translations=translations,
            wrap_width=args.wrap_width,
            portrait_wrap_width=args.portrait_wrap_width,
            do_restore_tags=not args.no_restore_tags,
            debug_ids=args.debug_ids is not None,
            debug_id_pos=args.debug_ids or "end",
        )
        total_injected += stats["injected"]
        total_portrait_wrapped += stats["portrait_wrapped"]
        all_warnings.extend(stats["warnings"])

        rel_key = f"{category}/{file_name}"
        content_hash = sha256_text(new_content)
        dat_path = (
            mod_root / "script_en" / category / Path(file_name).with_suffix(".dat").name
        )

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
        f"\nInjected {total_injected:,} lines (portrait-wrapped: {total_portrait_wrapped:,}) | "
        f"Compiled {compiled_cnt} .dat file(s), reused {cached_cnt} cached | "
        f"Warnings: {len(all_warnings)}"
    )
    if args.show_warnings and all_warnings:
        for lid, msg in all_warnings:
            print(f"  #{lid}: {msg}")

    if args.include_active_voice:
        patch_active_voice_tbl(
            tl_db=args.tl,
            en_tbl_json=args.en_tbl / "t_active_voice.json",
            out_tbl_path=mod_root / "table_en" / "t_active_voice.tbl",
            kuro_tools_dir=Path("tools/KuroTools"),
        )

    print(f"\n==> Pack {args.p3a_name}")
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
    p3a_candidates = [
        p3a_script.parent / args.p3a_name,
        Path.cwd() / args.p3a_name,
    ]
    produced_p3a = next((p for p in p3a_candidates if p.exists()), None)
    if produced_p3a is None:
        raise FileNotFoundError(f"p3a_archive.py did not produce {args.p3a_name}")
    final_p3a = args.build_dir / args.p3a_name
    final_p3a.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(produced_p3a), str(final_p3a))
    size_mb = final_p3a.stat().st_size / (1024 * 1024)
    print(f"Packed: {final_p3a} ({size_mb:.2f} MiB)")

    if args.install:
        mods_dir = args.steam_dir / "mods"
        mods_dir.mkdir(parents=True, exist_ok=True)
        dst_mod = mods_dir / args.p3a_name
        shutil.copy2(final_p3a, dst_mod)
        print(f"Installed to Steam mods/: {dst_mod}")

    if args.copy_to is not None:
        args.copy_to.mkdir(parents=True, exist_ok=True)
        dst = args.copy_to / args.p3a_name
        shutil.copy2(final_p3a, dst)
        print(f"Copied to: {dst}")


if __name__ == "__main__":
    main()