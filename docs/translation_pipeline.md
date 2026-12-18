# Translation Pipeline

Running the full-game translation pass in Google Colab using `notebooks/full_game_gemma3_vllm.ipynb` and syncing progress with Google Drive.

## Overview

- **Model**: `RedHatAI/gemma-3-27b-it-quantized.w4a16` (AWQ/W4A16 27B)
- **Runtime**: Google Colab L4 GPU (24 GB VRAM) with vLLM V1
- **Checkpointing**: SQLite (`translations.db`) with periodic sync to Google Drive (`gdrive:kuro-tl/`) and a live `progress_status.md` log

## 1. Sync Inputs to Google Drive

Before starting a Colab run, make sure your Google Drive folder (`gdrive:kuro-tl/`) has the corpus, glossary, and cast sheet:

```bash
rclone copyto db/daybreak.db gdrive:kuro-tl/daybreak.db
rclone copyto glossary/base_glossary.json gdrive:kuro-tl/base_glossary.json
rclone copyto cast_sheet.json gdrive:kuro-tl/cast_sheet.json
```

`translations.db` is created automatically on the first run and resumed on subsequent sessions.

> **Avoid concurrent writes**: Never push a local `db/translations.db` to Drive while a Colab session is running, or one copy will overwrite the other. Wait until Colab stops, pull `translations.db`, apply overrides locally, and push back if needed.

## 2. Configure and Run the Notebook

Open `notebooks/full_game_gemma3_vllm.ipynb` in Colab (L4 GPU runtime):

1. **Mount Drive & Configure Scope**: Set `SCOPE` (e.g., a chapter or full game), `ACTIVE_POOL_SIZE` (default `8`), and leave `FORCE_REDO_SCENES = []` unless deliberately retranslating specific scenes.
2. **Load Model**: Initializes `RedHatAI/gemma-3-27b-it-quantized.w4a16` in vLLM with prefix caching.
3. **Engine & Prompting**: Dynamically injects only the `base_glossary.json` and `cast_sheet.json` terms appearing in each scene, enforces strict terminology and Falcom control-tag checks, and cleans malformed `</C\d+>` tags or leaked `[ruby]` brackets.
4. **Checkpointed Loop**: Translates scenes in priority order, commits completed scenes to `translations.db`, and syncs back to Drive.

Internal chapter codes map as `00` = Prologue, `01`–`05` = Chapters 1–5, `06` = Finale.

## Troubleshooting

- **`EngineDeadError` after interrupting a run**: Stopping the translation cell mid-generation kills the background vLLM V1 `EngineCore` worker. Do not re-run the loop cell directly — use **Runtime → Restart session** and run from the top.
- **Updating `cast_sheet.json` mid-project**: Upload the updated file to Drive, then restart the Colab session (or re-run from the engine setup cell if vLLM is idle) so the in-memory tables reload.

## Next Step

Once a chapter finishes syncing, continue to [QA \& Overrides](https://www.google.com/search?q=qa_and_overrides.md).
