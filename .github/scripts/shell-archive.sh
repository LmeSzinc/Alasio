#!/usr/bin/env bash
# Pack the loose electron-builder shell (the "webapp" side) into the 7z
# archive and verify the archive round-trip.
#
# Steps:
#   1. locate the electron-builder `dir` output of this platform/arch;
#   2. move it into a staging root whose entries are the release-root layout
#      (Windows/Linux files at the root, macOS keeps Alasio.app);
#   3. verify the layout and the packaged app.asar CSP;
#   4. compress the staging root with 7-Zip (-snl on POSIX keeps symlinks);
#   5. extract the archive into a clean directory and verify that the layout,
#      executable bits and symlink links survived the round-trip.
#
# Run with (from the repository root):
#   bash .github/scripts/shell-archive.sh --arch x64 \
#     --output work/webapp-shell-linux-x64.7z \
#     --extract work/release-linux-x64/Alasio
set -euo pipefail

SCRIPT_TAG=shell
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

REPO_ROOT="$(ci_repo_root "$0")"
WEBAPP_ROOT="$REPO_ROOT/webapp"
USAGE="usage: bash .github/scripts/shell-archive.sh --arch <x64|arm64> --output <archive.7z> [--extract <dir>] [--release-dir <dir>]"

arch=""
output=""
extract=""
release_dir="$WEBAPP_ROOT/release"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --arch) arch="${2:?--arch needs a value}"; shift 2 ;;
    --output) output="${2:?--output needs a value}"; shift 2 ;;
    --extract) extract="${2:?--extract needs a value}"; shift 2 ;;
    --release-dir) release_dir="${2:?--release-dir needs a value}"; shift 2 ;;
    -h | --help) printf '%s\n' "$USAGE"; exit 0 ;;
    *) die "unknown argument: $1 ($USAGE)" ;;
  esac
done

platform="$(host_platform)"
arch="${arch:-$(host_arch)}"
case "$arch" in x64 | arm64) ;; *) die "unsupported --arch: $arch ($USAGE)" ;; esac
[ -n "$output" ] || die "missing --output ($USAGE)"

abs_path() {
  local target="$1" dir base
  dir="$(dirname "$target")"
  base="$(basename "$target")"
  mkdir -p "$dir"
  printf '%s/%s\n' "$(cd "$dir" && pwd)" "$base"
}

output="$(abs_path "$output")"
if [ -n "$extract" ]; then
  case "$extract" in
    / | .) die "refusing to use '$extract' as the extract directory" ;;
  esac
  extract="$(abs_path "$extract")"
fi
[ -d "$release_dir" ] || die "electron-builder output directory is missing: $release_dir"
release_dir="$(cd "$release_dir" && pwd)"

say "platform=$platform arch=$arch"
say "release dir: $release_dir"

# Locate the single electron-builder output of this platform.
find_builder_output() {
  local platform="$1" arch="$2" release="$3"
  local -a matches=() narrowed=()
  local d

  if [ "$platform" = macos ]; then
    while IFS= read -r d; do
      [ -f "$d/Contents/Resources/app.asar" ] && matches+=("$d")
    done < <(find "$release" -maxdepth 2 -type d -name "Alasio.app" | LC_ALL=C sort)
  elif [ "$platform" = windows ]; then
    for d in "$release"/*/; do
      d="${d%/}"
      if [ -f "$d/Alasio.exe" ] && [ -f "$d/resources/app.asar" ]; then matches+=("$d"); fi
    done
  else
    for d in "$release"/*/; do
      d="${d%/}"
      if [ -f "$d/Alasio" ] && [ -f "$d/resources/app.asar" ]; then matches+=("$d"); fi
    done
  fi

  if [ "${#matches[@]}" -eq 0 ]; then
    die "no $platform $arch electron-builder output under $release (found: $(ls -A "$release" 2>/dev/null | tr '\n' ' '))"
  fi
  if [ "${#matches[@]}" -gt 1 ]; then
    for d in "${matches[@]}"; do
      case "$d" in
        *arm64*) [ "$arch" = arm64 ] && narrowed+=("$d") ;;
        *) [ "$arch" = x64 ] && narrowed+=("$d") ;;
      esac
    done
    if [ "${#narrowed[@]}" -gt 0 ]; then matches=("${narrowed[@]}"); fi
  fi
  if [ "${#matches[@]}" -ne 1 ]; then
    die "expected exactly one $platform $arch electron-builder output, found ${#matches[@]}: ${matches[*]}"
  fi
  printf '%s\n' "${matches[0]}"
}

work_dir="$(mktemp -d "${TMPDIR:-/tmp}/alasio-shell-work.XXXXXX")"
cleanup() { rm -rf "$work_dir"; }
trap cleanup EXIT
stage="$work_dir/stage"
mkdir -p "$stage"

builder_output="$(find_builder_output "$platform" "$arch" "$release_dir")"
say "electron-builder output: $builder_output"

if [ "$platform" = macos ]; then
  mv "$builder_output" "$stage/Alasio.app"
else
  # The unpacked directory name (win-unpacked / linux-arm64-unpacked ...)
  # must not become an archive top-level directory: the archive entries are
  # the relative paths of the release root itself.
  (
    shopt -s dotglob nullglob
    for entry in "$builder_output"/*; do mv "$entry" "$stage/"; done
  )
  rmdir "$builder_output"
fi

verify_shell_layout "$stage"
stage_asar="$(shell_asar "$stage")"
verify_asar_csp "$stage_asar" "$WEBAPP_ROOT"
say "installed app.asar sha256=$(sha256_of "$stage_asar")"

find_seven_zip
say "7-Zip command: $SEVENZIP"
rm -f "$output"
pack_dir_contents "$stage" "$output"

extracted="${extract:-$work_dir/extracted}"
if [ -n "$extract" ]; then
  rm -rf "$extracted"
fi
mkdir -p "$extracted"
extract_7z "$output" "$extracted"

verify_shell_layout "$extracted"
extracted_asar="$(shell_asar "$extracted")"
verify_asar_csp "$extracted_asar" "$WEBAPP_ROOT"
[ "$(sha256_of "$stage_asar")" = "$(sha256_of "$extracted_asar")" ] ||
  die "installed app.asar content changed in the 7z round-trip: $extracted_asar"
if [ "$platform" != windows ]; then
  before="$(count_entries "$stage" l)"
  after="$(count_entries "$extracted" l)"
  [ "$before" = "$after" ] || die "symlink count changed in the 7z round-trip: $before -> $after"
fi

say "OK: $output ($(file_size "$output") bytes)"
say "extracted shell root: $extracted"
