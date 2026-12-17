# kuro-tl

Dialogue extraction, corpus indexing, and Japanese-to-English retranslation tooling for the PC (PH3/Steam) release of *The Legend of Heroes: Trails through Daybreak* (Falcom ED9 engine).

## Scope

* **In scope**: Scripted dialogue (`script_en/scena/`, `battle/`, `cutscene/`) and field banter subtitles (`table_en/t_active_voice.tbl`), retranslated from Japanese to preserve original tone, pacing, and honorifics (`-san`, `-chan`, `senpai`) for Japanese-audio playthroughs.
* **Out of scope**: Gameplay, combat, UI, item, skill, book, and archive `.tbl` files remain untouched in the generated `.p3a` mod and are read only to build a consistent terminology glossary.

## Current Status

* [x] `.p3a` archive extraction, `.dat` script decompilation (`Ingert`), and `.tbl` JSON conversion (`KuroTools`)
* [x] Aligned JP/EN SQLite corpus (`73,621` dialogue lines, `1,835,050` JP characters, `11,793` voiced lines)
* [x] Verified `.ing` → `.dat` → `.p3a` in-game mod roundtrip via Steam `mods/`
* [ ] Automated `.tbl` glossary extraction and cast honorific/register sheet
* [ ] Prologue pilot translation, model evaluation, and `.ing` reinjection
* [ ] Full corpus translation and release `.p3a` packaging

## Documentation

1. **[Script \& Table Extraction Guide](https://www.google.com/search?q=docs/ed9_extraction_playbook.md)** — Installing `kuro_dlc_tool`, `KuroTools` (including the `tbl2json.py` performance patch), and `Ingert`; unpacking `script.p3a` and `script_en.p3a`; decompiling scripts and converting tables.
2. **[Corpus Indexing \& Mod Roundtrip Guide](https://www.google.com/search?q=docs/ed9_corpus_and_roundtrip.md)** — Verified `.ing` dialogue opcodes and sub-opcodes, building `db/daybreak.db` with `src/build_db.py`, and testing an edited `.p3a` archive in-game.

## Repository Layout

```text
kuro-tl/
├── docs/
│   ├── ed9_extraction_playbook.md
│   └── ed9_corpus_and_roundtrip.md
├── src/
│   └── build_db.py
├── flake.nix
├── pyproject.toml
└── uv.lock
```

Local working directories (`tools/`, `raw/`, `extracted/`, `decompiled/`, `db/`, `build/`) are gitignored and populated locally from your own installation.

## Quick Start

1. Enter the development environment (`nix develop && uv sync`, or install Python 3.12+, `uv`, Rust, `jq`, and SQLite and run `uv sync`).
2. Follow [docs/ed9\_extraction\_playbook.md](https://www.google.com/search?q=docs/ed9_extraction_playbook.md) to unpack and decompile your Steam copy.
3. Follow [docs/ed9\_corpus\_and\_roundtrip.md](https://www.google.com/search?q=docs/ed9_corpus_and_roundtrip.md) to build `db/daybreak.db` and verify the in-game `.p3a` roundtrip.

## Notice

This repository contains tooling and documentation only. No copyrighted game archives, scripts, audio, or extracted text databases are included; you must supply your own legal copy of the game.
