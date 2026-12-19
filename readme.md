# kuro-tl

Dialogue extraction, corpus indexing, Japanese-to-English retranslation, human QA, and incremental `.p3a` mod packaging for the PC (PH3/Steam) release of *The Legend of Heroes: Trails through Daybreak* (Falcom ED9 engine), aimed at Japanese-audio playthroughs.

## Scope

- **Translated**: Scripted dialogue (`scena/`, `battle/`, `cutscene/`) and field/combat banter subtitles (`t_active_voice.tbl`), retranslated directly from Japanese to preserve original tone, pacing, and spoken honorifics.
- **Untouched**: Gameplay, UI, item, skill, book, and archive `.tbl` files are never modified in the generated `.p3a` mod; they are read only to build a terminology glossary.

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Rust (`rustc` and `cargo`) for building `Ingert`
- Git and SQLite
- A legal PC (Steam) copy of *Trails through Daybreak*
- *(Optional)* `rclone` for Google Drive syncing (`pykakasi` for offline Hepburn Romaji is already included in `pyproject.toml`)

## Quick Start

1. **Install dependencies**:
   ```bash
   uv sync
   ```
   *(If you use Nix, enter the dev shell with `nix develop` first.)*

2. **Extract scripts and tables**: Unpack `script.p3a` / `script_en.p3a`, decompile `.dat` scripts with `Ingert`, and convert `.tbl` files to JSON with `KuroTools`. See [Script \& Table Extraction](docs/ed9_extraction_playbook.md).

3. **Build the corpus, glossary, and cast sheet**:
   ```bash
   uv run python src/build_db.py
   uv run python src/build_glossary.py
   uv run python src/build_cast_sheet.py
   ```
   See [Corpus Indexing \& Mod Building](docs/ed9_corpus_and_roundtrip.md).

4. **Run translation**: Upload `db/daybreak.db`, `glossary/base_glossary.json`, and `glossary/cast_sheet.json` to Google Drive and run `notebooks/full_game_gemma3_vllm.ipynb` on Colab. See [Translation Pipeline](docs/translation_pipeline.md).

5. **Check progress, audit, and review**:
   ```bash
   # Chapter & Active Voice completion table
   uv run python src/audit_chapters.py --status

   # Export actionable QA + forensic issues
   uv run python src/audit_chapters.py --chapters 04 05 --include-active-voice --out build/audit.json

   # Open the interactive human-verification HTML workbench
   uv run python src/inspect_tl.py --chapter 04 --overrides overrides/ --out build/inspect_ch04.html --open

   # Replay verified script + Active Voice overrides into translations.db
   uv run python src/apply_overrides.py --dir overrides
   ```
   See [QA \& Overrides](docs/qa_and_overrides.md).

6. **Build, verify, and install the mod** (with portrait-aware soft-wrapping and Active Voices):
   ```bash
   uv run python src/build_mod.py --include-active-voice --install
   uv run python src/verify_mod.py
   ```

7. **Generate visual analytics dashboards** (optional — 4 dark-theme 4-panel PNGs + corpus summary):
   ```bash
   uv run python src/plot_dashboard.py --out-dir charts
   ```

## Documentation

- [Script \& Table Extraction](docs/ed9_extraction_playbook.md) — Setting up `kuro_dlc_tool`, `KuroTools`, and `Ingert`, unpacking `.p3a` archives, decompiling `.dat` scripts, and exporting `.tbl` JSONs.
- [Corpus Indexing \& Mod Building](docs/ed9_corpus_and_roundtrip.md) — ED9 dialogue opcodes, building `db/daybreak.db`, portrait-aware wrapping, and compiling/packing `.p3a` mods with `build_mod.py`.
- [Translation Pipeline](docs/translation_pipeline.md) — Running the Colab vLLM notebook, syncing with Google Drive, understanding chapter vs. hub-map (`c0000.ing`) coverage, and handling restarts.
- [QA \& Overrides](docs/qa_and_overrides.md) — Style rules, Falcom control-tag parity, chapter/Active Voice auditing, replayable overrides, and the `inspect_tl.py` human-verification workbench.
- [CLI Reference \& Architecture](docs/cli_reference.md) — Complete flag reference for all `src/*.py` tools, environment variables, SQLite schemas, and script/district naming conventions.

---

*This repository contains tooling, documentation, and speaker/terminology reference metadata (`glossary/cast_sheet.json`) only. No copyrighted game archives, scripts, audio, or text databases are distributed here.*