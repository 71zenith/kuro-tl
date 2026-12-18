# Corpus Indexing & Mod Building

Indexing decompiled `.ing` scripts and `.tbl` JSONs into SQLite, understanding ED9 dialogue opcodes, and compiling/packing `.p3a` mods.

Complete [Script \& Table Extraction](https://www.google.com/search?q=ed9_extraction_playbook.md) first so `decompiled/jp_script.ing/`, `decompiled/en_script.ing/`, `decompiled/jp_tbl/`, and `decompiled/en_tbl/` are populated.

## 1. ED9 Dialogue Format

Player-facing dialogue in `.ing` files lives in four `system[5,X]` opcodes:

| Opcode | Role |
| :--- | :--- |
| `system[5,6]` | Character dialogue boxes (`scena`, `cutscene`) |
| `system[5,8]` | Narration and system message boxes (`scena`, `battle`) |
| `system[5,12]` | Floating NPC speech bubbles (`scena`) |
| `system[5,13]` | Cinematic intertitles and banners (`scena`, `cutscene`) |

Example voiced call:

```text
system[5,6](0, "<#E_0#M_0#B_0>", 11, 30043, "Yeah, I hear you.");
```

- **First argument (`speaker_id`)**: Maps to `t_name.tbl` (`0` = Van, `1` = Agnès, etc.; `65534` and `65535` are generic NPCs or narration).
- **Inline sub-opcodes**:

| Sub-Opcode | Meaning |
| :--- | :--- |
| `10` | Line break (`\n`) |
| `11, <id>` | Voice clip ID (`t_voice.tbl`) |
| `12` | Page break (`\n\n`) |
| `13`–`16`, `19`–`21` | Box and caption display flags |
| `17, <item_id>` | Item name interpolation |
| `18, <expr>` | Variable interpolation (e.g., `global_work(...)`) |

- **Control tags**: Inline markup such as `<#E_4#M_4#B_0>` (expressions), `<C0>`–`<C8>` (color), `<B>`/`</B>` (bold), `<S2>`–`<S6>` (scale), `<w...>`/`<W...>` (waits), `<E0>`–`<E5>` (emotes), and `<K>`/`<KL>`/`<KR>`/`<k>` (box positioning/advance) must be preserved verbatim when reinjecting text. Japanese ruby tags (`<R>base</Rreading>`) are stripped in English output.

`chr_set_display_name` (temporary nameplate overrides) and `menu_additem` (debug menus and occasional choices) are left untouched.

## 2. Build the SQLite Corpus

```bash
uv run python src/build_db.py
```

This creates:
- `db/daybreak.db` — Aligned JP/EN corpus (`characters`, `active_voices`, `dialogues`, `dialogue_fts`, `voice_meta`).
- `db/daybreak_overview.png` — Corpus summary chart.

Quick check with `sqlite3` or Datasette:

```bash
sqlite3 db/daybreak.db "SELECT char_id, jp_name, en_name FROM characters LIMIT 10;"
uv run datasette db/daybreak.db
```

Build the terminology glossary and cast sheet from the corpus:

```bash
uv run python src/build_glossary.py
uv run python src/build_cast_sheet.py
```

## 3. Build and Install the `.p3a` Mod

`src/build_mod.py` handles injection, incremental `ingert` recompilation (skipping unchanged `.ing` files via hash cache), `.p3a` packing, and installation into Steam's `mods/` directory:

```bash
# Build 99_kuro_retranslation.p3a and install to Steam mods/
uv run python src/build_mod.py --install

# Also patch and bundle table_en/t_active_voice.tbl
uv run python src/build_mod.py --include-active-voice --install

# Embed [#ID] tags in dialogue boxes for in-game QA
uv run python src/build_mod.py --debug-ids --install
```

Run `uv run python src/build_mod.py --help` for custom paths (`--steam-dir`, `--tl-db`, `--p3a-name`, `--wrap-width`, `--force-recompile`).

PH3 loads `.p3a` archives from `<Steam>/The Legend of Heroes Trails through Daybreak/mods/` in lexicographical order, overriding base game archives.

### Manual Smoke Test (Optional)

To verify your `ingert` and `p3a_archive.py` setup before translating, edit a single line in `c0000.ing`, recompile, and pack it:

```bash
mkdir -p build/smoke_test/mod_root/script_en/scena
cp decompiled/en_script.ing/scena/c0000.ing build/smoke_test/c0000.ing
sed -i 's/"Yeah, I hear you."/"[MOD OK] Yeah, I hear you."/' build/smoke_test/c0000.ing

tools/Ingert/target/release/ingert build/smoke_test/c0000.ing \
  -o build/smoke_test/mod_root/script_en/scena/c0000.dat

uv run python tools/kuro_dlc_tool/p3a_archive.py -o -c lz4 \
  -a 99_dev_hotfix.p3a "$PWD/build/smoke_test/mod_root"
mv tools/kuro_dlc_tool/99_dev_hotfix.p3a build/smoke_test/
```

> `p3a_archive.py` writes into `tools/kuro_dlc_tool/` and replaces `/` in `-a` with `_`, so pass a bare filename and move it afterward.

Copy `build/smoke_test/99_dev_hotfix.p3a` into your game's `mods/` folder, start a New Game, and verify Van's opening line in Montmart Bistro displays `[MOD OK]`. Remove the test archive when done.

## Next Steps

- [Translation Pipeline](https://www.google.com/search?q=translation_pipeline.md) — Running the Colab vLLM translator.
- [QA \& Overrides](https://www.google.com/search?q=qa_and_overrides.md) — Auditing chapters and applying overrides.