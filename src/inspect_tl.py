#!/usr/bin/env python3
"""
Interactive translation inspector, offline Romaji visualizer, and human QA
verification workbench for Trails through Daybreak (Kuro no Kiseki).

Reads db/daybreak.db + db/translations.db + glossary/base_glossary.json
(+ optional overrides/ directory or JSON file) and generates a filterable,
editable 4-column HTML reviewer:
    Original Japanese -> Offline Romaji -> NISA EN -> Our Translation & QA

Features:
  - Per-line human verification (v key) with live progress bar & unverified filter
  - Preset + custom tags per line with one-click tag filter bar & tag search (tag:foo)
  - Live dialogue-box width & portrait-overflow indicator (46 chars for <KL>/<KR>/<K>/<k>, 52 standard)
  - Live Falcom tag parity check (<KL>, <C#>, <B>, {item:#}, etc.)
  - Quick editor actions: Copy NISA, Reset, Soft-Wrap, Verify
  - Speaker & scene dropdown filters + Active Voices mode (--active-voices)
  - Import & Export of overrides.json, review_marks.json, and full session backups

Optional offline Romaji support:
    pip install pykakasi   (or: uv add pykakasi)

Usage:
    python src/inspect_tl.py --chapter 04 --overrides overrides/ --open
    python src/inspect_tl.py --scene EV_04_01_00
    python src/inspect_tl.py --ids 5261 60654
    python src/inspect_tl.py --speaker Van --min-width 48
    python src/inspect_tl.py --active-voices --out build/inspect_av.html
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
import webbrowser
from pathlib import Path

try:
    import pykakasi  # type: ignore

    _KKS = pykakasi.kakasi()
except ImportError:
    _KKS = None

RUBY_RE = re.compile(r"<R>([^<]*)</R([^>]*)>")
TAG_RE = re.compile(r"<[^>]+>")
PORTRAIT_TAG_RE = re.compile(r"<(?:KL|KR|K|k)>")
AUDIT_TAG_RE = re.compile(
    r"<(?:KR|KL|K|k|S\d+|s\d+|C\d+|/C|B|/B|W\d+|w\d+|E\d+|I\d+|#[^>]+)>|\{item:\d+\}"
)


def to_romaji(jp_raw: str) -> str:
    """Convert JP text to offline Hepburn Romaji, honoring Falcom <R>base</Rreading> furigana."""
    if _KKS is None:
        return "(install pykakasi for offline Romaji)"
    txt = RUBY_RE.sub(lambda m: m.group(2) if m.group(2) else m.group(1), jp_raw or "")
    txt = TAG_RE.sub("", txt)
    out_lines = []
    for line in txt.split("\n"):
        if not line.strip():
            out_lines.append("")
            continue
        parts = _KKS.convert(line)
        rom = " ".join(p["hepburn"] for p in parts if p["hepburn"].strip())
        rom = re.sub(r"\s+([,.!?;:…—])", r"\1", rom)
        out_lines.append(rom)
    return "\n".join(out_lines)


def max_visible_len(text: str) -> int:
    if not text:
        return 0
    return max((len(TAG_RE.sub("", ln)) for ln in text.split("\n")), default=0)


def load_glossary(path: Path) -> list[dict]:
    if not path.exists():
        return []
    blob = json.loads(path.read_text(encoding="utf-8"))
    terms = blob.get("entries", blob.get("terms", blob)) if isinstance(blob, dict) else blob
    clean = []
    for t in terms:
        jp = str(t.get("jp", "")).strip()
        en = str(t.get("en", "")).strip()
        if len(jp) >= 2 and en:
            clean.append({"jp": jp, "en": en, "cat": str(t.get("category", ""))})
    clean.sort(key=lambda x: len(x["jp"]), reverse=True)
    return clean


def load_overrides(path: Path | None, active_voices: bool = False) -> dict[str, str]:
    """Load overrides from a single JSON file or all *.json files in a directory."""
    if not path or not path.exists():
        return {}
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    overrides: dict[str, str] = {}
    for fp in files:
        try:
            ov = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        raw_ov = ov["overrides"] if isinstance(ov, dict) and "overrides" in ov else ov
        if not isinstance(raw_ov, dict):
            continue
        for k, v in raw_ov.items():
            ks = str(k).strip()
            vs = str(v)
            if not vs.strip():
                continue
            if active_voices:
                if re.fullmatch(r"\d+:\d+:\d+", ks):
                    overrides[ks] = vs
            else:
                if ks.isdigit():
                    overrides[ks] = vs
    return overrides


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


def parse_id_list(raw_ids: list[str] | None) -> set[str]:
    if not raw_ids:
        return set()
    out: set[str] = set()
    for item in raw_ids:
        for tok in re.split(r"[,\s]+", item.strip()):
            tok = tok.lstrip("#")
            if tok:
                out.add(tok)
    return out


def fetch_dialogue_rows(
    corpus_db: Path,
    tl_db: Path,
    overrides_path: Path | None,
    chapter: str | None,
    scene: str | None,
    file_name: str | None,
    speaker: str | None,
    target_ids: set[str],
    voiced_only: bool,
    flagged_only: bool,
    untranslated_only: bool,
    min_width: int,
    search: str | None,
    only_translated: bool,
    limit: int,
) -> list[dict]:
    overrides = load_overrides(overrides_path, active_voices=False)

    tl_map: dict[int, dict] = {}
    if tl_db.exists():
        tconn = sqlite3.connect(tl_db)
        tconn.row_factory = sqlite3.Row
        try:
            for r in tconn.execute("SELECT id, en_text, status, qa_notes FROM translations"):
                tl_map[int(r["id"])] = {
                    "en_text": r["en_text"] or "",
                    "status": r["status"] or "ok",
                    "qa_notes": r["qa_notes"] or "",
                }
        finally:
            tconn.close()

    conn = sqlite3.connect(corpus_db)
    conn.row_factory = sqlite3.Row
    where = ["1=1"]
    params: list = []
    if scene:
        where.append("fn_name = ?")
        params.append(scene)
    if file_name:
        where.append("file_name = ?")
        params.append(file_name)
    if voiced_only:
        where.append("is_voiced = 1")
    if target_ids:
        int_ids = [int(x) for x in target_ids if x.isdigit()]
        if not int_ids:
            conn.close()
            return []
        placeholders = ",".join("?" for _ in int_ids)
        where.append(f"id IN ({placeholders})")
        params.extend(int_ids)

    rows = conn.execute(
        f"""
        SELECT id, category, file_name, fn_name, fn_seq, speaker_id, speaker_en,
               voice_id, is_voiced, jp_raw, en_raw, jp_clean, en_clean
        FROM dialogues
        WHERE {' AND '.join(where)}
        ORDER BY file_name, fn_name, fn_seq, id
        """,
        params,
    ).fetchall()
    conn.close()

    results = []
    q = (search or "").lower()
    sp_q = (speaker or "").lower()

    for r in rows:
        lid = int(r["id"])
        lid_str = str(lid)
        ch = infer_chapter(r["file_name"] or "", r["fn_name"] or "")
        if chapter and ch != chapter:
            continue
        sp_name = r["speaker_en"] or f"ID:{r['speaker_id']}"
        if sp_q and sp_q not in sp_name.lower():
            continue

        tl = tl_map.get(lid)
        has_tl = bool(tl and tl["en_text"].strip())
        has_ov = lid_str in overrides
        if untranslated_only and (has_tl or has_ov):
            continue
        if only_translated and not untranslated_only and not has_tl and not has_ov:
            continue

        en_ours = overrides.get(lid_str, tl["en_text"] if tl else "")
        status = "override" if has_ov else (tl["status"] if has_tl else "untranslated")
        qa_notes = tl["qa_notes"] if tl else ""
        if flagged_only and status != "flagged":
            continue
        if min_width > 0 and max_visible_len(en_ours) < min_width:
            continue
        if q:
            hay = f"#{lid} {sp_name} {r['jp_clean']} {r['en_clean']} {en_ours} {r['fn_name']}".lower()
            if q not in hay:
                continue

        jp_raw = r["jp_raw"] or ""
        en_raw = r["en_raw"] or ""
        src_for_tags = jp_raw or en_raw
        is_portrait = bool(
            PORTRAIT_TAG_RE.search(en_ours)
            or PORTRAIT_TAG_RE.search(en_raw)
            or PORTRAIT_TAG_RE.search(jp_raw)
        )
        results.append(
            {
                "id": lid_str,
                "chapter": ch,
                "file_name": r["file_name"] or "",
                "fn_name": r["fn_name"] or "",
                "speaker": sp_name,
                "voiced": bool(r["is_voiced"]),
                "jp_raw": jp_raw,
                "jp_clean": r["jp_clean"] or "",
                "nisa": r["en_clean"] or "",
                "ours": en_ours,
                "status": status,
                "qa_notes": qa_notes,
                "portrait": is_portrait,
                "exp_tags": sorted(AUDIT_TAG_RE.findall(src_for_tags)),
            }
        )
        if limit > 0 and len(results) >= limit:
            break
    return results


def fetch_active_voice_rows(
    corpus_db: Path,
    tl_db: Path,
    overrides_path: Path | None,
    target_ids: set[str],
    flagged_only: bool,
    untranslated_only: bool,
    min_width: int,
    search: str | None,
    only_translated: bool,
    limit: int,
) -> list[dict]:
    overrides = load_overrides(overrides_path, active_voices=True)

    tl_map: dict[str, dict] = {}
    if tl_db.exists():
        tconn = sqlite3.connect(tl_db)
        tconn.row_factory = sqlite3.Row
        try:
            tables = {
                r[0] for r in tconn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "active_voice_translations" in tables:
                for r in tconn.execute(
                    "SELECT group_id, seq_idx, voice_id, en_text, status, qa_notes "
                    "FROM active_voice_translations"
                ):
                    k = f"{r['group_id']}:{r['seq_idx']}:{r['voice_id']}"
                    tl_map[k] = {
                        "en_text": r["en_text"] or "",
                        "status": r["status"] or "ok",
                        "qa_notes": r["qa_notes"] or "",
                    }
        finally:
            tconn.close()

    conn = sqlite3.connect(corpus_db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT group_id, seq_idx, voice_id, jp_raw, en_raw, jp_clean, en_clean
        FROM active_voices
        WHERE jp_clean IS NOT NULL AND TRIM(jp_clean) != ''
        ORDER BY group_id, seq_idx, voice_id
        """
    ).fetchall()
    conn.close()

    results = []
    q = (search or "").lower()
    for r in rows:
        k = f"{r['group_id']}:{r['seq_idx']}:{r['voice_id']}"
        if target_ids and k not in target_ids:
            continue
        tl = tl_map.get(k)
        has_tl = bool(tl and tl["en_text"].strip())
        has_ov = k in overrides
        if untranslated_only and (has_tl or has_ov):
            continue
        if only_translated and not untranslated_only and not has_tl and not has_ov:
            continue
        en_ours = overrides.get(k, tl["en_text"] if tl else "")
        status = "override" if has_ov else (tl["status"] if has_tl else "untranslated")
        qa_notes = tl["qa_notes"] if tl else ""
        if flagged_only and status != "flagged":
            continue
        if min_width > 0 and max_visible_len(en_ours) < min_width:
            continue
        if q:
            hay = f"{k} {r['jp_clean']} {r['en_clean']} {en_ours}".lower()
            if q not in hay:
                continue
        results.append(
            {
                "id": k,
                "chapter": "active_v",
                "file_name": "t_active_voice.tbl",
                "fn_name": f"group_{r['group_id']}",
                "speaker": f"Voice {r['voice_id']}",
                "voiced": True,
                "jp_raw": r["jp_raw"] or "",
                "jp_clean": r["jp_clean"] or "",
                "nisa": r["en_clean"] or "",
                "ours": en_ours,
                "status": status,
                "qa_notes": qa_notes,
                "portrait": False,
                "exp_tags": sorted(AUDIT_TAG_RE.findall(r["jp_raw"] or r["en_raw"] or "")),
            }
        )
        if limit > 0 and len(results) >= limit:
            break
    return results


def build_html(
    rows: list[dict],
    glossary: list[dict],
    title: str,
    active_voices: bool = False,
    wrap_width: int = 52,
    portrait_wrap_width: int = 46,
) -> str:
    payload_rows = []
    for r in rows:
        jp_c = r["jp_clean"]
        matched = [g for g in glossary if g["jp"] in jp_c]
        missed = [g for g in matched if r["ours"] and g["en"].lower() not in r["ours"].lower()]
        payload_rows.append(
            {
                "id": r["id"],
                "chapter": r["chapter"],
                "scene": r["fn_name"],
                "file": r["file_name"],
                "speaker": r["speaker"],
                "voiced": r["voiced"],
                "portrait": r["portrait"],
                "exp_tags": r["exp_tags"],
                "jp": r["jp_raw"],
                "jp_clean": jp_c,
                "romaji": to_romaji(r["jp_raw"]),
                "nisa": r["nisa"],
                "ours": r["ours"],
                "status": r["status"],
                "qa": r["qa_notes"],
                "gloss": matched[:12],
                "missed": [f"{g['jp']}→{g['en']}" for g in missed],
            }
        )

    data_json = json.dumps(payload_rows, ensure_ascii=False)
    seen_scenes: list[str] = []
    seen_set: set[str] = set()
    speakers_set: set[str] = set()
    for r in payload_rows:
        if r["scene"] not in seen_set:
            seen_set.add(r["scene"])
            seen_scenes.append(r["scene"])
        speakers_set.add(r["speaker"])
    scenes_json = json.dumps(seen_scenes, ensure_ascii=False)
    speakers_json = json.dumps(sorted(speakers_set), ensure_ascii=False)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", title).strip("_").lower() or "slice"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)} — Kuro TL Reviewer</title>
<style>
  :root {{
    --bg: #0f1117; --surface: #171a23; --surface2: #1f2430; --border: #2b3142;
    --text: #e6e9f0; --muted: #8b93a7; --accent: #6ea8fe; --ok: #4ade80;
    --warn: #fbbf24; --bad: #f87171; --gloss: #38bdf8; --mark: #f59e0b;
    --purple: #c084fc;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 14px 16px; background: var(--bg); color: var(--text);
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 13.5px; line-height: 1.5;
  }}
  .header {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px; }}
  h1 {{ margin: 0; font-size: 19px; }}
  .sub {{ color: var(--muted); font-size: 12px; }}
  .progress-wrap {{ display: flex; align-items: center; gap: 10px; min-width: 260px; }}
  .progress-bar {{ flex: 1; height: 8px; background: var(--surface2); border: 1px solid var(--border); border-radius: 99px; overflow: hidden; }}
  .progress-fill {{ height: 100%; background: linear-gradient(90deg, #22c55e, #4ade80); width: 0%; transition: width .2s; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
    position: sticky; top: 0; z-index: 20; background: var(--surface);
    border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; margin-bottom: 8px;
  }}
  .tag-bar {{
    display: flex; flex-wrap: wrap; gap: 5px; align-items: center;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 10px; margin-bottom: 10px;
  }}
  button, select, input {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 5px 8px; font-size: 12px;
  }}
  button {{ cursor: pointer; }}
  button:hover {{ border-color: #4b556b; }}
  button.active {{ background: var(--accent); color: #081020; border-color: var(--accent); font-weight: 600; }}
  button.export-ov {{ background: var(--ok); color: #052e16; border-color: var(--ok); font-weight: 600; }}
  button.export-mk {{ background: var(--mark); color: #1c1002; border-color: var(--mark); font-weight: 600; }}
  button.reviewed {{ background: #143522; color: var(--ok); border-color: #166534; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border: 1px solid var(--border); padding: 7px 9px; vertical-align: top; text-align: left; }}
  th {{ background: var(--surface2); font-size: 11px; color: var(--muted); text-transform: uppercase; position: sticky; top: 54px; z-index: 10; }}
  tr.focused {{ outline: 2px solid var(--accent); outline-offset: -2px; background: rgba(110, 168, 254, 0.06); }}
  tr.marked {{ background: rgba(245, 158, 11, 0.08); }}
  tr.verified {{ background: rgba(74, 222, 128, 0.06); }}
  .jp {{ font-family: "Noto Sans JP", sans-serif; color: #dbe4ff; white-space: pre-wrap; }}
  .rom {{ color: #a5b4fc; font-size: 12.5px; white-space: pre-wrap; }}
  .en {{ white-space: pre-wrap; }}
  .edit-box {{
    width: 100%; min-height: 54px; background: #12151e; color: var(--text);
    border: 1px solid #2e364a; border-radius: 5px; padding: 6px; font-family: inherit;
    font-size: 13px; resize: vertical;
  }}
  .edit-box.dirty {{ border-color: var(--ok); background: #102018; }}
  .action-bar, .review-bar {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 5px; align-items: center; }}
  .mini-btn {{ font-size: 10.5px; padding: 2px 6px; }}
  .verify-btn {{ font-size: 11px; padding: 3px 7px; font-weight: 600; }}
  .verify-btn.on {{ background: #143522; color: var(--ok); border-color: #22c55e; }}
  .mark-btn {{ font-size: 11px; padding: 3px 7px; font-weight: 600; }}
  .mark-btn.on {{ background: var(--mark); color: #1c1002; border-color: var(--mark); }}
  .chip {{
    font-size: 10.5px; padding: 2px 6px; border-radius: 4px;
    background: var(--surface2); color: var(--muted); border: 1px solid var(--border);
  }}
  .chip.on {{ background: var(--mark); color: #1c1002; border-color: var(--mark); font-weight: 600; }}
  .chip.custom.on {{ background: var(--purple); color: #1e0b36; border-color: var(--purple); }}
  .tag-filter-chip {{ font-size: 11px; padding: 2px 7px; border-radius: 99px; }}
  .tag-filter-chip.active {{ background: var(--purple); color: #1e0b36; border-color: var(--purple); font-weight: 600; }}
  .note-in {{
    width: 100%; margin-top: 5px; font-size: 12px; padding: 4px 7px;
    background: #12151e; border: 1px solid #3a2d14; color: #fde68a;
  }}
  .tag-in {{
    width: 110px; font-size: 11px; padding: 2px 6px;
    background: #12151e; border: 1px dashed var(--border); color: var(--purple);
  }}
  mark.g {{ background: rgba(56, 189, 248, 0.2); color: #bae6fd; padding: 0 2px; border-radius: 3px; cursor: help; }}
  .meta {{ font-size: 11px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .badge {{ padding: 1px 5px; border-radius: 4px; font-size: 10.5px; font-weight: 600; background: var(--surface2); border: 1px solid var(--border); }}
  .badge.voiced {{ color: var(--accent); border-color: #3b5998; }}
  .badge.flag {{ color: var(--bad); border-color: #7f1d1d; background: #2a1215; }}
  .badge.miss {{ color: var(--warn); border-color: #78350f; background: #291d0e; }}
  .badge.ov {{ color: var(--ok); border-color: #166534; background: #0f2618; }}
  .badge.mk {{ color: var(--mark); border-color: #92400e; background: #2b1d07; }}
  .badge.ver {{ color: var(--ok); border-color: #15803d; background: #0b2615; }}
  .badge.w-ok {{ color: var(--muted); }}
  .badge.w-warn {{ color: var(--warn); border-color: #78350f; background: #291d0e; }}
  .badge.w-bad {{ color: var(--bad); border-color: #7f1d1d; background: #2a1215; }}
  .pager {{ display: flex; gap: 8px; align-items: center; justify-content: center; margin: 14px 0; }}
  .kbd {{ font-family: monospace; font-size: 11px; padding: 1px 4px; border: 1px solid var(--border); border-radius: 3px; background: var(--surface2); }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>{html.escape(title)}</h1>
      <div class="sub">
        {len(payload_rows):,} lines · Keys: <span class="kbd">j</span>/<span class="kbd">k</span> move ·
        <span class="kbd">v</span> verify · <span class="kbd">m</span> mark · <span class="kbd">n</span> note ·
        <span class="kbd">[</span>/<span class="kbd">]</span> scene · <span class="kbd">r</span> scene reviewed
      </div>
    </div>
    <div class="progress-wrap">
      <div class="progress-bar"><div class="progress-fill" id="ver-fill"></div></div>
      <span class="sub" id="ver-pct">0 / {len(payload_rows):,} verified (0%)</span>
    </div>
  </div>

  <div class="toolbar">
    <button id="f-all" class="active" onclick="setFilter('all')">All</button>
    <button id="f-unverified" onclick="setFilter('unverified')">Unverified</button>
    <button id="f-verified" onclick="setFilter('verified')">Verified (<span id="ver-tab">0</span>)</button>
    <button id="f-voiced" onclick="setFilter('voiced')">Voiced</button>
    <button id="f-flag" onclick="setFilter('flag')">QA/Overflow</button>
    <button id="f-marked" onclick="setFilter('marked')">Marked (<span id="mk-tab">0</span>)</button>
    <button id="f-edited" onclick="setFilter('edited')">Edited (<span id="ed-tab">0</span>)</button>

    <button onclick="stepScene(-1)" title="Previous scene ([)">◀</button>
    <select id="scene-sel" onchange="page=0;render()"></select>
    <button onclick="stepScene(1)" title="Next scene (])">▶</button>
    <select id="speaker-sel" onchange="page=0;render()"></select>
    <button id="rev-btn" onclick="toggleSceneReviewed()" title="Toggle scene reviewed (r)">✓ Scene</button>
    <input id="q" placeholder="Search text, #id, or tag:foo..." oninput="page=0;render()" style="width:200px" />
    <span style="flex:1"></span>
    <span id="cnt" class="sub"></span>
    <button onclick="document.getElementById('import-file').click()" title="Import session, marks, or overrides JSON">Import</button>
    <input id="import-file" type="file" accept=".json" style="display:none" onchange="importSession(event)" />
    <button onclick="exportSession()" title="Save full verification & tag state">Save Session</button>
    <button class="export-mk" onclick="exportMarks()">Review JSON (<span id="mk-cnt">0</span>)</button>
    <button class="export-ov" onclick="exportOverrides()">Overrides (<span id="ov-cnt">0</span>)</button>
  </div>

  <div class="tag-bar" id="tag-bar"></div>

  <table>
    <thead>
      <tr>
        <th style="width:145px">Line</th>
        <th style="width:21%">Japanese</th>
        <th style="width:17%">Offline Romaji</th>
        <th style="width:19%">NISA EN</th>
        <th style="width:30%">Our Translation &amp; Human QA</th>
      </tr>
    </thead>
    <tbody id="tbody"></tbody>
  </table>

  <div class="pager" id="pager"></div>

<script>
const ROWS = {data_json};
const SCENES = {scenes_json};
const SPEAKERS = {speakers_json};
const SLUG = {json.dumps(slug)};
const ACTIVE_VOICES = {json.dumps(active_voices)};
const WRAP_W = {wrap_width};
const PORTRAIT_W = {portrait_wrap_width};
const PRESET_TAGS = ['Mistranslation', 'Name/Term', 'Honorific', 'Tone/Voice', 'Tag/Format', 'Overflow', 'Context'];
const PAGE_SIZE = 200;
const AUDIT_TAG_RE = /<(?:KR|KL|K|k|S\\d+|s\\d+|C\\d+|\\/C|B|\\/B|W\\d+|w\\d+|E\\d+|I\\d+|#[^>]+)>|\\{{item:\\d+\\}}/g;

const ROW_BY_ID = new Map(ROWS.map((r, idx) => [r.id, {{ r, idx }}]));

let filter = 'all';
let activeTagFilter = null;
let page = 0;
let focusIdx = 0;
let visibleList = [];

let overrides = JSON.parse(localStorage.getItem('kuro_tl_overrides') || '{{}}');
let marks = JSON.parse(localStorage.getItem('kuro_tl_marks') || '{{}}');
let verified = JSON.parse(localStorage.getItem('kuro_tl_verified') || '{{}}');
let reviewed = JSON.parse(localStorage.getItem('kuro_tl_reviewed') || '{{}}');

function saveState() {{
  localStorage.setItem('kuro_tl_overrides', JSON.stringify(overrides));
  localStorage.setItem('kuro_tl_marks', JSON.stringify(marks));
  localStorage.setItem('kuro_tl_verified', JSON.stringify(verified));
  localStorage.setItem('kuro_tl_reviewed', JSON.stringify(reviewed));
  updateCounts();
  rebuildTagBar();
}}

function visibleLen(s) {{
  return (s || '').replace(/<[^>]+>/g, '').length;
}}

function getLineMetrics(r, text) {{
  const limit = r.portrait ? PORTRAIT_W : WRAP_W;
  const pages = (text || '').split('\\n\\n');
  let maxW = 0;
  let maxLines = 0;
  for (const p of pages) {{
    const lns = p.split('\\n');
    if (lns.length > maxLines) maxLines = lns.length;
    for (const ln of lns) {{
      const w = visibleLen(ln);
      if (w > maxW) maxW = w;
    }}
  }}
  const gotTags = ((text || '').match(AUDIT_TAG_RE) || []).slice().sort();
  const tagMismatch = JSON.stringify(r.exp_tags || []) !== JSON.stringify(gotTags);
  const overflow = maxW > limit || maxLines > 3;
  return {{ maxW, limit, maxLines, overflow, tagMismatch }};
}}

function softWrapText(text, maxW) {{
  return (text || '').split('\\n\\n').map(page =>
    page.split('\\n').map(raw => {{
      if (visibleLen(raw) <= maxW) return raw;
      const words = raw.split(' ');
      const out = [];
      let cur = '';
      for (const w of words) {{
        if (!cur) cur = w;
        else if (visibleLen(cur) + 1 + visibleLen(w) <= maxW) cur += ' ' + w;
        else {{ out.push(cur); cur = w; }}
      }}
      if (cur) out.push(cur);
      return out.join('\\n');
    }}).join('\\n')
  ).join('\\n\\n');
}}

function updateCounts() {{
  const mkN = Object.keys(marks).length;
  const ovN = Object.keys(overrides).length;
  const verN = ROWS.filter(r => verified[r.id]).length;
  const pct = ROWS.length ? Math.round((100 * verN) / ROWS.length) : 0;
  document.getElementById('mk-cnt').textContent = mkN;
  document.getElementById('mk-tab').textContent = mkN;
  document.getElementById('ov-cnt').textContent = ovN;
  document.getElementById('ed-tab').textContent = ovN;
  document.getElementById('ver-tab').textContent = verN;
  document.getElementById('ver-fill').style.width = pct + '%';
  document.getElementById('ver-pct').textContent = `${{verN.toLocaleString()}} / ${{ROWS.length.toLocaleString()}} verified (${{pct}}%)`;
}}

function allUsedTags() {{
  const counts = {{}};
  for (const t of PRESET_TAGS) counts[t] = 0;
  for (const id of Object.keys(marks)) {{
    for (const t of (marks[id].reasons || [])) {{
      counts[t] = (counts[t] || 0) + 1;
    }}
  }}
  return counts;
}}

function rebuildTagBar() {{
  const counts = allUsedTags();
  const bar = document.getElementById('tag-bar');
  const tags = Object.keys(counts);
  bar.innerHTML = `<span class="sub" style="margin-right:4px">Tag filter:</span>` +
    `<button class="tag-filter-chip ${{activeTagFilter === null ? 'active' : ''}}" onclick="setTagFilter(null)">Any</button>` +
    tags.map(t => `<button class="tag-filter-chip ${{activeTagFilter === t ? 'active' : ''}}" onclick="setTagFilter(${{JSON.stringify(t)}})">${{esc(t)}} (${{counts[t]}})</button>`).join('');
}}

function setTagFilter(tag) {{
  activeTagFilter = (activeTagFilter === tag) ? null : tag;
  page = 0;
  focusIdx = 0;
  rebuildTagBar();
  render();
}}

const sel = document.getElementById('scene-sel');
function rebuildSceneSelect() {{
  const prev = sel.value || 'ALL';
  const revCount = SCENES.filter(s => reviewed[s]).length;
  sel.innerHTML = `<option value="ALL">All Scenes (${{SCENES.length}} · ${{revCount}} done)</option>` +
    SCENES.map(s => `<option value="${{esc(s)}}">${{reviewed[s] ? '✓ ' : ''}}${{esc(s)}}</option>`).join('');
  sel.value = prev;
  document.getElementById('rev-btn').classList.toggle('reviewed', prev !== 'ALL' && !!reviewed[prev]);
}}
rebuildSceneSelect();

const spSel = document.getElementById('speaker-sel');
spSel.innerHTML = `<option value="ALL">All Speakers (${{SPEAKERS.length}})</option>` +
  SPEAKERS.map(s => `<option value="${{esc(s)}}">${{esc(s)}}</option>`).join('');

function stepScene(delta) {{
  const cur = sel.value;
  if (cur === 'ALL') {{
    sel.value = delta > 0 ? SCENES[0] : SCENES[SCENES.length - 1];
  }} else {{
    const i = SCENES.indexOf(cur);
    const next = i + delta;
    if (next < 0) sel.value = 'ALL';
    else if (next >= SCENES.length) sel.value = SCENES[SCENES.length - 1];
    else sel.value = SCENES[next];
  }}
  page = 0;
  focusIdx = 0;
  rebuildSceneSelect();
  render();
  window.scrollTo({{ top: 0 }});
}}

function toggleSceneReviewed() {{
  const sc = sel.value;
  if (sc === 'ALL') return;
  if (reviewed[sc]) delete reviewed[sc];
  else reviewed[sc] = true;
  saveState();
  rebuildSceneSelect();
}}

function esc(s) {{
  return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}}

function highlightGloss(text, gloss, isJp) {{
  let out = esc(text);
  for (const g of gloss) {{
    const needle = esc(isJp ? g.jp : g.en);
    if (!needle) continue;
    const tip = esc(g.jp + ' → ' + g.en + (g.cat ? ' [' + g.cat + ']' : ''));
    const re = new RegExp(needle.replace(/[.*+?^${{}}()|[\\]\\\\]/g, '\\\\$&'), isJp ? 'g' : 'gi');
    out = out.replace(re, m => `<mark class="g" title="${{tip}}">${{m}}</mark>`);
  }}
  return out;
}}

function setFilter(f) {{
  filter = f;
  page = 0;
  focusIdx = 0;
  ['all','unverified','verified','voiced','flag','marked','edited'].forEach(k =>
    document.getElementById('f-' + k).classList.toggle('active', k === f)
  );
  render();
}}

function updateRowMetricsUI(id, val) {{
  const entry = ROW_BY_ID.get(id);
  if (!entry) return;
  const m = getLineMetrics(entry.r, val);
  const badge = document.getElementById('wm-' + id);
  if (badge) {{
    const cls = m.overflow ? 'w-bad' : (m.maxW >= m.limit - 2 ? 'w-warn' : 'w-ok');
    badge.className = 'badge ' + cls;
    badge.textContent = `${{m.maxW}}/${{m.limit}}${{entry.r.portrait ? ' [portrait]' : ''}} · ${{m.maxLines}}L`;
  }}
  const tb = document.getElementById('tm-' + id);
  if (tb) tb.style.display = m.tagMismatch ? 'inline-block' : 'none';
}}

function onEdit(id, val) {{
  const orig = ROW_BY_ID.get(id).r.ours;
  if (val.trim() === orig.trim()) delete overrides[id];
  else overrides[id] = val;
  saveState();
  const el = document.getElementById('ed-' + id);
  if (el) el.classList.toggle('dirty', id in overrides);
  updateRowMetricsUI(id, val);
}}

function copyNisa(id) {{
  const r = ROW_BY_ID.get(id).r;
  const el = document.getElementById('ed-' + id);
  if (!el) return;
  el.value = r.nisa;
  onEdit(id, r.nisa);
}}

function resetEdit(id) {{
  const r = ROW_BY_ID.get(id).r;
  delete overrides[id];
  saveState();
  const el = document.getElementById('ed-' + id);
  if (el) {{
    el.value = r.ours;
    el.classList.remove('dirty');
    updateRowMetricsUI(id, r.ours);
  }}
}}

function wrapEdit(id) {{
  const r = ROW_BY_ID.get(id).r;
  const el = document.getElementById('ed-' + id);
  if (!el) return;
  const limit = r.portrait ? PORTRAIT_W : WRAP_W;
  const wrapped = softWrapText(el.value, limit);
  el.value = wrapped;
  onEdit(id, wrapped);
}}

function toggleVerify(id) {{
  if (verified[id]) delete verified[id];
  else verified[id] = true;
  saveState();
  render();
}}

function toggleMark(id) {{
  if (marks[id]) delete marks[id];
  else marks[id] = {{ reasons: [], note: '' }};
  saveState();
  render();
}}

function toggleReason(id, reason) {{
  if (!marks[id]) marks[id] = {{ reasons: [], note: '' }};
  const arr = marks[id].reasons || [];
  const i = arr.indexOf(reason);
  if (i >= 0) arr.splice(i, 1);
  else arr.push(reason);
  marks[id].reasons = arr;
  saveState();
  render();
}}

function addCustomTag(id, inputEl) {{
  const val = (inputEl.value || '').trim().replace(/^#/, '');
  if (!val) return;
  if (!marks[id]) marks[id] = {{ reasons: [], note: '' }};
  const arr = marks[id].reasons || [];
  if (!arr.includes(val)) arr.push(val);
  marks[id].reasons = arr;
  inputEl.value = '';
  saveState();
  render();
}}

function setNote(id, val) {{
  if (!marks[id]) marks[id] = {{ reasons: [], note: '' }};
  marks[id].note = val;
  saveState();
}}

function getSceneContext(id) {{
  const entry = ROW_BY_ID.get(id);
  if (!entry) return {{ ctx_before: [], ctx_after: [] }};
  const {{ r, idx }} = entry;
  const ctx_before = [];
  for (let j = Math.max(0, idx - 2); j < idx; j++) {{
    if (ROWS[j].scene === r.scene) {{
      ctx_before.push({{ id: ROWS[j].id, sp: ROWS[j].speaker, jp: ROWS[j].jp_clean, en: overrides[ROWS[j].id] || ROWS[j].ours }});
    }}
  }}
  const ctx_after = [];
  for (let j = idx + 1; j <= Math.min(ROWS.length - 1, idx + 2); j++) {{
    if (ROWS[j].scene === r.scene) {{
      ctx_after.push({{ id: ROWS[j].id, sp: ROWS[j].speaker, jp: ROWS[j].jp_clean, en: overrides[ROWS[j].id] || ROWS[j].ours }});
    }}
  }}
  return {{ ctx_before, ctx_after }};
}}

function downloadJson(obj, filename) {{
  const blob = new Blob([JSON.stringify(obj, null, 2) + '\\n'], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
}}

function exportMarks() {{
  const items = Object.keys(marks).sort().map(id => {{
    const entry = ROW_BY_ID.get(id);
    if (!entry) return null;
    const r = entry.r;
    const mk = marks[id];
    const {{ ctx_before, ctx_after }} = getSceneContext(id);
    return {{
      id: r.id,
      chapter: r.chapter,
      file_name: r.file,
      fn_name: r.scene,
      speaker: r.speaker,
      tags: mk.reasons && mk.reasons.length ? mk.reasons : ['ManualReview'],
      note: mk.note || '',
      jp_raw: r.jp,
      jp_clean: r.jp_clean,
      ref_en: r.nisa,
      cur_en: r.ours,
      suggested_en: (id in overrides) ? overrides[id] : null,
      ctx_before,
      ctx_after,
    }};
  }}).filter(Boolean);
  downloadJson({{ source: {json.dumps(title)}, marked_count: items.length, items }}, `review_marks_${{SLUG}}.json`);
}}

function exportOverrides() {{
  const payload = {{
    source: {json.dumps(title)},
    override_count: Object.keys(overrides).length,
    overrides,
  }};
  if (ACTIVE_VOICES) payload.table = 'active_voice_translations';
  downloadJson(payload, `overrides_${{SLUG}}.json`);
}}

function exportSession() {{
  downloadJson({{
    type: 'kuro_tl_session',
    source: {json.dumps(title)},
    overrides,
    marks,
    verified,
    reviewed,
  }}, `session_${{SLUG}}.json`);
}}

function importSession(ev) {{
  const file = ev.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {{
    try {{
      const data = JSON.parse(reader.result);
      if (data.type === 'kuro_tl_session') {{
        Object.assign(overrides, data.overrides || {{}});
        Object.assign(marks, data.marks || {{}});
        Object.assign(verified, data.verified || {{}});
        Object.assign(reviewed, data.reviewed || {{}});
      }} else if (data.overrides && typeof data.overrides === 'object') {{
        Object.assign(overrides, data.overrides);
      }} else if (Array.isArray(data.items)) {{
        for (const it of data.items) {{
          const id = String(it.id);
          marks[id] = {{ reasons: it.tags || it.reasons || ['Imported'], note: it.note || '' }};
          if (it.suggested_en) overrides[id] = it.suggested_en;
        }}
      }}
      saveState();
      rebuildSceneSelect();
      render();
      alert('Imported successfully.');
    }} catch (e) {{
      alert('Failed to import JSON: ' + e.message);
    }}
  }};
  reader.readAsText(file);
  ev.target.value = '';
}}

function render() {{
  const sc = sel.value;
  const sp = spSel.value;
  document.getElementById('rev-btn').classList.toggle('reviewed', sc !== 'ALL' && !!reviewed[sc]);
  const q = document.getElementById('q').value.trim().toLowerCase();
  const tagQuery = q.startsWith('tag:') ? q.slice(4).trim() : null;

  visibleList = ROWS.filter(r => {{
    if (sc !== 'ALL' && r.scene !== sc) return false;
    if (sp !== 'ALL' && r.speaker !== sp) return false;
    const curVal = (r.id in overrides) ? overrides[r.id] : r.ours;
    const m = getLineMetrics(r, curVal);
    if (filter === 'unverified' && verified[r.id]) return false;
    if (filter === 'verified' && !verified[r.id]) return false;
    if (filter === 'voiced' && !r.voiced) return false;
    if (filter === 'flag' && r.status !== 'flagged' && r.missed.length === 0 && !m.overflow && !m.tagMismatch) return false;
    if (filter === 'marked' && !(r.id in marks)) return false;
    if (filter === 'edited' && !(r.id in overrides) && r.status !== 'override') return false;
    if (activeTagFilter) {{
      const rs = (marks[r.id] && marks[r.id].reasons) || [];
      if (!rs.includes(activeTagFilter)) return false;
    }}
    if (tagQuery) {{
      const rs = ((marks[r.id] && marks[r.id].reasons) || []).map(x => x.toLowerCase());
      if (!rs.some(x => x.includes(tagQuery))) return false;
    }} else if (q) {{
      const hay = ('#' + r.id + ' ' + r.speaker + ' ' + r.jp + ' ' + r.romaji + ' ' + r.nisa + ' ' + curVal + ' ' + ((marks[r.id] && marks[r.id].note) || '')).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  const totalPages = Math.max(1, Math.ceil(visibleList.length / PAGE_SIZE));
  if (page >= totalPages) page = totalPages - 1;
  const start = page * PAGE_SIZE;
  const slice = visibleList.slice(start, start + PAGE_SIZE);
  if (focusIdx >= slice.length) focusIdx = Math.max(0, slice.length - 1);

  document.getElementById('cnt').textContent =
    `Showing ${{visibleList.length ? start + 1 : 0}}–${{start + slice.length}} of ${{visibleList.length}}`;
  updateCounts();

  document.getElementById('tbody').innerHTML = slice.map((r, i) => {{
    const curVal = (r.id in overrides) ? overrides[r.id] : r.ours;
    const isDirty = (r.id in overrides) || r.status === 'override';
    const mk = marks[r.id];
    const isMarked = !!mk;
    const isVer = !!verified[r.id];
    const m = getLineMetrics(r, curVal);
    const wCls = m.overflow ? 'w-bad' : (m.maxW >= m.limit - 2 ? 'w-warn' : 'w-ok');
    const idJs = JSON.stringify(r.id);

    const badges = [
      r.voiced ? '<span class="badge voiced">VOICED</span>' : '',
      isVer ? '<span class="badge ver">VERIFIED</span>' : '',
      r.status === 'flagged' ? `<span class="badge flag">FLAG: ${{esc(r.qa)}}</span>` : '',
      r.missed.length ? `<span class="badge miss">MISS: ${{esc(r.missed.join(', '))}}</span>` : '',
      isMarked ? '<span class="badge mk">MARKED</span>' : '',
      isDirty ? '<span class="badge ov">EDITED</span>' : '',
      `<span id="wm-${{esc(r.id)}}" class="badge ${{wCls}}">${{m.maxW}}/${{m.limit}}${{r.portrait ? ' [portrait]' : ''}} · ${{m.maxLines}}L</span>`,
      `<span id="tm-${{esc(r.id)}}" class="badge flag" style="display:${{m.tagMismatch ? 'inline-block' : 'none'}}">TAG MISMATCH</span>`,
    ].join('');

    const gList = r.gloss.length
      ? `<div class="meta">Glossary: ${{r.gloss.map(g => esc(g.jp + '=' + g.en)).join(' · ')}}</div>` : '';

    const customTags = isMarked ? (mk.reasons || []).filter(t => !PRESET_TAGS.includes(t)) : [];
    const chips = PRESET_TAGS.map(rs => {{
      const on = isMarked && (mk.reasons || []).includes(rs);
      return `<button class="chip ${{on ? 'on' : ''}}" onclick="toggleReason(${{idJs}}, ${{JSON.stringify(rs)}})">${{esc(rs)}}</button>`;
    }}).join('') + customTags.map(ct =>
      `<button class="chip custom on" onclick="toggleReason(${{idJs}}, ${{JSON.stringify(ct)}})">#${{esc(ct)}} ×</button>`
    ).join('');

    const noteBox = isMarked
      ? `<input id="note-${{esc(r.id)}}" class="note-in" placeholder="Reviewer note (optional)..." value="${{esc(mk.note || '')}}" oninput="setNote(${{idJs}}, this.value)" />`
      : '';

    return `<tr id="row-${{i}}" class="${{i === focusIdx ? 'focused' : ''}} ${{isMarked ? 'marked' : (isVer ? 'verified' : '')}}" onclick="focusIdx=${{i}};updateFocus()">
      <td>
        <div><strong>${{esc(r.speaker)}}</strong></div>
        <div class="meta"><span>#${{esc(r.id)}}</span><span>${{esc(r.scene)}}</span></div>
        <div class="meta">${{badges}}</div>
      </td>
      <td><div class="jp">${{highlightGloss(r.jp, r.gloss, true)}}</div>${{gList}}</td>
      <td><div class="rom">${{esc(r.romaji)}}</div></td>
      <td><div class="en">${{highlightGloss(r.nisa, r.gloss, false)}}</div></td>
      <td>
        <textarea id="ed-${{esc(r.id)}}" class="edit-box ${{isDirty ? 'dirty' : ''}}"
          oninput="onEdit(${{idJs}}, this.value)">${{esc(curVal)}}</textarea>
        <div class="action-bar">
          <button class="verify-btn ${{isVer ? 'on' : ''}}" onclick="toggleVerify(${{idJs}})">${{isVer ? '✓ Verified' : '○ Verify'}}</button>
          <button class="mark-btn ${{isMarked ? 'on' : ''}}" onclick="toggleMark(${{idJs}})">${{isMarked ? '★ Marked' : '☆ Mark'}}</button>
          <button class="mini-btn" onclick="wrapEdit(${{idJs}})" title="Soft-wrap to box width">Wrap</button>
          <button class="mini-btn" onclick="copyNisa(${{idJs}})" title="Copy NISA line">Copy NISA</button>
          <button class="mini-btn" onclick="resetEdit(${{idJs}})" title="Revert edit">Reset</button>
          <input class="tag-in" placeholder="+ custom tag" onkeydown="if(event.key==='Enter'){{addCustomTag(${{idJs}}, this);event.preventDefault();}}" />
        </div>
        <div class="review-bar">${{chips}}</div>
        ${{noteBox}}
      </td>
    </tr>`;
  }}).join('');

  const pager = document.getElementById('pager');
  if (totalPages > 1) {{
    pager.innerHTML = `
      <button onclick="page=Math.max(0,page-1);focusIdx=0;render();window.scrollTo(0,0)" ${{page===0?'disabled':''}}>◀ Prev</button>
      <span class="sub">Page ${{page+1}} / ${{totalPages}}</span>
      <button onclick="page=Math.min(${{totalPages-1}},page+1);focusIdx=0;render();window.scrollTo(0,0)" ${{page===totalPages-1?'disabled':''}}>Next ▶</button>
    `;
  }} else {{
    pager.innerHTML = '';
  }}
}}

function updateFocus() {{
  document.querySelectorAll('#tbody tr.focused').forEach(el => el.classList.remove('focused'));
  const el = document.getElementById('row-' + focusIdx);
  if (el) {{
    el.classList.add('focused');
    el.scrollIntoView({{ block: 'nearest' }});
  }}
}}

document.addEventListener('keydown', e => {{
  const tag = (e.target && e.target.tagName) || '';
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  const sliceLen = Math.min(PAGE_SIZE, visibleList.length - page * PAGE_SIZE);
  if (e.key === 'j') {{ focusIdx = Math.min(sliceLen - 1, focusIdx + 1); updateFocus(); }}
  else if (e.key === 'k') {{ focusIdx = Math.max(0, focusIdx - 1); updateFocus(); }}
  else if (e.key === 'v') {{
    const r = visibleList[page * PAGE_SIZE + focusIdx];
    if (r) toggleVerify(r.id);
  }}
  else if (e.key === 'm') {{
    const r = visibleList[page * PAGE_SIZE + focusIdx];
    if (r) toggleMark(r.id);
  }}
  else if (e.key === 'n') {{
    const r = visibleList[page * PAGE_SIZE + focusIdx];
    if (r) {{
      if (!marks[r.id]) toggleMark(r.id);
      setTimeout(() => {{
        const ni = document.getElementById('note-' + r.id);
        if (ni) ni.focus();
      }}, 0);
      e.preventDefault();
    }}
  }}
  else if (e.key === '[') stepScene(-1);
  else if (e.key === ']') stepScene(1);
  else if (e.key === 'r') toggleSceneReviewed();
}});

rebuildTagBar();
render();
</script>
</body>
</html>"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate an interactive 4-column HTML translation reviewer & human QA workbench."
    )
    parser.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    parser.add_argument("--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db")
    parser.add_argument(
        "--glossary",
        default=Path("glossary/base_glossary.json"),
        type=Path,
        help="Path to base_glossary.json",
    )
    parser.add_argument(
        "--overrides",
        default=None,
        type=Path,
        help="Optional overrides directory or JSON file to overlay on translations.db",
    )
    parser.add_argument("--chapter", default=None, help="Filter by 2-digit chapter (e.g. 04, 05, 00)")
    parser.add_argument("--scene", default=None, help="Filter by exact fn_name (e.g. EV_04_01_00)")
    parser.add_argument("--file", dest="file_name", default=None, help="Filter by file_name (e.g. c0400.ing)")
    parser.add_argument("--speaker", default=None, help="Filter by speaker name substring (case-insensitive)")
    parser.add_argument(
        "--ids",
        nargs="+",
        default=None,
        help="Filter to specific line IDs (space- or comma-separated, e.g. --ids 5261 60654)",
    )
    parser.add_argument("--voiced", action="store_true", help="Show only voiced lines")
    parser.add_argument("--flagged", action="store_true", help="Show only QA-flagged lines")
    parser.add_argument("--untranslated", action="store_true", help="Show only untranslated lines")
    parser.add_argument(
        "--active-voices",
        action="store_true",
        help="Inspect active_voices + active_voice_translations instead of script dialogues",
    )
    parser.add_argument(
        "--min-width",
        type=int,
        default=0,
        help="Only include lines with max visible line length >= N chars (e.g. 48 to hunt overflow)",
    )
    parser.add_argument("--search", default=None, help="Substring search across JP/EN/speaker/scene/ID")
    parser.add_argument("--all-lines", action="store_true", help="Include untranslated lines too")
    parser.add_argument("--limit", type=int, default=0, help="Max rows to export (0 = unlimited)")
    parser.add_argument(
        "--wrap-width",
        type=int,
        default=52,
        help="Standard box width indicator/wrap target (default: 52)",
    )
    parser.add_argument(
        "--portrait-wrap-width",
        type=int,
        default=46,
        help="Side-portrait (<KL>/<KR>/<K>/<k>) box width indicator/wrap target (default: 46)",
    )
    parser.add_argument(
        "--out",
        default=Path("build/inspect.html"),
        type=Path,
        help="Output HTML path (default: build/inspect.html)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open generated HTML in the default web browser",
    )
    args = parser.parse_args()

    if not args.db.exists():
        raise SystemExit(f"Missing corpus DB: {args.db}")

    glossary = load_glossary(args.glossary)
    target_ids = parse_id_list(args.ids)

    if args.active_voices:
        rows = fetch_active_voice_rows(
            corpus_db=args.db,
            tl_db=args.tl,
            overrides_path=args.overrides,
            target_ids=target_ids,
            flagged_only=args.flagged,
            untranslated_only=args.untranslated,
            min_width=args.min_width,
            search=args.search,
            only_translated=not args.all_lines,
            limit=args.limit,
        )
        label = "Active Voices"
    else:
        rows = fetch_dialogue_rows(
            corpus_db=args.db,
            tl_db=args.tl,
            overrides_path=args.overrides,
            chapter=args.chapter,
            scene=args.scene,
            file_name=args.file_name,
            speaker=args.speaker,
            target_ids=target_ids,
            voiced_only=args.voiced,
            flagged_only=args.flagged,
            untranslated_only=args.untranslated,
            min_width=args.min_width,
            search=args.search,
            only_translated=not args.all_lines,
            limit=args.limit,
        )
        label = (
            args.scene
            or (f"Chapter {args.chapter}" if args.chapter else None)
            or args.file_name
            or (f"Speaker: {args.speaker}" if args.speaker else None)
            or ("Selected IDs" if target_ids else "Translated Slice")
        )

    if args.flagged:
        label += " (Flagged)"
    if args.min_width > 0:
        label += f" (Width ≥ {args.min_width})"

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        build_html(
            rows,
            glossary,
            label,
            active_voices=args.active_voices,
            wrap_width=args.wrap_width,
            portrait_wrap_width=args.portrait_wrap_width,
        ),
        encoding="utf-8",
    )
    print(
        f"Wrote {len(rows):,} lines to {args.out} "
        f"(Romaji: {'pykakasi OK' if _KKS else 'pykakasi not installed'})"
    )
    if args.open:
        webbrowser.open(args.out.resolve().as_uri())


if __name__ == "__main__":
    main()