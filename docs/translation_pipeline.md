# Translation Pipeline

Running the full-game translation pass in Google Colab using `notebooks/full_game_gemma3_vllm.ipynb` and syncing progress with Google Drive.

## Overview

- **Model**: `RedHatAI/gemma-3-27b-it-quantized.w4a16` (AWQ/W4A16 27B)
- **Runtime**: Google Colab L4 GPU (24 GB VRAM) with vLLM V1
- **Checkpointing**: SQLite (`translations.db`) with periodic sync to Google Drive (`gdrive:kuro-tl/` or `KURO_RCLONE_REMOTE`) and a live `progress_status.md` log

## 1. Sync Inputs to Google Drive

Before starting a Colab run, make sure your Google Drive folder (`gdrive:kuro-tl/`) has the corpus, glossary, and cast sheet:

```bash
rclone copyto db/daybreak.db gdrive:kuro-tl/daybreak.db
rclone copyto glossary/base_glossary.json gdrive:kuro-tl/glossary/base_glossary.json
rclone copyto glossary/cast_sheet.json gdrive:kuro-tl/glossary/cast_sheet.json
```

`translations.db` is created automatically on the first run and resumed on subsequent sessions.

> **Avoid concurrent writes**: Never push a local `db/translations.db` to Drive while a Colab session is running, or one copy will overwrite the other. Wait until Colab stops, pull `translations.db`, apply overrides locally, and push back if needed.

## 2. Configure and Run the Notebook

Open `notebooks/full_game_gemma3_vllm.ipynb` in Colab (L4 GPU runtime):

1. **Mount Drive & Configure Scope**: Set `RUN_SCOPE` (e.g., `"full"`, `"chapter:04"`, `"story_ch4_plus"`, `"scene:EV_04_02_00"`, or `"active_voice"`), `ACTIVE_POOL_SIZE` (default `8`), and leave `FORCE_REDO_SCENES = []` unless deliberately retranslating specific scenes.
2. **Load Model**: Initializes `RedHatAI/gemma-3-27b-it-quantized.w4a16` in vLLM with prefix caching.
3. **Engine & Prompting**: Dynamically injects only the `base_glossary.json` and `cast_sheet.json` terms appearing in each scene, enforces strict terminology (`Holo Core`, `Langport`, etc.) and Falcom control-tag parity, and cleans malformed `</C\d+>` tags or leaked `[ruby]` brackets.
4. **Checkpointed Loop**: Translates scenes in priority order, commits completed scenes to `translations.db`, and syncs back to Drive.

## 3. Chapter Codes & Edith Hub-Map Coverage

Check your live chapter and Active Voice completion table locally at any time:

```bash
uv run python src/audit_chapters.py --status
```

Internal chapter buckets map as:

| Bucket | Contents |
| :--- | :--- |
| `00` | Prologue (`EV_00_*`) + Old Town / Montmart `TK_*` hub talks (`c0000.ing`) |
| `01`–`05` | Chapters 1–5 (`EV_01_*`–`EV_05_*`, `SB_*`, `CN*`/`CI*`, `QS*`) |
| `06` | Finale (`EV_06_*`) + Tyrell District `TK_*` hub talks (`c0600.ing`) |
| `08` | Intermission / Connect & late-game events (`EV_08_*`) + Seiden District `TK_*` (`c0800.ing`) |
| `other` | Shared hub/town NPC talks in maps without a `00`–`08` prefix (`c1000`–`c1400`, `t0000`, `t1000`, `t2000`, `t4000`, etc.) |
| `dev_test` | Unused/debug test functions (`DEV_*`, `TEST_*`, `DEBUG_*`) |
| `active_v` | Field and combat pop-up voiced subtitles (`t_active_voice.tbl`) |

> **Important for partial-chapter playthroughs**: In *Trails through Daybreak*, Edith district filenames (`c0000.ing` = Old Town / Montmart Bistro, `c0200.ing` = Riverside, `c0400.ing` = Station Street, `c0600.ing` = Tyrell District, `c0800.ing` = Seiden District) are **map IDs, not chapter numbers**. Story events (`EV_04_*`) inside `c0000.ing` are classified under Chapter `04`, but regular NPC and party-member talks (`TK_*`) inside Montmart live in shared functions that branch on story flags across every chapter—so they fall into `00` (`c0000.ing`), `02` (`c0200.ing`), and `other`. If you start playing from a mid-game chapter (e.g. Chapter 4), translate `c0000.ing`, `c0200.ing`, and `other` as well so Montmart and Edith hub conversations are not left in NISA English.

See [CLI Reference \& Architecture](cli_reference.md#script-and-district-naming) for the full map breakdown.

## Troubleshooting

- **`EngineDeadError` after interrupting a run**: Stopping the translation cell mid-generation kills the background vLLM V1 `EngineCore` worker. Do not re-run the loop cell directly — use **Runtime → Restart session** and run from the top.
- **Updating `cast_sheet.json` mid-project**: Upload the updated file to Drive, then restart the Colab session (or re-run from the engine setup cell if vLLM is idle) so the in-memory tables reload.

## Next Step

Once a chapter finishes syncing, continue to [QA \& Overrides](qa_and_overrides.md).
