# Script & Table Extraction

Unpacking `.p3a` archives, decompiling `.dat` scenario scripts, and converting `.tbl` data tables to JSON for Falcom ED9 / PH3 PC releases (*Trails through Daybreak*, *Daybreak II*, *Trails beyond the Horizon*, *Ys X: Nordics*).

## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Rust (`rustc` and `cargo`)
- Git, `jq`, and SQLite

Sync the Python environment from the repository root:

```bash
uv sync
```

*(If using Nix, enter the shell with `nix develop` before running `uv sync`.)*

Run all Python commands in this guide with `uv run python` so they use the project virtual environment.

## 1. Install External Tools

| Tool | Repository | Role |
| :--- | :--- | :--- |
| `kuro_dlc_tool` | [eArmada8/kuro_dlc_tool](https://github.com/eArmada8/kuro_dlc_tool) | Unpacks and packs `.p3a` archives |
| `KuroTools` | [nnguyen259/KuroTools](https://github.com/nnguyen259/KuroTools) | Converts `.tbl` files to/from JSON (clone `master`; the release binary is outdated) |
| `Ingert` | [Aureole-Suite/Ingert](https://github.com/Aureole-Suite/Ingert) | Decompiles `.dat` scripts to `.ing` and recompiles `.ing` to `.dat` |

Create the working directories, clone the repositories, and build `Ingert`:

```bash
mkdir -p tools raw extracted decompiled/jp_tbl decompiled/en_tbl build db overrides glossary

cd tools
git clone https://github.com/eArmada8/kuro_dlc_tool.git
git clone https://github.com/nnguyen259/KuroTools.git
git clone https://github.com/Aureole-Suite/Ingert.git

cd Ingert
RUSTC_BOOTSTRAP=1 cargo build --release
cd ../..
```

`Ingert` uses `#![feature(never_type)]`, so `RUSTC_BOOTSTRAP=1` is needed to build it on a stable Rust toolchain.

### Patch `KuroTools/tbl2json.py`

`tbl2json.py` has an $O(N^2)$ loop when formatting trailing bytes that causes large tables like `t_voice.tbl` to hang. Patch it to use `remaining.hex(" ")`:

```bash
uv run python -c '
import re
p = "tools/KuroTools/tbl2json.py"
s = open(p).read()
new, n = re.subn(
    r"\" \"\s*\.join\(\s*remaining\.hex\(\)\[j:j\s*\+\s*2\]\s+for\s+j\s+in\s+range\(0,\s*len\(remaining\.hex\(\)\),\s*2\)\s*\)",
    "remaining.hex(\" \")",
    s,
)
assert n == 1, f"Expected 1 match, got {n}"
open(p, "w").write(new)
print("Patched tbl2json.py successfully.")
'
```

## 2. Unpack `.p3a` Archives

Copy `script.p3a` and `script_en.p3a` from your Steam installation into `raw/` and extract them:

```bash
STEAM_DIR="$HOME/.local/share/Steam/steamapps/common/The Legend of Heroes Trails through Daybreak"
cp "$STEAM_DIR/script.p3a" "$STEAM_DIR/script_en.p3a" raw/

uv run python tools/kuro_dlc_tool/p3a_extract.py "$PWD/raw/script.p3a" -f "$PWD/extracted/jp" -o
uv run python tools/kuro_dlc_tool/p3a_extract.py "$PWD/raw/script_en.p3a" -f "$PWD/extracted/en" -o
```

> `p3a_extract.py` changes its working directory to its own folder before opening the input file, so always pass absolute paths (`$PWD/...`).

## 3. Decompile `.dat` Scripts

Copy the extracted script folders into `decompiled/` to keep `extracted/` untouched, then decompile both trees:

```bash
cp -r extracted/jp/script decompiled/jp_script
cp -r extracted/en/script_en decompiled/en_script

tools/Ingert/target/release/ingert decompiled/jp_script
tools/Ingert/target/release/ingert decompiled/en_script
```

This outputs `.ing` files into `decompiled/jp_script.ing/` and `decompiled/en_script.ing/`.

You can ignore these harmless `ingert` messages during decompilation:
- `INFO ... tail call to missing function ...` in `ani/*.dat`
- `WARN ... ani/mon9996_c00.dat: This file is known to be broken` (a malformed animation script in *Daybreak 1* with no dialogue)

## 4. Convert `.tbl` Files to JSON

`tbl2json.py` resolves `./schemas/` relative to the current directory and writes output files alongside itself, so run it from inside `tools/KuroTools/` with `-g <Game>` (`Kuro1`, `Kuro2`, `Kai`, or `Ys_X`):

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

| Table | Contents |
| :--- | :--- |
| `t_active_voice.tbl` | Field and combat pop-up voiced subtitles |
| `t_voice.tbl` | Voice clip IDs and metadata |
| `t_name.tbl`, `t_place.tbl` | Character and location names |
| `t_item.tbl`, `t_skill.tbl`, `t_hollowcore.tbl`, `t_status.tbl` | Items, Arts/Crafts, Holo Cores, and enemy names |

## 5. Verify Extraction

```bash
echo "JP .ing: $(find decompiled/jp_script.ing/scena -name '*.ing' | wc -l)"
echo "EN .ing: $(find decompiled/en_script.ing/scena -name '*.ing' | wc -l)"
grep -n -m 3 'system\[5,6\]' decompiled/en_script.ing/scena/c0000.ing
head -n 30 decompiled/en_tbl/t_active_voice.json
```

For *Daybreak 1*, expect 185 JP and 183 EN `.ing` files under `scena/` and structured JSON fields (not raw hex blocks) in `t_active_voice.json`.

## Next Step

Continue to [Corpus Indexing \& Mod Building](ed9_corpus_and_roundtrip.md).