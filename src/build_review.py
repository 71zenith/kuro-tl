#!/usr/bin/env python3
"""
Build a self-contained HTML side-by-side comparison and Blind A/B review page
from pilot/prologue_input.json and all pilot/out_*.json model outputs.

Run from the kuro-tl repo root:
    uv run python src/build_review.py
Then open pilot/review.html in your browser.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

ROOT = Path.cwd()
PILOT_DIR = ROOT / "pilot"
INPUT_PATH = PILOT_DIR / "prologue_input.json"
OUT_HTML = PILOT_DIR / "review.html"

TAG_RE = re.compile(r"<(?:k|KR|C\d+|s\d+)>|\{item:\d+\}")
JP_HONORIFIC_RE = re.compile(
    r"(?:さん|ちゃん|くん|様|先輩|先生|兄ちゃん|姉ちゃん|お兄さん|お姉さん|おっさん)"
)
EN_HONORIFIC_RE = re.compile(
    r"(?:-san|-chan|-kun|-sama|\bsenpai\b|\bsensei\b|niichan|neechan|nii-chan|nee-chan|\bold man\b)",
    re.IGNORECASE,
)


def extract_tags(text: str) -> list[str]:
    return sorted(TAG_RE.findall(text or ""))


def evaluate_models(pilot: dict, models: list[dict]) -> tuple[list[dict], list[dict]]:
    """Compute per-line QA flags and per-model summary scorecards."""
    stats = {
        m["key"]: {
            "key": m["key"],
            "label": m["label"],
            "translated": 0,
            "tag_total": 0,
            "tag_ok": 0,
            "hon_total": 0,
            "hon_ok": 0,
            "gloss_total": 0,
            "gloss_ok": 0,
            "len_ratios": [],
            "long_flags": 0,
        }
        for m in models
    }

    rows_data = []
    for scene in pilot["scenes"]:
        matched_gloss = scene.get("matched_glossary", [])
        for ln in scene["lines"]:
            lid = str(ln["id"])
            jp_raw = ln["jp_raw"]
            jp_clean = ln["jp_clean"]
            nisa_clean = ln["en_clean"]
            nisa_len = max(1, len(nisa_clean))

            req_tags = extract_tags(jp_raw)
            has_hon = bool(JP_HONORIFIC_RE.search(jp_clean))
            line_gloss = [g for g in matched_gloss if g["jp"] in jp_clean]

            model_cells = {}
            any_flag = False
            for m in models:
                mk = m["key"]
                st = stats[mk]
                tr = m["translations"].get(lid, "")
                flags = []

                if tr.strip():
                    st["translated"] += 1
                    ratio = len(tr) / nisa_len
                    st["len_ratios"].append(ratio)
                    if len(tr) > 60 and ratio > 1.45:
                        flags.append("LONG")
                        st["long_flags"] += 1
                else:
                    flags.append("MISSING")

                if req_tags:
                    st["tag_total"] += 1
                    got_tags = extract_tags(tr)
                    if got_tags == req_tags:
                        st["tag_ok"] += 1
                    else:
                        flags.append("TAG")

                if has_hon:
                    st["hon_total"] += 1
                    if EN_HONORIFIC_RE.search(tr):
                        st["hon_ok"] += 1
                    else:
                        flags.append("HON")

                if line_gloss:
                    for g in line_gloss:
                        st["gloss_total"] += 1
                        if g["en"].lower() in tr.lower():
                            st["gloss_ok"] += 1
                        else:
                            if "GLOSS" not in flags:
                                flags.append("GLOSS")

                if flags:
                    any_flag = True
                model_cells[mk] = {"text": tr, "flags": flags}

            rows_data.append(
                {
                    "id": ln["id"],
                    "scene": scene["fn_name"],
                    "speaker": ln["speaker_en"] or f"ID:{ln['speaker_id']}",
                    "voiced": ln["voice_id"] is not None,
                    "has_hon": has_hon,
                    "any_flag": any_flag,
                    "jp": jp_raw,
                    "nisa": nisa_clean,
                    "glossary": [f"{g['jp']}={g['en']}" for g in line_gloss],
                    "models": model_cells,
                }
            )

    summary = []
    total_lines = pilot["total_lines"]
    for m in models:
        st = stats[m["key"]]
        avg_ratio = (
            sum(st["len_ratios"]) / len(st["len_ratios"])
            if st["len_ratios"]
            else 0.0
        )
        summary.append(
            {
                "key": st["key"],
                "label": st["label"],
                "translated": f"{st['translated']}/{total_lines}",
                "tag_pct": (
                    f"{100 * st['tag_ok'] / st['tag_total']:.0f}% ({st['tag_ok']}/{st['tag_total']})"
                    if st["tag_total"]
                    else "n/a"
                ),
                "hon_pct": (
                    f"{100 * st['hon_ok'] / st['hon_total']:.0f}% ({st['hon_ok']}/{st['hon_total']})"
                    if st["hon_total"]
                    else "n/a"
                ),
                "gloss_pct": (
                    f"{100 * st['gloss_ok'] / st['gloss_total']:.0f}% ({st['gloss_ok']}/{st['gloss_total']})"
                    if st["gloss_total"]
                    else "n/a"
                ),
                "avg_len": f"{avg_ratio:.2f}x",
                "long_flags": st["long_flags"],
            }
        )

    return summary, rows_data


def build_html(pilot: dict, models: list[dict], summary: list[dict], rows: list[dict]) -> str:
    scenes = [s["fn_name"] for s in pilot["scenes"]]
    data_json = json.dumps(
        {"models": [{"key": m["key"], "label": m["label"]} for m in models], "summary": summary, "rows": rows, "scenes": scenes},
        ensure_ascii=False,
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>{html.escape(pilot.get("pilot_name", "Pilot Review"))} — Model Comparison</title>
<style>
  :root {{
    --bg: #0f1117; --surface: #171a23; --surface2: #1f2430; --border: #2b3142;
    --text: #e6e9f0; --muted: #8b93a7; --accent: #6ea8fe; --ok: #4ade80;
    --warn: #fbbf24; --bad: #f87171; --hon: #c084fc;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 20px; background: var(--bg); color: var(--text);
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    font-size: 14px; line-height: 1.5;
  }}
  h1 {{ margin: 0 0 4px; font-size: 20px; }}
  .sub {{ color: var(--muted); margin-bottom: 16px; font-size: 13px; }}
  .card {{
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 10px; padding: 14px 16px; margin-bottom: 16px;
  }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{
    border: 1px solid var(--border); padding: 8px 10px;
    vertical-align: top; text-align: left;
  }}
  th {{ background: var(--surface2); font-weight: 600; font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.03em; }}
  .score-table td {{ font-variant-numeric: tabular-nums; }}
  .toolbar {{
    display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
    position: sticky; top: 0; z-index: 20; background: var(--surface);
    border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; margin-bottom: 14px;
  }}
  button, select {{
    background: var(--surface2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 10px; font-size: 13px; cursor: pointer;
  }}
  button.active {{ background: var(--accent); color: #0b1020; border-color: var(--accent); font-weight: 600; }}
  button.reveal {{ background: #22c55e; color: #052e16; border-color: #22c55e; font-weight: 600; }}
  .review-table thead th {{ position: sticky; top: 56px; z-index: 10; }}
  .jp {{ font-family: "Noto Sans JP", "Hiragino Sans", "Yu Gothic", sans-serif; font-size: 13.5px; color: #dbe4ff; white-space: pre-wrap; }}
  .en {{ white-space: pre-wrap; }}
  .meta {{ font-size: 11px; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }}
  .badge {{
    display: inline-block; padding: 1px 6px; border-radius: 4px;
    font-size: 10.5px; font-weight: 600; background: var(--surface2); border: 1px solid var(--border);
  }}
  .badge.voiced {{ color: var(--accent); border-color: #3b5998; }}
  .badge.hon {{ color: var(--hon); border-color: #6b21a8; }}
  .badge.flag {{ color: var(--bad); border-color: #7f1d1d; background: #2a1215; }}
  .badge.long {{ color: var(--warn); border-color: #78350f; background: #291d0e; }}
  .vote-btn {{
    margin-top: 6px; font-size: 11px; padding: 3px 8px; opacity: 0.75;
  }}
  .vote-btn.picked {{ background: var(--ok); color: #052e16; border-color: var(--ok); opacity: 1; font-weight: 700; }}
  .hidden {{ display: none !important; }}
  .gloss-hint {{ font-size: 11px; color: var(--muted); margin-top: 4px; }}
</style>
</head>
<body>
  <h1>{html.escape(pilot.get("pilot_name", "Prologue Pilot"))} — Translation Review</h1>
  <div class="sub">{pilot["total_lines"]} lines ({pilot["total_voiced"]} voiced) · Comparing {len(models)} model(s) against JP and NISA EN</div>

  <div id="scorecard-wrap" class="card">
    <table class="score-table">
      <thead>
        <tr>
          <th>Model</th>
          <th>Translated</th>
          <th>Tag Integrity</th>
          <th>Honorific Retention</th>
          <th>Glossary Match</th>
          <th>Avg Len vs NISA</th>
          <th>Long Flags (&gt;1.45x)</th>
          <th>Your Votes</th>
        </tr>
      </thead>
      <tbody id="scorecard-body"></tbody>
    </table>
  </div>

  <div class="toolbar">
    <button id="f-all" class="active" onclick="setFilter('all')">All</button>
    <button id="f-voiced" onclick="setFilter('voiced')">Voiced Only</button>
    <button id="f-hon" onclick="setFilter('hon')">Honorific Lines</button>
    <button id="f-flag" onclick="setFilter('flag')">Flagged Issues</button>
    <select id="scene-select" onchange="renderTable()"></select>
    <span style="flex:1"></span>
    <button id="blind-btn" onclick="toggleBlind()">Enable Blind A/B Mode</button>
    <button onclick="clearVotes()">Reset Votes</button>
    <span id="row-count" class="sub" style="margin:0"></span>
  </div>

  <table class="review-table">
    <thead id="review-head"></thead>
    <tbody id="review-body"></tbody>
  </table>

<script>
const DATA = {data_json};
let currentFilter = 'all';
let blindMode = false;
let votes = JSON.parse(localStorage.getItem('kuro_pilot_votes') || '{{}}');

// Deterministic shuffle per scene for Blind Mode
function getModelOrder(sceneName) {{
  const arr = [...DATA.models];
  if (!blindMode) return arr;
  let hash = 0;
  for (let i = 0; i < sceneName.length; i++) hash = ((hash << 5) - hash) + sceneName.charCodeAt(i);
  for (let i = arr.length - 1; i > 0; i--) {{
    hash = Math.abs((hash * 1664525 + 1013904223) | 0);
    const j = hash % (i + 1);
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }}
  return arr;
}}

function esc(s) {{
  return (s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}

function initScenes() {{
  const sel = document.getElementById('scene-select');
  sel.innerHTML = '<option value="ALL">All Scenes</option>' +
    DATA.scenes.map(s => `<option value="${{s}}">${{s}}</option>`).join('');
}}

function setFilter(f) {{
  currentFilter = f;
  ['all','voiced','hon','flag'].forEach(k => {{
    document.getElementById('f-' + k).classList.toggle('active', k === f);
  }});
  renderTable();
}}

function toggleBlind() {{
  blindMode = !blindMode;
  const btn = document.getElementById('blind-btn');
  btn.textContent = blindMode ? 'Reveal Models & Scoreboard' : 'Enable Blind A/B Mode';
  btn.classList.toggle('reveal', blindMode);
  document.getElementById('scorecard-wrap').classList.toggle('hidden', blindMode);
  renderScorecard();
  renderTable();
}}

function vote(lineId, modelKey) {{
  if (votes[lineId] === modelKey) delete votes[lineId];
  else votes[lineId] = modelKey;
  localStorage.setItem('kuro_pilot_votes', JSON.stringify(votes));
  renderScorecard();
  renderTable();
}}

function clearVotes() {{
  votes = {{}};
  localStorage.removeItem('kuro_pilot_votes');
  renderScorecard();
  renderTable();
}}

function renderScorecard() {{
  const tally = {{}};
  Object.values(votes).forEach(k => tally[k] = (tally[k] || 0) + 1);
  const tbody = document.getElementById('scorecard-body');
  tbody.innerHTML = DATA.summary.map(s => `
    <tr>
      <td><strong>${{esc(s.label)}}</strong></td>
      <td>${{esc(s.translated)}}</td>
      <td>${{esc(s.tag_pct)}}</td>
      <td>${{esc(s.hon_pct)}}</td>
      <td>${{esc(s.gloss_pct)}}</td>
      <td>${{esc(s.avg_len)}}</td>
      <td>${{s.long_flags}}</td>
      <td><strong>${{tally[s.key] || 0}}</strong></td>
    </tr>
  `).join('');
}}

function renderTable() {{
  const sceneFilter = document.getElementById('scene-select').value;
  const filtered = DATA.rows.filter(r => {{
    if (sceneFilter !== 'ALL' && r.scene !== sceneFilter) return false;
    if (currentFilter === 'voiced' && !r.voiced) return false;
    if (currentFilter === 'hon' && !r.has_hon) return false;
    if (currentFilter === 'flag' && !r.any_flag) return false;
    return true;
  }});

  document.getElementById('row-count').textContent = `Showing ${{filtered.length}} / ${{DATA.rows.length}} lines`;

  const letters = ['Model A', 'Model B', 'Model C', 'Model D', 'Model E'];
  const headCols = blindMode
    ? DATA.models.map((_, i) => `<th>${{letters[i] || 'Model ' + (i+1)}}</th>`).join('')
    : DATA.models.map(m => `<th>${{esc(m.label)}}</th>`).join('');
  document.getElementById('review-head').innerHTML = `
    <tr>
      <th style="width:110px">Line</th>
      <th style="width:22%">Japanese</th>
      <th style="width:18%">NISA EN</th>
      ${{headCols}}
    </tr>`;

  document.getElementById('review-body').innerHTML = filtered.map(r => {{
    const order = getModelOrder(r.scene);
    const badges = [
      r.voiced ? '<span class="badge voiced">VOICED</span>' : '',
      r.has_hon ? '<span class="badge hon">HONORIFIC</span>' : ''
    ].join('');
    const glossHtml = r.glossary.length
      ? `<div class="gloss-hint">Glossary: ${{esc(r.glossary.join(', '))}}</div>` : '';

    const modelCells = order.map(m => {{
      const cell = r.models[m.key];
      const fHtml = cell.flags.map(fl =>
        `<span class="badge ${{fl === 'LONG' ? 'long' : 'flag'}}">${{fl}}</span>`
      ).join('');
      const picked = votes[r.id] === m.key;
      return `
        <td>
          <div class="en">${{esc(cell.text)}}</div>
          <div class="meta">${{fHtml}}</div>
          <button class="vote-btn ${{picked ? 'picked' : ''}}" onclick="vote(${{r.id}}, '${{m.key}}')">
            ${{picked ? '✓ Picked' : 'Pick'}}
          </button>
        </td>`;
    }}).join('');

    return `
      <tr>
        <td>
          <div><strong>${{esc(r.speaker)}}</strong></div>
          <div class="meta"><span>#${{r.id}}</span><span>${{esc(r.scene)}}</span></div>
          <div class="meta">${{badges}}</div>
        </td>
        <td><div class="jp">${{esc(r.jp)}}</div>${{glossHtml}}</td>
        <td><div class="en">${{esc(r.nisa)}}</div></td>
        ${{modelCells}}
      </tr>`;
  }}).join('');
}}

initScenes();
renderScorecard();
renderTable();
</script>
</body>
</html>
"""


def main() -> None:
    pilot = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
    out_files = sorted(PILOT_DIR.glob("out_*.json"))
    if not out_files:
        print("No pilot/out_*.json files found yet. Run Gemini or Colab first.")
        return

    models = []
    for p in out_files:
        blob = json.loads(p.read_text(encoding="utf-8"))
        models.append(
            {
                "key": p.stem,
                "label": blob.get("model", p.stem),
                "translations": blob.get("translations", {}),
            }
        )

    summary, rows = evaluate_models(pilot, models)
    OUT_HTML.write_text(build_html(pilot, models, summary, rows), encoding="utf-8")
    print(f"Built {OUT_HTML} comparing {len(models)} model(s): {[m['label'] for m in models]}")
    for s in summary:
        print(
            f"  {s['label']:<36} | lines {s['translated']} | "
            f"tags {s['tag_pct']} | hon {s['hon_pct']} | gloss {s['gloss_pct']} | len {s['avg_len']}"
        )


if __name__ == "__main__":
    main()