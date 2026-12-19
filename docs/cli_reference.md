# CLI Reference & Architecture

Complete flag reference for all `src/*.py` scripts, shared conventions, environment variables, SQLite schemas, and *Trails through Daybreak* script/district naming.

## Standardized Flag Conventions

All scripts share consistent flag names and defaults so commands are predictable across the pipeline:

| Flag | Default | Used By |
| :--- | :--- | :--- |
| `--db` | `db/daybreak.db` | All scripts |
| `--tl` | `db/translations.db` | `apply_overrides.py`, `audit_chapters.py`, `build_mod.py`, `inspect_tl.py`, `plot_dashboard.py`, `verify_mod.py` |
| `--overrides` / `--dir` | `overrides` | `apply_overrides.py`, `build_mod.py`, `inspect_tl.py`, `plot_dashboard.py`, `verify_mod.py` |
| `--glossary` | `glossary/base_glossary.json` | `build_cast_sheet.py`, `inspect_tl.py` |
| `--jp-tbl` / `--en-tbl` | `decompiled/jp_tbl`, `decompiled/en_tbl` | `build_db.py`, `build_glossary.py`, `build_mod.py` |
| `--out` | Script-specific output path | `build_db.py`, `build_glossary.py`, `build_cast_sheet.py`, `audit_chapters.py`, `inspect_tl.py` |
| `--dry-run` | `false` | `apply_overrides.py`, `build_mod.py` |

### Environment Variables

| Variable | Default | Used By |
| :--- | :--- | :--- |
| `KURO_STEAM_DIR` | `~/.local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak` | `build_mod.py --install` |
| `KURO_RCLONE_REMOTE` | `gdrive:kuro-tl` | `build_mod.py --pull` / `--push` |

---

## Script Reference

### `src/build_db.py`
Builds `db/daybreak.db` from decompiled `.ing` scripts and `.tbl` JSONs, plus an optional matplotlib overview chart.
- `--db` (`db/daybreak.db`): Output SQLite database path.
- `--jp-dir` / `--en-dir` (`decompiled/jp_script.ing`, `decompiled/en_script.ing`): Decompiled script directories.
- `--jp-tbl` / `--en-tbl` (`decompiled/jp_tbl`, `decompiled/en_tbl`): Decompiled `.tbl` JSON directories.
- `--out` / `--plot` (`db/daybreak_overview.png`): Summary dashboard image path.
- `--no-plot`: Skip generating the overview PNG (also skips importing `pandas`/`matplotlib`).

### `src/build_glossary.py`
Extracts a deduplicated JP→EN terminology glossary from `daybreak.db` and `.tbl` JSONs (`character`, `place`, `item`, `skill`, `holo_core`, `enemy`).
- `--db` (`db/daybreak.db`), `--jp-tbl`, `--en-tbl`, `--out` (`glossary/base_glossary.json`).

### `src/build_cast_sheet.py`
Profiles the top speakers in `daybreak.db` (pronouns, speech register, catchphrases, sample lines) and writes global style rules (`Holo Core`, honorifics, etc.).
- `--db` (`db/daybreak.db`), `--glossary` (`glossary/base_glossary.json`), `--out` (`glossary/cast_sheet.json`), `--samples-out` (`glossary/cast_samples.json`).
- `--top` (`90`): Max speakers to profile.
- `--min-lines` (`25`): Minimum dialogue lines required to include a speaker.

### `src/audit_chapters.py`
Prints chapter/Active Voice progress or runs deterministic QA + forensic checks and exports actionable issues with ±2 lines of scene context.
- `--db`, `--tl`, `--out` (`build/audit.json`).
- `--status`: Print chapter + `dev_test` + `active_v` completion table and top missing files, then exit.
- `--chapters 04 05 ...`: Restrict audit to specific chapter buckets (default: all translated chapters).
- `--include-active-voice`: Also audit `active_voice_translations`.
- `--include-short`: Include `TOO_SHORT` / `TOO_LONG`-only lines.
- `--max-width` (`0` = disabled) / `--portrait-max-width` (`0` = disabled): Flag visible lines exceeding width thresholds (e.g., `52` / `46`).

### `src/apply_overrides.py`
Validates and applies manual/audited override JSONs to `translations.db` (auto-detecting both integer script IDs and `"group_id:seq_idx:voice_id"` Active Voice keys).
- Positional `files...` (one or more override JSON files) or `--overrides` / `--dir <file|folder>` (applies all `*.json` in sorted order).
- `--db`, `--tl`, `--dry-run`, `--no-backup`, `--force` (bypass tag-parity checks).

### `src/inspect_tl.py`
Generates a self-contained 4-column HTML human-verification workbench with offline Romaji, glossary highlights, custom tags, per-line verification, and live box-width/tag-parity checks.
- `--db`, `--tl`, `--glossary`, `--overrides`, `--out` (`build/inspect.html`), `--open`.
- Filters: `--chapter`, `--scene`, `--file`, `--speaker`, `--ids`, `--voiced`, `--flagged`, `--untranslated`, `--active-voices`, `--min-width`, `--search`, `--all-lines`, `--limit`.
- Display/wrap targets: `--wrap-width` (`52`), `--portrait-wrap-width` (`46`).

### `src/build_mod.py`
Applies overrides, injects translated `.ing` scripts with portrait-aware soft-wrapping, incrementally compiles `.dat` via `Ingert`, optionally compiles `t_active_voice.tbl`, packs `.p3a`, and installs/copies the mod.
- Paths: `--db`, `--tl`, `--overrides` (`overrides`), `--en-dir`, `--en-tbl`, `--build-dir` (`build/kuro_mod`), `--p3a-name` (`99_kuro_retranslation.p3a`), `--steam-dir`, `--copy-to`.
- Wrapping & tags: `--wrap-width` (`52`), `--portrait-wrap-width` (`46`), `--no-restore-tags`, `--debug-ids [end|start|ruby]`.
- Sync & build controls: `--pull`, `--push`, `--remote`, `--skip-overrides`, `--include-active-voice`, `--force-recompile`, `--install`, `--show-warnings`, `--dry-run`.

### `src/plot_dashboard.py`
Generates 4 high-resolution 4-panel dark-theme PNG analytics dashboards (progress & corpus KPIs, QA & override forensics, character analytics, and length/tag fidelity) plus a terminal summary.
- `--db` (`db/daybreak.db`), `--tl` (`db/translations.db`), `--overrides` (`overrides`), `--run-log` (`run_log.txt`, optional Colab log for GPU/CU metrics), `--out-dir` (`charts`).

### `src/verify_mod.py`
Runs an end-to-end release verification check across `daybreak.db`, `translations.db`, `overrides/*.json`, compiled `.dat`/`.tbl` build artifacts, and Steam `.p3a` SHA-256 parity.
- `--db` (`db/daybreak.db`), `--tl` (`db/translations.db`), `--overrides` (`overrides`), `--build-dir` (`build/kuro_mod`), `--p3a-name` (`99_kuro_retranslation.p3a`), `--steam-dir` (`KURO_STEAM_DIR` or default Steam path), `--skip-steam`.

---

## SQLite Schemas

### `db/daybreak.db` (Source Corpus)
- `dialogues(id, category, file_name, fn_name, fn_seq, opcode, speaker_id, speaker_en, voice_id, is_voiced, jp_line_no, en_line_no, jp_raw, en_raw, jp_clean, en_clean, jp_chars, en_chars, en_words, aligned)`
- `active_voices(group_id, seq_idx, voice_id, jp_raw, en_raw, jp_clean, en_clean, jp_chars, en_words)`
- `characters(char_id, jp_name, en_name)`
- `voice_meta` & `dialogue_fts` (full-text search index)

### `db/translations.db` (Translation Checkpoint)
- `translations(id, category, file_name, fn_name, en_text, status, qa_notes, model, updated_at)`
- `active_voice_translations(group_id, seq_idx, voice_id, en_text, status, qa_notes, model, updated_at)`

---

## Script and District Naming

Story event functions (`EV_XX_*`, `SB_XX_*`, `ET_XX_*`, `CNXX*`, `CIXX*`, `QSX*`) encode their chapter directly in `fn_name`. Regular NPC and party-member talk functions (`TK_*`) do **not** encode a chapter because a single `TK_*` function branches on story flags across multiple chapters.

For Edith hub maps, the digits in `cXXXX.ing` are **district IDs**, not chapter numbers:

| File | Location |
| :--- | :--- |
| `c0000.ing` | Old Town (Arkride Solutions Office, Montmart Bistro) |
| `c0200.ing` | Riverside |
| `c0400.ing` | Station Street |
| `c0600.ing` | Tyrell District |
| `c0800.ing` | Seiden District |
| `c1000.ing`–`c1400.ing` | Chardin, Blacklight, and other Edith districts |
| `t0000.ing`–`t5400.ing` | Regional towns (Creil, Langport, Tharbad, Basel `t3000`–`t3400`, Oración, etc.) |
| `mXXXX.ing` / `lXXXX.ing` / `aXXXX.ing` | Dungeons, field maps, and interiors |
