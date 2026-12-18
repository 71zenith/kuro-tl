# QA & Overrides

Translation style guidelines, chapter auditing (`src/audit_chapters.py`), replayable overrides (`src/apply_overrides.py`), and HTML spot-checking (`src/inspect_tl.py`).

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
4. **Expressive vs. Plain Romaji**: Keep expressive laughs and fillers (`fufu...`, `ehehe`, `ufufu`, `muu...`), but translate plain affirmatives and interjections (`Hai!`, `Ouh`, `Ooh`, `Hooh`, `Uun`, `Aaan`) into natural English.
5. **Control Tags**: Preserve only the exact Falcom tags present in `jp_raw`:
   - Box/advance: `<K>`, `<KL>`, `<KR>`, `<k>`
   - Formatting: `<C0>`–`<C8>` (never `</C\d+>`), `<B>`/`</B>`, `<S2>`–`<S6>`
   - Timing/expressions: `<w...>`, `<W...>`, `<E0>`–`<E5>`, `<#E_...#M_...#B_...>`
   - Interpolations: `{item:...}`, `{global_work(...)}`
   - Strip ruby tags `<R>base</Rreading>` without echoing `[reading]`.

## 1. Pull & Audit a Chapter

Pull the latest `translations.db` from Google Drive and export actionable issues (missing lines, tag mismatches, glossary errors, JP leaks, and silent terminology/romaji checks):

```bash
rclone copyto gdrive:kuro-tl/translations.db db/translations.db

uv run python src/audit_chapters.py --chapters 06 --out audit.json
```

`TOO_SHORT`-only lines are skipped by default. Include them when doing a deeper pass:

```bash
uv run python src/audit_chapters.py --chapters 06 --include-short --out audit_short.json
```

## 2. Apply Replayable Overrides

Audited fixes are stored as JSON files in `overrides/` so they can be replayed cleanly on top of any freshly pulled `translations.db`. Each file maps dialogue IDs to verified English text:

```json
{
  "chapters": ["06"],
  "overrides": {
    "6473": "(They've got <B>nothing</B> to do with this...\n—Agnès included.)"
  }
}
```

Preview and apply overrides with `src/apply_overrides.py` (automatically creates a timestamped `.bak` of `db/translations.db`, validates control tags, updates `en_text`, and sets `status='ok'`):

```bash
# Preview changes without modifying translations.db
uv run python src/apply_overrides.py --dir overrides --dry-run

# Apply all override files in sorted order
uv run python src/apply_overrides.py --dir overrides

# Re-run the audit to confirm 0 actionable issues
uv run python src/audit_chapters.py --chapters 06 --out audit_after.json
```

You can also pass individual override files instead of `--dir overrides`.

## 3. Visual Spot-Checks

Generate a side-by-side HTML viewer (Japanese, offline Romaji, reference EN, and retranslated EN) for reading key scenes or marking lines for review:

```bash
uv run python src/inspect_tl.py --chapter 06
uv run python src/inspect_tl.py --scene EV_06_00_02
```

Edits exported from the viewer can be saved directly into `overrides/` and applied with `src/apply_overrides.py`.

## 4. Build the Mod

Once overrides are applied and the audit is clean, rebuild and install the `.p3a` archive (see [Corpus Indexing \& Mod Building](https://www.google.com/search?q=ed9_corpus_and_roundtrip.md)):

```bash
uv run python src/build_mod.py --install
```