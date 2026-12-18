# kuro-tl

Dialogue extraction, corpus indexing, and Japanese-to-English retranslation tooling for the PC (PH3/Steam) release of *The Legend of Heroes: Trails through Daybreak* (Falcom ED9 engine), aimed at Japanese-audio playthroughs.

## Scope

- **Translated**: Scripted dialogue (`scena/`, `battle/`, `cutscene/`) and field banter subtitles (`t_active_voice.tbl`), retranslated directly from Japanese to preserve original tone, pacing, and spoken honorifics.
- **Untouched**: Gameplay, UI, item, skill, book, and archive `.tbl` files are never modified in the generated `.p3a` mod; they are read only to build a terminology glossary.

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Rust (`rustc` and `cargo`)
- Git, `jq`, and SQLite
- A legal PC (Steam) copy of *Trails through Daybreak*

## Quick Start

1. **Install dependencies**:
   ```bash
   uv sync
   ```
   *(If you use Nix, run `nix develop` first.)*

2. **Extract scripts and tables**: Unpack `script.p3a` / `script_en.p3a`, decompile `.dat` scripts with `Ingert`, and convert `.tbl` files to JSON with `KuroTools`. See [Script \& Table Extraction](https://www.google.com/search?q=docs/ed9_extraction_playbook.md).

3. **Build the corpus, glossary, and cast sheet**:
   ```bash
   uv run python src/build_db.py
   uv run python src/build_glossary.py
   uv run python src/build_cast_sheet.py
   ```
   See [Corpus Indexing \& Mod Building](https://www.google.com/search?q=docs/ed9_corpus_and_roundtrip.md) for opcode details and database inspection.

4. **Run translation**: Upload `db/daybreak.db`, `glossary/base_glossary.json`, and `cast_sheet.json` to Google Drive and run `notebooks/full_game_gemma3_vllm.ipynb` on Colab. See [Translation Pipeline](https://www.google.com/search?q=docs/translation_pipeline.md).

5. **Audit and apply overrides**: Pull `translations.db`, audit completed chapters, and apply replayable fixes from `overrides/`:
   ```bash
   uv run python src/audit_chapters.py --chapters 06 --out audit.json
   uv run python src/apply_overrides.py --dir overrides
   ```
   See [QA \& Overrides](https://www.google.com/search?q=docs/qa_and_overrides.md).

6. **Build and install the mod**:
   ```bash
   uv run python src/build_mod.py --install
   ```

## Documentation

- [Script \& Table Extraction](https://www.google.com/search?q=docs/ed9_extraction_playbook.md) — Setting up `kuro_dlc_tool`, `KuroTools`, and `Ingert`, unpacking `.p3a` archives, decompiling `.dat` scripts, and exporting `.tbl` JSONs.
- [Corpus Indexing \& Mod Building](https://www.google.com/search?q=docs/ed9_corpus_and_roundtrip.md) — ED9 dialogue opcodes, building `db/daybreak.db`, and compiling/packing `.p3a` mods with `build_mod.py`.
- [Translation Pipeline](https://www.google.com/search?q=docs/translation_pipeline.md) — Running the Colab vLLM notebook, syncing with Google Drive, and handling restarts.
- [QA \& Overrides](https://www.google.com/search?q=docs/qa_and_overrides.md) — Style rules, Falcom control-tag parity, chapter auditing, replayable overrides, and HTML spot-checking.

---

*This repository contains tooling, documentation, and override patches only. No copyrighted game archives, scripts, audio, or text databases are distributed here.*
