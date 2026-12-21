#!/usr/bin/env bash
# Shared helpers for the release CI scripts (shell archive, python toolkit,
# final assembly). Written for bash 3.2: the macOS runner uses /bin/bash 3.2,
# the Linux runners bash 5 and the Windows runners Git Bash.
#
# The release-root layout is a contract between the webapp shell, the python
# toolkit and the smoke driver; it is declared once here.

# Resolve the repository root from a script stored in <repo>/.github/scripts.
# Args:
#     $1: path of the calling script ($0)
# Returns:
#     str: absolute repository root
ci_repo_root() {
  local dir
  dir="$(cd "$(dirname "$1")" && pwd)"
  (cd "$dir/../.." && pwd)
}

say() {
  printf '[%s] %s\n' "${SCRIPT_TAG:-ci}" "$*"
}

die() {
  printf '[%s] FAILED: %s\n' "${SCRIPT_TAG:-ci}" "$*" >&2
  exit 1
}

# Host platform name: windows | linux | macos
host_platform() {
  case "$(uname -s)" in
    MINGW* | MSYS* | CYGWIN*) printf 'windows\n' ;;
    Linux*) printf 'linux\n' ;;
    Darwin*) printf 'macos\n' ;;
    *) die "unsupported host platform: $(uname -s)" ;;
  esac
}

# Host architecture name: x64 | arm64
host_arch() {
  case "$(uname -m)" in
    x86_64 | amd64 | AMD64) printf 'x64\n' ;;
    aarch64 | arm64 | ARM64) printf 'arm64\n' ;;
    *) die "unsupported host architecture: $(uname -m)" ;;
  esac
}

# Path in the native form of the platform (Windows paths for uv / 7z / python
# arguments under Git Bash; unchanged elsewhere).
native_path() {
  if [ "$(host_platform)" = windows ] && command -v cygpath >/dev/null 2>&1; then
    cygpath -w "$1"
  else
    printf '%s\n' "$1"
  fi
}

# Lowercase hex sha256 of a file.
sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    die "no sha256sum or shasum available"
  fi
}

# File size in bytes.
file_size() {
  if stat -c %s "$1" >/dev/null 2>&1; then
    stat -c %s "$1"
  else
    stat -f %z "$1"
  fi
}

# Locate a working 7-Zip command and set the global SEVENZIP.
find_seven_zip() {
  local platform candidate
  local -a candidates=()
  platform="$(host_platform)"
  if [ -n "${SEVEN_ZIP:-}" ]; then candidates+=("$SEVEN_ZIP"); fi
  case "$platform" in
    windows)
      candidates+=(7z 7za "/c/Program Files/7-Zip/7z.exe" "/c/Program Files (x86)/7-Zip/7z.exe")
      ;;
    macos)
      candidates+=(7zz 7z /opt/homebrew/bin/7zz /usr/local/bin/7zz /opt/homebrew/bin/7z /usr/local/bin/7z)
      ;;
    *)
      candidates+=(7z 7zz 7za /usr/bin/7z /usr/bin/7zz /usr/bin/7za)
      ;;
  esac
  for candidate in "${candidates[@]}"; do
    case "$candidate" in
      */* | *\\*) [ -x "$candidate" ] || continue ;;
      *) command -v "$candidate" >/dev/null 2>&1 || continue ;;
    esac
    if "$candidate" i >/dev/null 2>&1; then
      SEVENZIP="$candidate"
      return 0
    fi
  done
  die "7-Zip (7z/7zz) not found; tried: ${candidates[*]}"
}

# Paths of the webapp shell entries inside a release root.
shell_exe() {
  case "$(host_platform)" in
    windows) printf '%s/Alasio.exe\n' "$1" ;;
    linux) printf '%s/Alasio\n' "$1" ;;
    macos) printf '%s/Alasio.app/Contents/MacOS/Alasio\n' "$1" ;;
  esac
}

shell_asar() {
  case "$(host_platform)" in
    macos) printf '%s/Alasio.app/Contents/Resources/app.asar\n' "$1" ;;
    *) printf '%s/resources/app.asar\n' "$1" ;;
  esac
}

shell_staged_asar() {
  printf '%s/new-app.asar\n' "$(dirname "$(shell_asar "$1")")"
}

toolkit_python() {
  if [ "$(host_platform)" = windows ]; then
    printf '%s/python.exe\n' "$1"
  else
    printf '%s/python\n' "$1"
  fi
}

# Validate the loose shell layout of a release root.
# Args:
#     $1: release root
verify_shell_layout() {
  local root="$1" platform exe asar res bundle fw
  platform="$(host_platform)"
  exe="$(shell_exe "$root")"
  asar="$(shell_asar "$root")"
  [ -f "$exe" ] || die "shell executable is missing: $exe"
  [ "$(file_size "$exe")" -gt 0 ] || die "shell executable is empty: $exe"
  if [ "$platform" != windows ]; then
    [ -x "$exe" ] || die "shell executable has no execute bit: $exe"
  fi
  [ -f "$asar" ] || die "installed app.asar is missing: $asar"
  [ "$(file_size "$asar")" -gt 0 ] || die "installed app.asar is empty: $asar"
  res="$(dirname "$asar")"
  [ ! -e "$res/default_app.asar" ] || die "electron-cleanup.ts leftover is present: $res/default_app.asar"
  if [ "$platform" = macos ]; then
    [ ! -e "$res/version" ] || die "electron-cleanup.ts leftover is present: $res/version"
    bundle="$root/Alasio.app"
    [ -f "$bundle/Contents/Info.plist" ] || die "macOS Info.plist is missing: $bundle/Contents/Info.plist"
    fw="$bundle/Contents/Frameworks/Electron Framework.framework"
    [ -L "$fw/Versions/Current" ] || die "macOS framework symlink was lost or dereferenced: $fw/Versions/Current"
    [ -L "$fw/Electron Framework" ] || die "macOS framework executable link was lost or dereferenced: $fw/Electron Framework"
  else
    [ ! -e "$root/version" ] || die "electron-cleanup.ts leftover is present: $root/version"
  fi
}

# Verify the packaged app.asar passes the webapp CSP check.
# Args:
#     $1: app.asar path
#     $2: webapp project directory (pnpm / tsx context)
verify_asar_csp() {
  local asar="$1" webapp="$2" arg
  arg="$(native_path "$asar")"
  (cd "$webapp" && pnpm exec tsx scripts/csp/verify-asar.ts "$arg") ||
    die "app.asar failed the CSP verification: $asar"
}

# Probe a toolkit interpreter: version (optional), prefix/site-packages inside
# the toolkit, optionally the importable backend stack and bundled app.asar of
# the wheel (mode "full", the default); mode "base" checks only the
# interpreter and its layout, for the fresh interpreter before dependencies
# are installed.
# Args:
#     $1: toolkit python executable
#     $2: expected version x.y.z, empty to skip the version check
#     $3: "full" (default) or "base"
# Prints one JSON line. Exits non-zero through the python assertions.
toolkit_probe() {
  local py="$1" expected="${2:-}" mode="${3:-full}" tk tk_dir
  tk_dir="$(dirname "$py")"
  tk="$(native_path "$tk_dir")"
  (cd "$tk_dir" && PYTHONDONTWRITEBYTECODE=1 "$py" - "$expected" "$tk" "$mode" <<'PY'
import json
import os
import sys
import sysconfig

expected, toolkit, mode = sys.argv[1], os.path.realpath(sys.argv[2]), sys.argv[3]
version = ".".join(str(v) for v in sys.version_info[:3])
assert not expected or version == expected, f"toolkit Python is {version}, expected {expected}"
assert os.path.realpath(sys.prefix) == toolkit, f"toolkit prefix {sys.prefix!r} != {toolkit!r}"
purelib = os.path.realpath(sysconfig.get_paths()["purelib"])
assert purelib == toolkit or purelib.startswith(toolkit + os.sep), f"purelib is outside the toolkit: {purelib}"
if mode == "base":
    print(json.dumps({
        "executable": sys.executable,
        "version": version,
        "prefix": sys.prefix,
        "purelib": purelib,
    }))
    sys.exit(0)

import alasio  # noqa: E402
import hypercorn  # noqa: E402
import jwt  # noqa: E402
import starlette  # noqa: E402
import trio  # noqa: E402

alasio_file = os.path.realpath(alasio.__file__)
assert alasio_file.startswith(purelib + os.sep), f"alasio is outside site-packages: {alasio_file}"
bundled = os.path.join(os.path.dirname(alasio.__file__), "deploy_data", "webapp", "app.asar")
assert os.path.isfile(bundled), f"the wheel carries no bundled app.asar: {bundled}"
print(json.dumps({
    "executable": sys.executable,
    "version": version,
    "prefix": sys.prefix,
    "purelib": purelib,
    "alasio": alasio_file,
    "bundled_asar": bundled,
}))
PY
  )
}

# Path of the bundled app.asar installed into a toolkit.
# Args:
#     $1: toolkit directory
# Returns:
#     str: POSIX path of the wheel's app.asar
bundled_asar_path() {
  local tk="$1" py rel abs_tk
  py="$(toolkit_python "$tk")"
  abs_tk="$(cd "$tk" && pwd)"
  rel="$(cd "$abs_tk" && PYTHONDONTWRITEBYTECODE=1 "$py" - <<'PY'
import os
import alasio
print(os.path.relpath(
    os.path.join(os.path.dirname(alasio.__file__), "deploy_data", "webapp", "app.asar"),
    os.getcwd(),
).replace(os.sep, "/"))
PY
  )"
  printf '%s/%s\n' "$abs_tk" "$rel"
}

# Clean the release root with the release cleanup module (tests, docs,
# caches, extra electron files) using the toolkit interpreter, before the
# final 7z is packed. The module is imported from the toolkit site-packages:
# the command runs from the release root, which has no alasio/ package.
# Args:
#     $1: release root
release_cleanup() {
  local root="$1" py
  py="$(toolkit_python "$root/toolkit")"
  [ -f "$py" ] || die "toolkit Python is missing: $py"
  # PYTHONDONTWRITEBYTECODE keeps the cleanup from writing new __pycache__
  (cd "$root" && PYTHONDONTWRITEBYTECODE=1 "$py" -m alasio.deploy_dev.release.cleanup --root "$(native_path "$root")") ||
    die "release cleanup failed: $root"
  say "release cleanup OK: $root"
}

# Validate the toolkit directory of a release root.
# Args:
#     $1: toolkit directory
#     $2: expected python version x.y.z, empty to skip the check
verify_toolkit() {
  local tk="$1" expected="${2:-}" platform py out
  platform="$(host_platform)"
  [ -d "$tk" ] || die "toolkit directory is missing: $tk"
  py="$(toolkit_python "$tk")"
  [ -f "$py" ] || die "toolkit Python is missing: $py"
  [ "$(file_size "$py")" -gt 0 ] || die "toolkit Python is empty: $py"
  if [ "$platform" = windows ]; then
    [ -f "$tk/python.exe" ] || die "toolkit/python.exe is missing: $tk"
  else
    [ -x "$py" ] || die "toolkit Python has no execute bit: $py"
    [ -L "$tk/python" ] || die "toolkit/python is not a symlink: $tk/python"
  fi
  out="$(toolkit_probe "$py" "$expected")" || die "toolkit probe failed: $tk"
  say "toolkit OK: $out"
}

# Pack the direct children of a directory as the archive root entries.
# Args:
#     $1: directory whose children become the top-level entries
#     $2: output archive (absolute path)
pack_dir_contents() {
  local dir="$1" output="$2" platform
  local -a flags=(-y -t7z)
  platform="$(host_platform)"
  if [ "$platform" != windows ]; then flags+=(-snl); fi
  (
    cd "$dir"
    shopt -s dotglob nullglob
    entries=( * )
    [ "${#entries[@]}" -gt 0 ] || { echo "nothing to archive in $dir" >&2; exit 1; }
    say "7z a (${platform}) ${#entries[@]} entries -> ${output##*/}"
    "$SEVENZIP" a "${flags[@]}" "$(native_path "$output")" "${entries[@]}"
  )
}

# Pack one directory entry (top-level directory of the archive).
# Args:
#     $1: parent directory of the entry
#     $2: entry name
#     $3: output archive (absolute path)
pack_entry() {
  local parent="$1" name="$2" output="$3" platform
  # Ultra preset matching the manual release settings: LZMA2, 256 MB
  # dictionary, 256 fast bytes, 16 GB solid block. -bt prints the timing
  # statistics to the CI log when compression finishes.
  local -a flags=(-y -t7z -bt -mx=9 -m0=lzma2 -md=256m -mfb=256 -ms=16g)
  platform="$(host_platform)"
  if [ "$platform" != windows ]; then flags+=(-snl); fi
  say "7z a (${platform}) ${name}/ -> ${output##*/}"
  (cd "$parent" && "$SEVENZIP" a "${flags[@]}" "$(native_path "$output")" "$name")
}

# Extract an archive into a directory (created if missing, existing content is
# kept; callers clear the directory first).
# Args:
#     $1: archive path
#     $2: destination directory
extract_7z() {
  local archive="$1" dest="$2"
  mkdir -p "$dest"
  (cd "$dest" && "$SEVENZIP" x -y "$(native_path "$archive")") ||
    die "7-Zip extraction failed: $archive"
}

# Count entries of a kind under a directory (l = symlinks, f = regular files).
count_entries() {
  find "$1" -type "$2" | wc -l | tr -d ' '
}
