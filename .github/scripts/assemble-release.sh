#!/usr/bin/env bash
# Join the separately prepared webapp shell, the project entry files and the
# python toolkit (all already placed in one release folder) and pack that
# folder as the final 7z archive.
#
# The release root is prepared beforehand:
#   - the shell 7z extracted at the root (Windows/Linux files at the root,
#     macOS keeps Alasio.app);
#   - the project entry files extracted next to it (gui.py and
#     config/deploy.template.yaml, the only repository files the runtime reads);
#   - toolkit/ assembled by toolkit-assemble.sh.
# This script validates that layout, aligns the installed app.asar with the
# wheel's bundled one, cleans the release root with the release cleanup module
# (tests, docs, caches, extra electron files), packs the release folder (its
# name is the top-level directory inside the archive), extracts the archive
# into a clean directory and verifies the round-trip.
#
# Run with (from the repository root):
#   bash .github/scripts/assemble-release.sh \
#     --release work/release-linux-x64/Alasio \
#     --output work/alasio-linux-x64.7z \
#     --extract work/final-linux-x64
set -euo pipefail

SCRIPT_TAG=release
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

USAGE="usage: bash .github/scripts/assemble-release.sh --release <release root> --output <release.7z> --extract <dir>"

release=""
output=""
extract=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --release) release="${2:?--release needs a value}"; shift 2 ;;
    --output) output="${2:?--output needs a value}"; shift 2 ;;
    --extract) extract="${2:?--extract needs a value}"; shift 2 ;;
    -h | --help) printf '%s\n' "$USAGE"; exit 0 ;;
    *) die "unknown argument: $1 ($USAGE)" ;;
  esac
done

[ -n "$release" ] || die "missing --release ($USAGE)"
[ -n "$output" ] || die "missing --output ($USAGE)"
[ -n "$extract" ] || die "missing --extract ($USAGE)"
[ -d "$release" ] || die "release root is missing: $release"
release="$(cd "$release" && pwd)"
top="$(basename "$release")"
platform="$(host_platform)"

release_parent="$(dirname "$release")"
mkdir -p "$(dirname "$output")"
output="$(cd "$(dirname "$output")" && pwd)/$(basename "$output")"
case "$extract" in
  / | .) die "refusing to use '$extract' as the extract directory" ;;
esac
mkdir -p "$extract"
extract="$(cd "$extract" && pwd)"

say "platform=$platform release=$release"
say "archive top-level directory: $top/"

# Entry file and toolkit guards: the final tree must carry gui.py and
# config/deploy.template.yaml and must not carry the repository alasio/ package
# (it would shadow the wheel in toolkit), the ExampleMod demo (not part of the
# distribution) nor a deploy.yaml (the first-run setup generates it).
[ -f "$release/gui.py" ] || die "release root has no gui.py (project entry file missing): $release"
[ -f "$release/config/deploy.template.yaml" ] || die "release root has no config/deploy.template.yaml: $release"
[ ! -d "$release/alasio" ] || die "release root must not contain the repository alasio/ package: $release"
# MSYS2 bash appends .exe to a bare path: `[ -e "$release/alasio" ]` resolves
# to the shell's Alasio.exe on the case-insensitive Windows filesystem, so the
# package marker is checked too.
[ ! -e "$release/alasio/__init__.py" ] ||
  die "release root must not contain the repository alasio/ package: $release"
[ ! -e "$release/ExampleMod" ] || die "release root must not contain ExampleMod: $release"
[ ! -e "$release/config/deploy.yaml" ] || die "release root must not contain config/deploy.yaml: $release"

verify_shell_layout "$release"
verify_toolkit "$release/toolkit"

# The installed app.asar comes from electron-builder while the bundled one is
# packed from the same webapp/dist by the wheel builder: the two writers do not
# guarantee identical bytes. Align the installed copy with the bundled one so a
# fresh install starts with pending == false and does not relaunch once for
# nothing; the smoke driver verifies the invariant.
asar="$(shell_asar "$release")"
bundled_asar="$(bundled_asar_path "$release/toolkit")"
[ -f "$bundled_asar" ] || die "the wheel carries no bundled app.asar: $bundled_asar"
cp "$bundled_asar" "$asar"
say "installed app.asar aligned with the bundled one: sha256=$(sha256_of "$asar")"

# Remove test suites, docs, caches and extra electron files before packing.
# This is the last step that touches the release root: nothing runs the
# toolkit interpreter afterwards (its probe sets PYTHONDONTWRITEBYTECODE), so
# no __pycache__ lands in the archive.
release_cleanup "$release"

find_seven_zip
say "7-Zip command: $SEVENZIP"
rm -f "$output"
pack_entry "$release_parent" "$top" "$output"

rm -rf "$extract"
mkdir -p "$extract"
extract_7z "$output" "$extract"

extracted_root="$extract/$top"
[ -d "$extracted_root" ] || die "the archive has no top-level directory $top/: $(ls -A "$extract")"
verify_shell_layout "$extracted_root"
verify_toolkit "$extracted_root/toolkit"
[ ! -e "$extracted_root/ExampleMod" ] || die "the extracted release contains ExampleMod: $extracted_root"
[ "$(sha256_of "$asar")" = "$(sha256_of "$(shell_asar "$extracted_root")")" ] ||
  die "installed app.asar content changed in the 7z round-trip"

before_files="$(count_entries "$release" f)"
after_files="$(count_entries "$extracted_root" f)"
[ "$before_files" = "$after_files" ] ||
  die "file count changed in the 7z round-trip: $before_files -> $after_files"
if [ "$platform" != windows ]; then
  before_links="$(count_entries "$release" l)"
  after_links="$(count_entries "$extracted_root" l)"
  [ "$before_links" = "$after_links" ] ||
    die "symlink count changed in the 7z round-trip: $before_links -> $after_links"
fi

say "OK: $output ($(file_size "$output") bytes)"
say "extracted release root: $extracted_root"
