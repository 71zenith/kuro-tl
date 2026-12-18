# QA & Overrides

Translation style guidelines, chapter and Active Voice auditing (`src/audit_chapters.py`), replayable overrides (`src/apply_overrides.py`), and the interactive HTML human-verification workbench (`src/inspect_tl.py`).

## Style Rules

1. **JP-Audio Alignment**: Match Japanese intent, pacing, and emotional register. Strip unprompted profanity, memes, and localization padding.
2. **Spoken Honorifics**: Keep JP suffixes (`-san`, `-chan`, `-kun`, `-sama`, `-bo`, `senpai`, `sensei`, `dono`, `ani`) only when spoken in the Japanese line. Use English titles before names for translated titles (e.g., `Professor Cronkite`, `Director Kilika`, `Chief Engineer Giscard`).
3. **Core Terminology**:
   - `ホロウコア` → `Holo Core`, `ホロウ` → `Holo` (never `Hollow`)
   - `アークライド解決事務所` → `Arkride Solutions Office`, `裏解決屋` → `Spriggan`
   - `バーゼル理科大学` / `理科大学` → `Basel Institute of Science` / `Institute of Science`
   - `煌都` → `Langport`, `クレイユ村` → `Creil Village`, `ヴェルヌ社` → `Verne Company`
   - `準Ｓ級` → `Quasi-S-rank`, `戦士団` → `Warrior Corps`, `大地の竜` → `Jormungandr`
   - `レン` → `Renne`, `ヤン・クロンカイト` → `Professor Yang Cronkite`
   - `首都` (in Calvard) → `capital` / `Edith` (never `Imperial Capital`)
4. **Expressive vs. Plain Romaji**: Keep expressive laughs and fillers (`fufu...`, `ehehe`, `ufufu`, `muu...`), but translate plain affirmatives and interjections (`Hai!`, `Ouh`, `Ooh`, `Hooh`, `Uun`, `Aaan`, `Fuu`, `Kukuku`, `Kyaa`, `Ttakku`, `Wara wara`) into natural English.
5. **Control Tags**: Preserve only the exact Falcom tags present in `jp_raw`:
   - Box/advance: `<K>`, `<KL>`, `<KR>`, `<k>`
   - Formatting: `<C0>`–`<C8>` (never `</C\d+>`), `<B>`/`</B>`, `<S2>`–`<S6>`
   - Timing/expressions: `<w...>`, `<W...>`, `<E0>`–`<E5>`, `<#E_...#M_...#B_...>`
   - Interpolations: `{item:...}`, `{global_work(...)}`
   - Strip ruby tags `<R>base</Rreading>` without echoing `[reading]`.

## 1. Check Status & Audit Chapters

Pull the latest `translations.db` from Google Drive, check overall progress, and export actionable issues (missing lines, pipeline QA flags, tag mismatches, glossary errors, JP leaks, speaker-prefix leaks, stray romaji, and optional line-width overflows):

```bash
rclone copyto gdrive:kuro-tl/translations.db db/translations.db

# Print chapter + Active Voice progress table
uv run python src/audit_chapters.py --status

# Audit specific chapters + Active Voices + box-width overflow thresholds
uv run python src/audit_chapters.py --chapters 04 05 06 08 \
  --include-active-voice --max-width 52 --portrait-max-width 46 \
  --out build/audit.json
```

`TOO_SHORT`/`TOO_LONG`-only lines are skipped by default. Add `--include-short` when doing a deeper pass.

## 2. Apply Replayable Overrides

Audited fixes are stored as JSON files in `overrides/` so they can be replayed cleanly on top of any freshly pulled `translations.db`. `src/apply_overrides.py` automatically supports **both** script dialogue overrides (integer IDs) and Active Voice overrides (`"group_id:seq_idx:voice_id"` keys):

**Script override file** (e.g. `overrides/ch06_overrides.json`):
```json
{
  "chapters": ["06"],
  "overrides": {
    "6473": "(They've got <B>nothing</B> to do with this...\n—Agnès included.)"
  }
}
```

**Active Voice override file** (e.g. `overrides/active_voice_overrides.json`):
```json
{
  "table": "active_voice_translations",
  "overrides": {
    "100:0:5001": "Let's move, everyone!"
  }
}
```

Preview and apply overrides with `src/apply_overrides.py` (creates a timestamped `.bak` of `db/translations.db`, validates control tags and JP leaks, updates `en_text`, and sets `status='ok'`):

```bash
# Preview changes without modifying translations.db
uv run python src/apply_overrides.py --dir overrides --dry-run

# Apply all override files in sorted order (script + Active Voices)
uv run python src/apply_overrides.py --dir overrides

# Or apply a single file
uv run python src/apply_overrides.py --overrides overrides/ch06_overrides.json
```

Use `--force` to bypass tag-parity validation for an intentional tag edit, or `--no-backup` to skip creating a `.bak` file.

## 3. Human Verification & Visual Spot-Checks (`inspect_tl.py`)

`src/inspect_tl.py` generates a self-contained 4-column HTML reviewer (**Japanese → Offline Romaji → NISA EN → Our Translation & Human QA**) designed for hands-on review:

```bash
# Review a chapter with existing overrides overlaid, hunting wide lines
uv run python src/inspect_tl.py --chapter 04 --overrides overrides/ --min-width 46 \
  --out build/inspect_ch04.html --open

# Inspect a specific scene, file, speaker, or exact line IDs
uv run python src/inspect_tl.py --scene EV_06_00_02 --out build/inspect_ev06.html --open
uv run python src/inspect_tl.py --file c0000.ing --speaker Feri --untranslated --out build/inspect_feri.html --open
uv run python src/inspect_tl.py --ids 5261 60654 --out build/inspect_ids.html --open

# Inspect Active Voice subtitles
uv run python src/inspect_tl.py --active-voices --out build/inspect_av.html --open
```

> Pass a distinct `--out` path when opening multiple slices in one session so each run doesn't overwrite `build/inspect.html`.

### Built-in Reviewer Features

- **Per-line Verification (`v`)**: Mark lines `✓ Verified`, track completion via the header progress bar, and filter directly to `Unverified`.
- **Preset & Custom Tags**: Tag lines with presets (`Mistranslation`, `Name/Term`, `Honorific`, `Tone/Voice`, `Tag/Format`, `Overflow`, `Context`) or add custom tags (`+ custom tag` input), then filter via the top **Tag Filter Bar** or search `tag:yourtag`.
- **Live Box-Width & Tag Parity**: Real-time visible character width (`44/46 [portrait] · 2L`) and `TAG MISMATCH` badges update as you edit.
- **Quick Editor Actions**: One-click `Wrap` (soft-wraps to 46/52 chars), `Copy NISA`, and `Reset`.
- **Keyboard Shortcuts**: `j`/`k` navigate rows, `v` verify, `m` mark, `n` focus note, `[`/`]` switch scenes, `r` toggle scene reviewed.
- **Export & Import**:
  - **Overrides** → downloads `overrides_<slug>.json` ready for `overrides/` and `src/apply_overrides.py` (automatically formatted for `active_voice_translations` when in `--active-voices` mode).
  - **Review JSON** → downloads `review_marks_<slug>.json` with tags, notes, and ±2 lines of scene context.
  - **Save Session / Import** → backs up or transfers your entire verification, tag, and edit state across browsers or machines.

## 4. Build the Mod

Once overrides are applied and the audit is clean, rebuild and install the `.p3a` archive (see [Corpus Indexing \& Mod Building](ed9_corpus_and_roundtrip.md)):

```bash
uv run python src/build_mod.py --include-active-voice --install
```