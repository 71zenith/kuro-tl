# Corpus Indexing & Mod Roundtrip Guide (*Trails through Daybreak*)

This guide covers indexing the decompiled `.ing` scripts and `.tbl` JSONs into a unified Japanese/English SQLite database, verifying the dialogue opcode format, and running a one-line recompile and `.p3a` pack test in-game before starting translation.

## Prerequisites

Complete the steps in `ed9_extraction_playbook.md` so the following directories are populated:

* `decompiled/jp_script.ing/` and `decompiled/en_script.ing/`
* `decompiled/jp_tbl/` and `decompiled/en_tbl/`

## 1. Dialogue Structure in `.ing` Scripts

Most statements in a decompiled `.ing` file control camera movement, character positioning, animations, and event flags. Text displayed to the player lives in four `system[5,X]` opcodes:

| Opcode | Role | Verified Rows (*Daybreak 1*) | Voiced Rows |
| :--- | :--- | ---: | ---: |
| `system[5,6]` | Character dialogue boxes (`scena`, `cutscene`) | 70,984 | 10,360 |
| `system[5,8]` | Narration and system message boxes (`scena`, `battle`) | 1,064 | 39 |
| `system[5,12]` | Floating NPC speech bubbles (`scena`) | 36 | 0 |
| `system[5,13]` | Cinematic intertitles and banners (`scena`, `cutscene`) | 144 | 1 |

A typical voiced dialogue call looks like this:

```text
system[5,6](0, "<#E_0#M_0#B_0>", 11, 30043, "Yeah, I hear you.");
```

* **`speaker_id`** (first argument): Maps to `t_name.tbl` (`0` = Van, `1` = Agnès, `2` = Feri, `114` = Paulette). Values `65534` and `65535` denote generic NPCs or system/narration boxes.
* **`voice_id`**: Passed inline as `11, <voice_id>` and resolved against `t_voice.tbl`. Unvoiced lines omit the `11, <id>` pair.
* **Control and expression tags**: Inline markup such as `<#E_4#M_4#B_0>` (facial expression: eyes, mouth, brows), `<C2>...<C0>` (text color), `<s40>` (font scale), `<k>` / `<KR>` (advance behavior), and `<R>base</Rreading>` (furigana/ruby). These are stripped into clean text columns for counting and LLM prompting, but must be preserved verbatim when reinjecting translated text into `.ing` scripts.

### Verified Inline Sub-Opcodes

| Sub-Opcode | Meaning | Example |
| :--- | :--- | :--- |
| `10` | Line break (`\n`) | `"First line", 10, "second line"` |
| `11, <id>` | Inline voice clip ID | `11, 30043` |
| `12` | Page break (`\n\n`) | Multi-box continuation |
| `13`, `14`, `15`, `16`, `19`, `20`, `21` | Box and caption display flags | Speaker nameplate/caption visibility |
| `17, <item_id>` | Item name interpolation | `"Obtained ", 17, 1, "."` |
| `18, <expr>` | Variable interpolation | `"Received ", 18, global_work(202), " mira."` |

Two non-dialogue text calls exist outside `system[5,X]`: `chr_set_display_name` (727 temporary nameplate overrides such as `"Dark Blue-Haired Man"`) and `menu_additem` (mostly developer debug menus plus occasional player choices). Both are left untouched by default.

## 2. Build the SQLite Corpus

Run `src/build_db.py` from the repository root to parse all `scena/`, `battle/`, and `cutscene/` `.ing` files alongside `t_name.json`, `t_voice.json`, and `t_active_voice.json`:

```bash
uv run python src/build_db.py
```

Verified output for *Trails through Daybreak*:

* **Script dialogue rows**: 72,228 (**100.0%** JP+EN alignment)
* **Active voice rows**: 1,393 (`t_active_voice.json`)
* **Total dialogue rows**: 73,621 (**1,835,050** JP characters)
* **Voiced lines**: 10,400 script rows + 1,393 active voice rows (**11,793** total; remaining entries in `t_voice.tbl` are combat cries and grunts)

### Generated Outputs

* `db/daybreak.db` — SQLite database with `characters`, `active_voices`, `dialogues`, `dialogue_fts` (full-text search), and `voice_meta` tables.
* `db/daybreak_overview.png` — Four-panel summary chart of line counts, character lengths, top speakers, and voiced coverage.

### Inspecting the Database

Verify speaker mappings with `sqlite3` or browse the full corpus interactively with Datasette or VisiData:

```bash
sqlite3 db/daybreak.db "SELECT char_id, jp_name, en_name FROM characters LIMIT 10;"
uv run datasette db/daybreak.db
```

## 3. Recompile, Pack, and Verify In-Game

Before running any translation pipeline, verify that an edited `.ing` script recompiles cleanly, packs into a `.p3a` archive, and loads through the game's `mods/` directory.

### 1. Edit and Recompile One Line

Copy `c0000.ing` to a scratch directory, modify Van's opening line in `EV_00_00_02`, and recompile it into a clean `mod_root/script_en/scena/` tree:

```bash
mkdir -p build/smoke_test/mod_root/script_en/scena
cp decompiled/en_script.ing/scena/c0000.ing build/smoke_test/c0000.ing

sed -i 's/"Yeah, I hear you."/"[MOD OK] Yeah, I hear you."/' build/smoke_test/c0000.ing

tools/Ingert/target/release/ingert build/smoke_test/c0000.ing \
  -o build/smoke_test/mod_root/script_en/scena/c0000.dat

ls -lh extracted/en/script_en/scena/c0000.dat build/smoke_test/mod_root/script_en/scena/c0000.dat
```

A modest size reduction (roughly 5.9 MiB to 5.1 MiB for `c0000.dat`) is expected; `ingert` strips redundant padding when reassembling bytecode.

### 2. Pack into a `.p3a` Mod Archive

Keep only `script_en/` inside `build/smoke_test/mod_root/` so the internal archive path matches `script_en/scena/c0000.dat` without bundling `.ing` source files.

```bash
uv run python tools/kuro_dlc_tool/p3a_archive.py \
  -o -c lz4 \
  -a 99_dev_hotfix.p3a \
  "$PWD/build/smoke_test/mod_root"

mv tools/kuro_dlc_tool/99_dev_hotfix.p3a build/smoke_test/99_dev_hotfix.p3a
ls -lh build/smoke_test/99_dev_hotfix.p3a
```

> **Note:** `p3a_archive.py` writes output files into `tools/kuro_dlc_tool/` and converts any `/` in `-a` to `_`. Always pass a bare filename to `-a` and move the resulting `.p3a` file afterward.

### 3. Load and Verify in Steam

PH3 loads `.p3a` archives from the game's `mods/` directory in lexicographical order, overriding base archives.

```bash
STEAM_DIR="$HOME/.local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak"
mkdir -p "$STEAM_DIR/mods"
cp build/smoke_test/99_dev_hotfix.p3a "$STEAM_DIR/mods/"
```

Launch *Trails through Daybreak*, start a **New Game**, and confirm Van's first spoken line in Montmart Bistro displays `[MOD OK] Yeah, I hear you.`. Remove `99_dev_hotfix.p3a` from `mods/` when finished testing.

## 4. Repository Hygiene (Git)

Do not commit copyrighted game archives, extracted scripts, compiled `.p3a` files, or SQLite databases containing game text. Track only project configuration, source code, and documentation:

| Commit to Git | Keep in `.gitignore` |
| :--- | :--- |
| `flake.nix`, `flake.lock`, `.envrc` | `raw/`, `extracted/`, `decompiled/` |
| `pyproject.toml`, `uv.lock`, `.gitignore` | `db/`, `build/` |
| `src/` (e.g., `src/build_db.py`) | `tools/` (cloned third-party repositories) |
| `docs/` (guides and workflow specs) | `.venv/`, `.direnv/`, `__pycache__/` |
