#!/usr/bin/env python3
"""
Local translation inspector, offline Romaji visualizer, and chapter consistency
auditor for Trails through Daybreak.

Reads db/daybreak.db + db/translations.db + glossary/glossary.json (+ optional
db/overrides.json) and generates a filterable, editable 4-column HTML viewer:
    Original Japanese -> Offline Romaji -> NISA EN -> Our Gemma 3 EN
with inline glossary highlights, QA flags, and one-click overrides.json export.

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
from collections import Counter, defaultdict
from pathlib import Path

try:
    import pykakasi  # type: ignore

    _KKS = pykakasi.kakasi()
except ImportError:
    _KKS = None

RUBY_RE = re.compile(r"<R>([^<]*)</R([^>]*)>")
TAG_RE = re.compile(r"<[^>]+>")
JP_HON_RE = re.compile(r"(?:さん|ちゃん|くん|様|先輩|先生|坊)")
EN_HON_RE = re.compile(r"(?:-san|-chan|-kun|-sama|-bo|\bsenpai\b|\bsensei\b)", re.IGNORECASE)


def to_romaji(jp_raw: str) -> str:
    """Convert JP text to offline Hepburn Romaji, honoring Falcom <R>base</Rreading> furigana."""
    if _KKS is None:
        return "(install pykakasi: uv add pykakasi)"
    # Replace <R>kanji</Rreading> with reading so furigana renders accurately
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
    terms = blob.get("terms", blob) if isinstance(blob, dict) else blob
    clean = []
    for t in terms:
        jp = str(t.get("jp", "")).strip()
        en = str(t.get("en", "")).strip()
        if len(jp) >= 2 and en:
            clean.append({"jp": jp, "en": en, "cat": str(t.get("category", ""))})
    # Longest JP terms first for clean non-overlapping highlighting
    clean.sort(key=lambda x: len(x["jp"]), reverse=True)
    return clean


def infer_chapter(file_name: str, fn_name: str) -> str:
    m = re.match(r"EV_(\d{2})_", fn_name or "")
    if m:
        return m.group(1)
    m2 = re.match(r"[a-z](\d{2})\d{2}\.ing$", file_name or "")
    if m2:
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
    overrides: dict[int, str] = {}
    if overrides_path and overrides_path.exists():
        ov = json.loads(overrides_path.read_text(encoding="utf-8"))
        raw_ov = ov["overrides"] if isinstance(ov, dict) and "overrides" in ov else ov
        overrides = {int(k): str(v) for k, v in raw_ov.items() if str(v).strip()}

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
        ORDER BY id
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


def run_audit(rows: list[dict], glossary: list[dict]) -> None:
    total = len(rows)
    translated = [r for r in rows if r["ours"].strip()]
    flagged = [r for r in rows if r["status"] == "flagged"]
    untranslated_ev = [r for r in rows if not r["ours"].strip() and r["fn_name"].startswith("EV_")]

    gloss_hits = 0
    gloss_total = 0
    missed_examples: list[tuple[int, str, str]] = []
    hon_by_speaker: dict[str, Counter] = defaultdict(Counter)

    for r in translated:
        jp_c = r["jp_clean"]
        ours_l = r["ours"].lower()
        for g in glossary:
            if g["jp"] in jp_c:
                gloss_total += 1
                if g["en"].lower() in ours_l:
                    gloss_hits += 1
                else:
                    if len(missed_examples) < 15:
                        missed_examples.append((r["id"], f"{g['jp']}->{g['en']}", r["ours"][:70]))
        if JP_HON_RE.search(jp_c):
            has_en_hon = bool(EN_HON_RE.search(r["ours"]))
            hon_by_speaker[r["speaker"]]["kept" if has_en_hon else "dropped"] += 1

    print("\n=== Chapter / Slice Consistency Audit ===")
    print(f"Total rows in slice       : {total:,}")
    print(f"Translated                : {len(translated):,} ({100*len(translated)/max(1,total):.1f}%)")
    print(f"Untranslated EV_* lines   : {len(untranslated_ev):,}")
    print(f"Flagged QA lines          : {len(flagged):,}")
    if gloss_total:
        print(f"Glossary compliance       : {gloss_hits:,}/{gloss_total:,} ({100*gloss_hits/gloss_total:.1f}%)")

    if flagged:
        print("\nTop flagged QA issues:")
        for r in flagged[:15]:
            print(f"  #{r['id']} [{r['fn_name']} / {r['speaker']}]: {r['qa_notes']}")

    if missed_examples:
        print("\nSample missed glossary terms:")
        for lid, pair, txt in missed_examples:
            print(f"  #{lid} ({pair}): {txt}")

    if hon_by_speaker:
        print("\nHonorific retention by speaker (top 10):")
        ranked = sorted(
            hon_by_speaker.items(),
            key=lambda kv: kv[1]["kept"] + kv[1]["dropped"],
            reverse=True,
        )[:10]
        for sp, c in ranked:
            tot = c["kept"] + c["dropped"]
            print(f"  {sp:<18} kept {c['kept']:>3}/{tot:<3} ({100*c['kept']/tot:.0f}%)")


def build_html(rows: list[dict], glossary: list[dict], title: str) -> str:
    payload_rows = []
    for r in rows:
        jp_c = r["jp_clean"]
        matched = [g for g in glossary if g["jp"] in jp_c]
        missed = [g for g in matched if r["ours"] and g["en"].lower() not in r["ours"].lower()]
        payload_rows.append(
            {
                "id": r["id"],
                "scene": r["fn_name"],
                "file": r["file_name"],
                "speaker": r["speaker"],
                "voiced": r["voiced"],
                "jp": r["jp_raw"],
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
    scenes = sorted({r["scene"] for r in payload_rows})
    scenes_json = json.dumps(scenes, ensure_ascii=False)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(title)} — Kuro TL Inspector</title>
<style>
  :root {{
    --bg: #0f1117; --surface: #171a23; --surface2: #1f2430; --border: #2b3142;
    --text: #e6e9f0; --muted: #8b93a7; --accent: #6ea8fe; --ok: #4ade80;
    --warn: #fbbf24; --bad: #f87171; --gloss: #38bdf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 18px; background: var(--bg); color: var(--text);
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 13.5px; line-height: 1.5;
  }}
  h1 {{ margin: 0 0 4px; font-size: 19px; }}
  .sub {{ color: var(--muted); font-size: 12.5px; margin-bottom: 12px; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 8px; align-items: center;
    position: sticky; top: 0; z-index: 20; background: var(--surface);
    border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px;
  }}
  button, select, input {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 9px; font-size: 12.5px;
  }}
  button {{ cursor: pointer; }}
  button.active {{ background: var(--accent); color: #081020; border-color: var(--accent); font-weight: 600; }}
  button.export {{ background: var(--ok); color: #052e16; border-color: var(--ok); font-weight: 600; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ border: 1px solid var(--border); padding: 7px 9px; vertical-align: top; text-align: left; }}
  th {{ background: var(--surface2); font-size: 11.5px; color: var(--muted); text-transform: uppercase; position: sticky; top: 52px; z-index: 10; }}
  .jp {{ font-family: "Noto Sans JP", sans-serif; color: #dbe4ff; white-space: pre-wrap; }}
  .rom {{ color: #a5b4fc; font-size: 12.5px; white-space: pre-wrap; }}
  .en {{ white-space: pre-wrap; }}
  .edit-box {{
    width: 100%; min-height: 54px; background: #12151e; color: var(--text);
    border: 1px solid #2e364a; border-radius: 5px; padding: 6px; font-family: inherit;
    font-size: 13px; resize: vertical;
  }}
  .edit-box.dirty {{ border-color: var(--ok); background: #102018; }}
  mark.g {{ background: rgba(56, 189, 248, 0.2); color: #bae6fd; padding: 0 2px; border-radius: 3px; cursor: help; }}
  .meta {{ font-size: 11px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .badge {{ padding: 1px 5px; border-radius: 4px; font-size: 10.5px; font-weight: 600; background: var(--surface2); border: 1px solid var(--border); }}
  .badge.voiced {{ color: var(--accent); border-color: #3b5998; }}
  .badge.flag {{ color: var(--bad); border-color: #7f1d1d; background: #2a1215; }}
  .badge.miss {{ color: var(--warn); border-color: #78350f; background: #291d0e; }}
  .badge.ov {{ color: var(--ok); border-color: #166534; background: #0f2618; }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  <div class="sub">{len(payload_rows):,} lines loaded · Original JP → Offline Romaji → NISA EN → Our Gemma 3 EN (editable)</div>

  <div class="toolbar">
    <button id="f-all" class="active" onclick="setFilter('all')">All</button>
    <button id="f-voiced" onclick="setFilter('voiced')">Voiced</button>
    <button id="f-flag" onclick="setFilter('flag')">Flagged / Missed Gloss</button>
    <button id="f-edited" onclick="setFilter('edited')">Edited</button>
    <select id="scene-sel" onchange="render()"></select>
    <input id="q" placeholder="Search JP / Romaji / EN / speaker..." oninput="render()" style="width:230px" />
    <span style="flex:1"></span>
    <span id="cnt" class="sub" style="margin:0"></span>
    <button class="export" onclick="exportOverrides()">Export overrides.json (<span id="ov-cnt">0</span>)</button>
  </div>

  <table>
    <thead>
      <tr>
        <th style="width:120px">Line</th>
        <th style="width:22%">Japanese</th>
        <th style="width:20%">Offline Romaji</th>
        <th style="width:20%">NISA EN</th>
        <th style="width:26%">Our Translation (Editable)</th>
      </tr>
    </thead>
    <tbody id="tbody"></tbody>
  </table>

<script>
const ROWS = {data_json};
const SCENES = {scenes_json};
let filter = 'all';
let overrides = JSON.parse(localStorage.getItem('kuro_tl_overrides') || '{{}}');

const sel = document.getElementById('scene-sel');
sel.innerHTML = '<option value="ALL">All Scenes (' + SCENES.length + ')</option>' +
  SCENES.map(s => `<option value="${{s}}">${{s}}</option>`).join('');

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
  ['all','voiced','flag','edited'].forEach(k => document.getElementById('f-' + k).classList.toggle('active', k === f));
  render();
}}

function onEdit(id, val, orig) {{
  if (val.trim() === orig.trim()) delete overrides[id];
  else overrides[id] = val;
  localStorage.setItem('kuro_tl_overrides', JSON.stringify(overrides));
  document.getElementById('ov-cnt').textContent = Object.keys(overrides).length;
  const el = document.getElementById('ed-' + id);
  if (el) el.classList.toggle('dirty', id in overrides);
}}

function exportOverrides() {{
  const blob = new Blob([JSON.stringify({{ overrides }}, null, 2)], {{ type: 'application/json' }});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'overrides.json';
  a.click();
}}

function render() {{
  const sc = sel.value;
  const q = document.getElementById('q').value.trim().toLowerCase();
  const list = ROWS.filter(r => {{
    if (sc !== 'ALL' && r.scene !== sc) return false;
    if (filter === 'voiced' && !r.voiced) return false;
    if (filter === 'flag' && r.status !== 'flagged' && r.missed.length === 0) return false;
    if (filter === 'edited' && !(r.id in overrides) && r.status !== 'override') return false;
    if (q) {{
      const hay = (r.speaker + ' ' + r.jp + ' ' + r.romaji + ' ' + r.nisa + ' ' + (overrides[r.id] || r.ours)).toLowerCase();
      if (!hay.includes(q)) return false;
    }}
    return true;
  }});

  document.getElementById('cnt').textContent = `Showing ${{list.length}} / ${{ROWS.length}}`;
  document.getElementById('ov-cnt').textContent = Object.keys(overrides).length;

  document.getElementById('tbody').innerHTML = list.slice(0, 600).map(r => {{
    const curVal = (r.id in overrides) ? overrides[r.id] : r.ours;
    const isDirty = (r.id in overrides) || r.status === 'override';
    const badges = [
      r.voiced ? '<span class="badge voiced">VOICED</span>' : '',
      r.status === 'flagged' ? `<span class="badge flag">FLAG: ${{esc(r.qa)}}</span>` : '',
      r.missed.length ? `<span class="badge miss">MISS: ${{esc(r.missed.join(', '))}}</span>` : '',
      isDirty ? '<span class="badge ov">EDITED</span>' : ''
    ].join('');
    const gList = r.gloss.length
      ? `<div class="meta">Glossary: ${{r.gloss.map(g => esc(g.jp + '=' + g.en)).join(' · ')}}</div>` : '';
    return `<tr>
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
          oninput="onEdit(${{r.id}}, this.value, ROWS.find(x=>x.id===${{r.id}}).ours)">${{esc(curVal)}}</textarea>
      </td>
    </tr>`;
  }}).join('');
}}

render();
</script>
</body>
</html>"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Inspect Daybreak translations with offline Romaji, glossary highlights, and QA audit."
    )
    parser.add_argument("--db", default=Path("db/daybreak.db"), type=Path)
    parser.add_argument("--tl-db", default=Path("db/translations.db"), type=Path)
    parser.add_argument("--glossary", default=Path("glossary/glossary.json"), type=Path)
    parser.add_argument("--overrides", default=Path("db/overrides.json"), type=Path)
    parser.add_argument("--chapter", default=None, help="Filter by 2-digit chapter (e.g. 04, 05, 00)")
    parser.add_argument("--scene", default=None, help="Filter by exact fn_name (e.g. EV_04_01_00)")
    parser.add_argument("--file", dest="file_name", default=None, help="Filter by file_name (e.g. c0400.ing)")
    parser.add_argument("--flagged", action="store_true", help="Show only QA-flagged lines")
    parser.add_argument("--search", default=None, help="Substring search across JP/EN/speaker")
    parser.add_argument("--all-lines", action="store_true", help="Include untranslated lines too")
    parser.add_argument("--limit", default=2000, type=int, help="Max rows in HTML (default: 2000)")
    parser.add_argument("--audit", action="store_true", help="Print chapter consistency audit to terminal")
    parser.add_argument("--out", default=Path("build/inspect.html"), type=Path)
    args = parser.parse_args()

    glossary = load_glossary(args.glossary)
    rows = fetch_joined_rows(
        corpus_db=args.db,
        tl_db=args.tl_db,
        overrides_path=args.overrides,
        chapter=args.chapter,
        scene=args.scene,
        file_name=args.file_name,
        flagged_only=args.flagged,
        search=args.search,
        only_translated=not args.all_lines,
        limit=0 if args.audit else args.limit,
    )

    if args.audit:
        run_audit(rows, glossary)
        return

    label = args.scene or (f"Chapter {args.chapter}" if args.chapter else args.file_name or "Translated Slice")
    if args.flagged:
        label += " (Flagged)"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(build_html(rows, glossary, label), encoding="utf-8")
    print(f"Wrote {len(rows):,} lines to {args.out} (Romaji: {'pykakasi OK' if _KKS else 'install pykakasi'})")


if __name__ == "__main__":
    main()