#!/usr/bin/env python3
"""
Local translation inspector, offline Romaji visualizer, interactive line-marking
reviewer, and chapter consistency auditor for Trails through Daybreak.

Reads db/daybreak.db + db/translations.db + glossary/base_glossary.json (+ optional
overrides/ directory or JSON file) and generates a filterable, editable 4-column HTML
viewer:
    Original Japanese -> Offline Romaji -> NISA EN -> Our Gemma 3 EN
with inline glossary highlights, QA flags, interactive mark-for-review workflow
(reason chips, notes, keyboard shortcuts, scene-reviewed tracking), and one-click
export of both:
  - review_marks.json (marked lines + 2 lines of before/after scene context for LLM evaluation)
  - overrides.json    (direct manual edits ready for src/apply_overrides.py)

Install offline Romaji support once:
    uv add pykakasi

Usage (from repo root):
    uv run python src/inspect_tl.py --chapter 04
    uv run python src/inspect_tl.py --scene EV_04_01_00
    uv run python src/inspect_tl.py --flagged
    uv run python src/inspect_tl.py --chapter 04 --audit
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sqlite3
from pathlib import Path

try:
    import pykakasi  # type: ignore

    _KKS = pykakasi.kakasi()
except ImportError:
    _KKS = None

RUBY_RE = re.compile(r"<R>([^<]*)</R([^>]*)>")
TAG_RE = re.compile(r"<[^>]+>")


def to_romaji(jp_raw: str) -> str:
    """Convert JP text to offline Hepburn Romaji, honoring Falcom <R>base</Rreading> furigana."""
    if _KKS is None:
        return "(install pykakasi: uv add pykakasi)"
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


def load_overrides(path: Path | None) -> dict[int, str]:
    """Load overrides from a single JSON file or all *.json files in a directory."""
    if not path or not path.exists():
        return {}
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    overrides: dict[int, str] = {}
    for fp in files:
        try:
            ov = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        raw_ov = ov["overrides"] if isinstance(ov, dict) and "overrides" in ov else ov
        if isinstance(raw_ov, dict):
            for k, v in raw_ov.items():
                if str(k).isdigit() and str(v).strip():
                    overrides[int(k)] = str(v)
    return overrides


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


def fetch_joined_rows(
    corpus_db: Path,
    tl_db: Path,
    overrides_path: Path | None,
    chapter: str | None,
    scene: str | None,
    file_name: str | None,
    flagged_only: bool,
    search: str | None,
    only_translated: bool,
    limit: int,
) -> list[dict]:
    overrides = load_overrides(overrides_path)

    tl_map: dict[int, dict] = {}
    if tl_db.exists():
        tconn = sqlite3.connect(tl_db)
        tconn.row_factory = sqlite3.Row
        try:
            for r in tconn.execute(
                "SELECT id, en_text, status, qa_notes FROM translations"
            ):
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
    for r in rows:
        lid = int(r["id"])
        ch = infer_chapter(r["file_name"], r["fn_name"])
        if chapter and ch != chapter:
            continue
        tl = tl_map.get(lid)
        if only_translated and not tl and lid not in overrides:
            continue
        en_ours = overrides.get(lid, tl["en_text"] if tl else "")
        status = "override" if lid in overrides else (tl["status"] if tl else "untranslated")
        qa_notes = tl["qa_notes"] if tl else ""
        if flagged_only and status != "flagged":
            continue
        if q:
            hay = f"{r['speaker_en']} {r['jp_clean']} {r['en_clean']} {en_ours} {r['fn_name']}".lower()
            if q not in hay:
                continue
        results.append(
            {
                "id": lid,
                "chapter": ch,
                "file_name": r["file_name"],
                "fn_name": r["fn_name"],
                "speaker": r["speaker_en"] or f"ID:{r['speaker_id']}",
                "voiced": bool(r["is_voiced"]),
                "jp_raw": r["jp_raw"] or "",
                "jp_clean": r["jp_clean"] or "",
                "nisa": r["en_clean"] or "",
                "ours": en_ours,
                "status": status,
                "qa_notes": qa_notes,
            }
        )
        if limit > 0 and len(results) >= limit:
            break
    return results



def build_html(rows: list[dict], glossary: list[dict], title: str) -> str:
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
    # Preserve natural scene encounter order instead of purely alphabetical
    seen_scenes: list[str] = []
    seen_set: set[str] = set()
    for r in payload_rows:
        if r["scene"] not in seen_set:
            seen_set.add(r["scene"])
            seen_scenes.append(r["scene"])
    scenes_json = json.dumps(seen_scenes, ensure_ascii=False)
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
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 16px; background: var(--bg); color: var(--text);
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 13.5px; line-height: 1.5;
  }}
  h1 {{ margin: 0 0 4px; font-size: 19px; }}
  .sub {{ color: var(--muted); font-size: 12px; margin-bottom: 10px; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 7px; align-items: center;
    position: sticky; top: 0; z-index: 20; background: var(--surface);
    border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; margin-bottom: 10px;
  }}
  button, select, input {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 5px 9px; font-size: 12.5px;
  }}
  button {{ cursor: pointer; }}
  button.active {{ background: var(--accent); color: #081020; border-color: var(--accent); font-weight: 600; }}
  button.export-ov {{ background: var(--ok); color: #052e16; border-color: var(--ok); font-weight: 600; }}
  button.export-mk {{ background: var(--mark); color: #1c1002; border-color: var(--mark); font-weight: 600; }}
  button.reviewed {{ background: #143522; color: var(--ok); border-color: #166534; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border: 1px solid var(--border); padding: 7px 9px; vertical-align: top; text-align: left; }}
  th {{ background: var(--surface2); font-size: 11px; color: var(--muted); text-transform: uppercase; position: sticky; top: 52px; z-index: 10; }}
  tr.focused {{ outline: 2px solid var(--accent); outline-offset: -2px; background: rgba(110, 168, 254, 0.06); }}
  tr.marked {{ background: rgba(245, 158, 11, 0.08); }}
  .jp {{ font-family: "Noto Sans JP", sans-serif; color: #dbe4ff; white-space: pre-wrap; }}
  .rom {{ color: #a5b4fc; font-size: 12.5px; white-space: pre-wrap; }}
  .en {{ white-space: pre-wrap; }}
  .edit-box {{
    width: 100%; min-height: 52px; background: #12151e; color: var(--text);
    border: 1px solid #2e364a; border-radius: 5px; padding: 6px; font-family: inherit;
    font-size: 13px; resize: vertical;
  }}
  .edit-box.dirty {{ border-color: var(--ok); background: #102018; }}
  .review-bar {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; align-items: center; }}
  .chip {{
    font-size: 10.5px; padding: 2px 6px; border-radius: 4px;
    background: var(--surface2); color: var(--muted); border: 1px solid var(--border);
  }}
  .chip.on {{ background: var(--mark); color: #1c1002; border-color: var(--mark); font-weight: 600; }}
  .mark-btn {{ font-size: 11px; padding: 3px 7px; font-weight: 600; }}
  .mark-btn.on {{ background: var(--mark); color: #1c1002; border-color: var(--mark); }}
  .note-in {{
    width: 100%; margin-top: 5px; font-size: 12px; padding: 4px 7px;
    background: #12151e; border: 1px solid #3a2d14; color: #fde68a;
  }}
  mark.g {{ background: rgba(56, 189, 248, 0.2); color: #bae6fd; padding: 0 2px; border-radius: 3px; cursor: help; }}
  .meta {{ font-size: 11px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .badge {{ padding: 1px 5px; border-radius: 4px; font-size: 10.5px; font-weight: 600; background: var(--surface2); border: 1px solid var(--border); }}
  .badge.voiced {{ color: var(--accent); border-color: #3b5998; }}
  .badge.flag {{ color: var(--bad); border-color: #7f1d1d; background: #2a1215; }}
  .badge.miss {{ color: var(--warn); border-color: #78350f; background: #291d0e; }}
  .badge.ov {{ color: var(--ok); border-color: #166534; background: #0f2618; }}
  .badge.mk {{ color: var(--mark); border-color: #92400e; background: #2b1d07; }}
  .pager {{ display: flex; gap: 8px; align-items: center; justify-content: center; margin: 14px 0; }}
  .kbd {{ font-family: monospace; font-size: 11px; padding: 1px 4px; border: 1px solid var(--border); border-radius: 3px; background: var(--surface2); }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  <div class="sub">
    {len(payload_rows):,} lines · Keys: <span class="kbd">j</span>/<span class="kbd">k</span> move ·
    <span class="kbd">m</span> mark · <span class="kbd">n</span> note ·
    <span class="kbd">[</span>/<span class="kbd">]</span> prev/next scene ·
    <span class="kbd">r</span> toggle scene reviewed
  </div>

  <div class="toolbar">
    <button id="f-all" class="active" onclick="setFilter('all')">All</button>
    <button id="f-voiced" onclick="setFilter('voiced')">Voiced</button>
    <button id="f-flag" onclick="setFilter('flag')">QA Flagged</button>
    <button id="f-marked" onclick="setFilter('marked')">Marked (<span id="mk-tab">0</span>)</button>
    <button id="f-edited" onclick="setFilter('edited')">Edited (<span id="ed-tab">0</span>)</button>
    <button onclick="stepScene(-1)" title="Previous scene ([)">◀</button>
    <select id="scene-sel" onchange="page=0;render()"></select>
    <button onclick="stepScene(1)" title="Next scene (])">▶</button>
    <button id="rev-btn" onclick="toggleSceneReviewed()" title="Toggle scene reviewed (r)">✓ Reviewed</button>
    <input id="q" placeholder="Search JP / Romaji / EN / speaker..." oninput="page=0;render()" style="width:210px" />
    <span style="flex:1"></span>
    <span id="cnt" class="sub" style="margin:0"></span>
    <button class="export-mk" onclick="exportMarks()">Export Review JSON (<span id="mk-cnt">0</span>)</button>
    <button class="export-ov" onclick="exportOverrides()">Export Overrides (<span id="ov-cnt">0</span>)</button>
  </div>

  <table>
    <thead>
      <tr>
        <th style="width:130px">Line</th>
        <th style="width:22%">Japanese</th>
        <th style="width:18%">Offline Romaji</th>
        <th style="width:19%">NISA EN</th>
        <th style="width:28%">Our Translation & Review</th>
      </tr>
    </thead>
    <tbody id="tbody"></tbody>
  </table>

  <div class="pager" id="pager"></div>

<script>
const ROWS = {data_json};
const SCENES = {scenes_json};
const SLUG = {json.dumps(slug)};
const REASONS = ['Mistranslation', 'Name/Term', 'Honorific', 'Tone/Voice', 'Tag/Format', 'Context'];
const PAGE_SIZE = 200;

const ROW_BY_ID = new Map(ROWS.map((r, idx) => [r.id, {{ r, idx }}]));

let filter = 'all';
let page = 0;
let focusIdx = 0;
let visibleList = [];

let overrides = JSON.parse(localStorage.getItem('kuro_tl_overrides') || '{{}}');
let marks = JSON.parse(localStorage.getItem('kuro_tl_marks') || '{{}}');
let reviewed = JSON.parse(localStorage.getItem('kuro_tl_reviewed') || '{{}}');

function saveState() {{
  localStorage.setItem('kuro_tl_overrides', JSON.stringify(overrides));
  localStorage.setItem('kuro_tl_marks', JSON.stringify(marks));
  localStorage.setItem('kuro_tl_reviewed', JSON.stringify(reviewed));
  updateCounts();
}}

function updateCounts() {{
  const mkN = Object.keys(marks).length;
  const ovN = Object.keys(overrides).length;
  document.getElementById('mk-cnt').textContent = mkN;
  document.getElementById('mk-tab').textContent = mkN;
  document.getElementById('ov-cnt').textContent = ovN;
  document.getElementById('ed-tab').textContent = ovN;
}}

const sel = document.getElementById('scene-sel');
function rebuildSceneSelect() {{
  const prev = sel.value || 'ALL';
  const revCount = SCENES.filter(s => reviewed[s]).length;
  sel.innerHTML = `<option value="ALL">All Scenes (${{SCENES.length}} · ${{revCount}} reviewed)</option>` +
    SCENES.map(s => `<option value="${{s}}">${{reviewed[s] ? '✓ ' : ''}}${{s}}</option>`).join('');
  sel.value = prev;
  const revBtn = document.getElementById('rev-btn');
  revBtn.classList.toggle('reviewed', prev !== 'ALL' && !!reviewed[prev]);
}}
rebuildSceneSelect();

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
  return (s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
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
  ['all','voiced','flag','marked','edited'].forEach(k =>
    document.getElementById('f-' + k).classList.toggle('active', k === f)
  );
  render();
}}

function onEdit(id, val) {{
  const orig = ROW_BY_ID.get(id).r.ours;
  if (val.trim() === orig.trim()) delete overrides[id];
  else overrides[id] = val;
  saveState();
  const el = document.getElementById('ed-' + id);
  if (el) el.classList.toggle('dirty', id in overrides);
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

function exportMarks() {{
  const items = Object.keys(marks).map(Number).sort((a, b) => a - b).map(id => {{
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
      reasons: mk.reasons && mk.reasons.length ? mk.reasons : ['ManualReview'],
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

  const payload = {{
    source: {json.dumps(title)},
    marked_count: items.length,
    items,
  }};
  const blob = new Blob([JSON.stringify(payload, null, 2) + '\\n'], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `review_marks_${{SLUG}}.json`;
  a.click();
}}

function exportOverrides() {{
  const payload = {{
    source: {json.dumps(title)},
    override_count: Object.keys(overrides).length,
    overrides,
  }};
  const blob = new Blob([JSON.stringify(payload, null, 2) + '\\n'], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `overrides_${{SLUG}}.json`;
  a.click();
}}

function render() {{
  const sc = sel.value;
  document.getElementById('rev-btn').classList.toggle('reviewed', sc !== 'ALL' && !!reviewed[sc]);
  const q = document.getElementById('q').value.trim().toLowerCase();
  visibleList = ROWS.filter(r => {{
    if (sc !== 'ALL' && r.scene !== sc) return false;
    if (filter === 'voiced' && !r.voiced) return false;
    if (filter === 'flag' && r.status !== 'flagged' && r.missed.length === 0) return false;
    if (filter === 'marked' && !(r.id in marks)) return false;
    if (filter === 'edited' && !(r.id in overrides) && r.status !== 'override') return false;
    if (q) {{
      const hay = (r.speaker + ' ' + r.jp + ' ' + r.romaji + ' ' + r.nisa + ' ' + (overrides[r.id] || r.ours)).toLowerCase();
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
    const badges = [
      r.voiced ? '<span class="badge voiced">VOICED</span>' : '',
      r.status === 'flagged' ? `<span class="badge flag">FLAG: ${{esc(r.qa)}}</span>` : '',
      r.missed.length ? `<span class="badge miss">MISS: ${{esc(r.missed.join(', '))}}</span>` : '',
      isMarked ? '<span class="badge mk">MARKED</span>' : '',
      isDirty ? '<span class="badge ov">EDITED</span>' : ''
    ].join('');
    const gList = r.gloss.length
      ? `<div class="meta">Glossary: ${{r.gloss.map(g => esc(g.jp + '=' + g.en)).join(' · ')}}</div>` : '';
    const chips = REASONS.map(rs => {{
      const on = isMarked && (mk.reasons || []).includes(rs);
      return `<button class="chip ${{on ? 'on' : ''}}" onclick="toggleReason(${{r.id}}, '${{rs}}')">${{rs}}</button>`;
    }}).join('');
    const noteBox = isMarked
      ? `<input id="note-${{r.id}}" class="note-in" placeholder="Note for evaluation (optional)..." value="${{esc(mk.note || '')}}" oninput="setNote(${{r.id}}, this.value)" />`
      : '';
    return `<tr id="row-${{i}}" class="${{i === focusIdx ? 'focused' : ''}} ${{isMarked ? 'marked' : ''}}" onclick="focusIdx=${{i}};updateFocus()">
      <td>
        <div><strong>${{esc(r.speaker)}}</strong></div>
        <div class="meta"><span>#${{r.id}}</span><span>${{esc(r.scene)}}</span></div>
        <div class="meta">${{badges}}</div>
      </td>
      <td><div class="jp">${{highlightGloss(r.jp, r.gloss, true)}}</div>${{gList}}</td>
      <td><div class="rom">${{esc(r.romaji)}}</div></td>
      <td><div class="en">${{highlightGloss(r.nisa, r.gloss, false)}}</div></td>
      <td>
        <textarea id="ed-${{r.id}}" class="edit-box ${{isDirty ? 'dirty' : ''}}"
          oninput="onEdit(${{r.id}}, this.value)">${{esc(curVal)}}</textarea>
        <div class="review-bar">
          <button class="mark-btn ${{isMarked ? 'on' : ''}}" onclick="toggleMark(${{r.id}})">${{isMarked ? '★ Marked' : '☆ Mark'}}</button>
          ${{chips}}
        </div>
        ${{noteBox}}
      </td>
    </tr>`;
  }}).join('');

  const pager = document.getElementById('pager');
  if (totalPages > 1) {{
    pager.innerHTML = `
      <button onclick="page=Math.max(0,page-1);focusIdx=0;render();window.scrollTo(0,0)" ${{page===0?'disabled':''}}>◀ Prev</button>
      <span class="sub" style="margin:0">Page ${{page+1}} / ${{totalPages}}</span>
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

render();
</script>
</body>
</html>"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate an interactive 4-column HTML translation reviewer with offline Romaji and line marking."
    )
    parser.add_argument("--db", default=Path("db/daybreak.db"), type=Path, help="Path to daybreak.db")
    parser.add_argument("--tl", default=Path("db/translations.db"), type=Path, help="Path to translations.db")
    parser.add_argument("--glossary", default=Path("glossary/base_glossary.json"), type=Path, help="Path to base_glossary.json")
    parser.add_argument("--chapter", default=None, help="Filter by 2-digit chapter (e.g. 04, 05, 00)")
    parser.add_argument("--scene", default=None, help="Filter by exact fn_name (e.g. EV_04_01_00)")
    parser.add_argument("--file", dest="file_name", default=None, help="Filter by file_name (e.g. c0400.ing)")
    parser.add_argument("--flagged", action="store_true", help="Show only QA-flagged lines")
    parser.add_argument("--search", default=None, help="Substring search across JP/EN/speaker")
    parser.add_argument("--all-lines", action="store_true", help="Include untranslated lines too")
    parser.add_argument("--out", default=Path("build/inspect.html"), type=Path, help="Output HTML path (default: build/inspect.html)")
    args = parser.parse_args()

    glossary = load_glossary(args.glossary)
    rows = fetch_joined_rows(
        corpus_db=args.db,
        tl_db=args.tl,
        overrides_path=None,
        chapter=args.chapter,
        scene=args.scene,
        file_name=args.file_name,
        flagged_only=args.flagged,
        search=args.search,
        only_translated=not args.all_lines,
        limit=0,
    )


    label = args.scene or (f"Chapter {args.chapter}" if args.chapter else args.file_name or "Translated Slice")
    if args.flagged:
        label += " (Flagged)"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(build_html(rows, glossary, label), encoding="utf-8")
    print(f"Wrote {len(rows):,} lines to {args.out} (Romaji: {'pykakasi OK' if _KKS else 'install pykakasi'})")


if __name__ == "__main__":
    main()