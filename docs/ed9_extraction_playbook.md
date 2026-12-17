# Script & Table Extraction Guide (Falcom ED9 / PH3 PC Releases)

This document covers unpacking `.p3a` archives, decompiling `.dat` scenario scripts, and converting `.tbl` data tables to JSON for NISA/PH3 PC releases built on Falcom's ED9 engine. Commands were verified on *The Legend of Heroes: Trails through Daybreak* (`Kuro1`) and apply to *Daybreak II* (`Kuro2`), *Trails beyond the Horizon* (`Kai`), and *Ys X: Nordics* (`Ys_X`).

## Requirements

* Python 3.12+ and [uv](https://docs.astral.sh/uv/)
* Rust (`rustc` and `cargo`)
* Git, `jq`, and SQLite

If you are using Nix, enter the repository shell and sync the Python environment:

```bash
nix develop
uv sync
```

Otherwise, install the tools above through your system package manager and run `uv sync` in the repository root. Dependencies are declared in `pyproject.toml` (including `lz4`, `zstandard`, and `xxhash` for `.p3a` extraction).

> **Note:** Always run Python scripts with `uv run python` (or activate `.venv/bin/activate`). Calling `python3` directly bypasses `.venv/` and will fail on missing dependencies.

## Directory Structure

Keep original game archives separate from extracted and decompiled files:

```text
kuro-tl/
├── flake.nix          # Development shell definition
├── pyproject.toml     # Python dependencies (managed by uv)
├── tools/             # External repositories (kuro_dlc_tool, KuroTools, Ingert)
├── raw/               # Untouched copies of script.p3a and script_en.p3a
├── extracted/         # Unpacked .dat and .tbl files (jp/ and en/)
├── decompiled/        # Decompiled .ing scripts and .json tables
├── build/             # Recompiled .dat files and packed .p3a archives
└── db/                # SQLite database and corpus overview outputs
```

Create the working directories:

```bash
mkdir -p tools raw extracted decompiled/jp_tbl decompiled/en_tbl build db
```

## 1. Install Extraction Tools

| Tool | Source | Purpose |
| :--- | :--- | :--- |
| `kuro_dlc_tool` | [eArmada8/kuro_dlc_tool](https://github.com/eArmada8/kuro_dlc_tool) | Unpacks and packs `.p3a` archives (`p3a_extract.py`, `p3a_archive.py`) without needing the Windows `p3a_tool.exe`. |
| `KuroTools` | [nnguyen259/KuroTools](https://github.com/nnguyen259/KuroTools) | Converts `.tbl` files to JSON (`tbl2json.py`). Clone `master` directly; the binary under Releases is outdated. |
| `Ingert` | [Aureole-Suite/Ingert](https://github.com/Aureole-Suite/Ingert) | Decompiles ED9 `.dat` scripts to `.ing` and recompiles `.ing` back to `.dat`. |

Clone all three repositories and build `Ingert`:

```bash
cd tools
git clone https://github.com/eArmada8/kuro_dlc_tool.git
git clone https://github.com/nnguyen259/KuroTools.git
git clone https://github.com/Aureole-Suite/Ingert.git

cd Ingert
RUSTC_BOOTSTRAP=1 cargo build --release
cd ../..
```

`Ingert` enables `#![feature(never_type)]`, which stable `rustc` rejects by default. Setting `RUSTC_BOOTSTRAP=1` allows the build to complete on a standard stable toolchain.

### Patch `KuroTools/tbl2json.py` Performance Bug

`tbl2json.py` contains an $O(N^2)$ loop when formatting trailing bytes (`remaining.hex()` is recomputed on every byte), which causes large tables like `t_voice.tbl` to hang. Replace that expression with `remaining.hex(" ")` before converting tables:

```bash
uv run python - << 'EOF'
import re

p = "tools/KuroTools/tbl2json.py"
s = open(p).read()
new, n = re.subn(
    r'" "\s*\.join\(\s*remaining\.hex\(\)\[j:j\s*\+\s*2\]\s+for\s+j\s+in\s+range\(0,\s*len\(remaining\.hex\(\)\),\s*2\)\s*\)',
    'remaining.hex(" ")',
    s,
)
assert n == 1, f"Expected 1 match, got {n}"
open(p, "w").write(new)
EOF
```

## 2. Unpack `.p3a` Archives

Copy the Japanese and English script archives from your Steam installation into `raw/`:

```bash
STEAM_DIR="$HOME/.local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak"
cp "$STEAM_DIR/script.p3a" raw/
cp "$STEAM_DIR/script_en.p3a" raw/
```

Extract both archives using absolute paths:

```bash
uv run python tools/kuro_dlc_tool/p3a_extract.py "$PWD/raw/script.p3a" -f "$PWD/extracted/jp" -o
uv run python tools/kuro_dlc_tool/p3a_extract.py "$PWD/raw/script_en.p3a" -f "$PWD/extracted/en" -o
```

> **Note:** `p3a_extract.py` changes its working directory to its own script folder before checking whether the input archive exists. Relative paths will fail silently; always pass `$PWD/...`.

## 3. Decompile `.dat` Scripts

Copy the extracted script directories into `decompiled/` so `extracted/` stays intact, then run `ingert` (available on `PATH` inside `nix develop`, or at `tools/Ingert/target/release/ingert`):

```bash
cp -r extracted/jp/script decompiled/jp_script
cp -r extracted/en/script_en decompiled/en_script

tools/Ingert/target/release/ingert decompiled/jp_script
tools/Ingert/target/release/ingert decompiled/en_script
```

`ingert` writes decompiled `.ing` files into sibling `*.ing` directories: `decompiled/jp_script.ing/` and `decompiled/en_script.ing/`.

Two log messages are normal and can be ignored:

* `INFO ... tail call to missing function ...` in `ani/*.dat` (combat animation scripts).
* `WARN ... ani/mon9996_c00.dat: This file is known to be broken` (a single malformed monster animation file in *Daybreak 1* with no dialogue).

Relevant output folders:

* `scena/` — main story events, Connect Events, 4SPG quests, and town NPC dialogue.
* `battle/` and `cutscene/` — scripted battle events (`btl_ev_*.dat`) and cutscenes (`ev_*.dat`).

## 4. Convert `.tbl` Files to JSON

`tbl2json.py` resolves `./schemas/` relative to the current working directory and writes `<name>.json` into that same directory. Run it from inside `tools/KuroTools/` with `-g <Game>` (`Kuro1`, `Kuro2`, `Kai`, or `Ys_X`) to avoid schema collisions and raw hex fallback:

```bash
REPO_ROOT="$PWD"
pushd tools/KuroTools > /dev/null

for tbl in t_active_voice t_voice t_name t_place t_item t_skill t_hollowcore t_status; do
  uv run python tbl2json.py -g Kuro1 "$REPO_ROOT/extracted/jp/table/$tbl.tbl"
  mv "$tbl.json" "$REPO_ROOT/decompiled/jp_tbl/"
  uv run python tbl2json.py -g Kuro1 "$REPO_ROOT/extracted/en/table_en/$tbl.tbl"
  mv "$tbl.json" "$REPO_ROOT/decompiled/en_tbl/"
done

popd > /dev/null
```

### Extracted Tables (*Daybreak 1*)

| Table | Contents |
| :--- | :--- |
| `t_active_voice.tbl` | Field and combat pop-up voiced subtitles (1,407 entries) |
| `t_voice.tbl` | Voice clip IDs and metadata (16,321 entries) |
| `t_name.tbl`, `t_place.tbl` | Character names/IDs and location names (glossary reference) |
| `t_item.tbl`, `t_skill.tbl`, `t_hollowcore.tbl`, `t_status.tbl` | Items, Arts, Crafts, Hollow Cores, and enemy names (glossary reference) |

## 5. Sanity Check

Verify that both `.ing` trees and `.json` tables were generated cleanly before building the corpus database:

```bash
echo "JP .ing files: $(find decompiled/jp_script.ing/scena -name '*.ing' | wc -l)"
echo "EN .ing files: $(find decompiled/en_script.ing/scena -name '*.ing' | wc -l)"
grep -n -m 3 'system\[5,6\]' decompiled/en_script.ing/scena/c0000.ing
head -n 35 decompiled/en_tbl/t_active_voice.json
```

Expected counts for *Daybreak 1*: **185** JP and **183** EN `.ing` files under `scena/`, with structured JSON fields (not raw hex blocks) in `decompiled/en_tbl/t_active_voice.json`.