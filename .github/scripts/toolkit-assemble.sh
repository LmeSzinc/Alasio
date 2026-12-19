#!/usr/bin/env bash
# Assemble the toolkit/ directory of the python side of a release: a uv
# portable Python installation, the locked backend dependencies and the alasio
# wheel. The webapp shell is prepared separately; the two are only placed next
# to each other in the release root (python under toolkit/).
#
# The layout mirrors the final release:
#   Windows:  toolkit/python.exe, toolkit/Lib/site-packages/alasio/...
#   POSIX:    toolkit/python -> bin/python3.x, toolkit/lib/python3.x/site-packages/alasio/...
#
# The dependencies come from the committed lock file for the toolkit
# interpreter's major.minor (.github/requirements/backend/<ver>.txt); the wheel
# is installed with --no-deps afterwards, so nothing is resolved at build time.
#
# Run with (from the repository root):
#   bash .github/scripts/toolkit-assemble.sh --stage work/release-linux-x64/Alasio \
#     --wheel work/wheel/alasio-2.0.9-py3-none-any.whl --python-version 3.8.20
set -euo pipefail

SCRIPT_TAG=toolkit
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
. "$SCRIPT_DIR/lib.sh"

REPO_ROOT="$(ci_repo_root "$0")"
USAGE="usage: bash .github/scripts/toolkit-assemble.sh --stage <release root> --wheel <alasio-*.whl> --python-version <x.y.z> [--requirements-dir <dir>]"

stage=""
wheel=""
version=""
requirements_dir="$REPO_ROOT/.github/requirements/backend"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --stage) stage="${2:?--stage needs a value}"; shift 2 ;;
    --wheel) wheel="${2:?--wheel needs a value}"; shift 2 ;;
    --python-version) version="${2:?--python-version needs a value}"; shift 2 ;;
    --requirements-dir) requirements_dir="${2:?--requirements-dir needs a value}"; shift 2 ;;
    -h | --help) printf '%s\n' "$USAGE"; exit 0 ;;
    *) die "unknown argument: $1 ($USAGE)" ;;
  esac
done

[ -n "$stage" ] || die "missing --stage ($USAGE)"
[ -n "$wheel" ] || die "missing --wheel ($USAGE)"
[ -n "$version" ] || die "missing --python-version ($USAGE)"
printf '%s\n' "$version" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' ||
  die "--python-version must be x.y.z: $version"

major="${version%%.*}"
rest="${version#*.}"
minor="${rest%%.*}"
platform="$(host_platform)"

case "$(basename "$wheel")" in
  alasio-*.whl) ;;
  *) die "--wheel must be the alasio wheel: $wheel" ;;
esac
[ -f "$wheel" ] || die "wheel is missing: $wheel"
wheel="$(cd "$(dirname "$wheel")" && pwd)/$(basename "$wheel")"

lock_file="$requirements_dir/${major}.${minor}.txt"
[ -f "$lock_file" ] || die "no backend lock for Python ${major}.${minor}: $lock_file"

command -v uv >/dev/null 2>&1 || die "uv is not on PATH"

mkdir -p "$stage"
stage="$(cd "$stage" && pwd)"
toolkit="$stage/toolkit"
rm -rf "$toolkit"

say "platform=$platform python=$version"
say "stage: $stage"
say "wheel: $wheel"
say "lock: $lock_file"

py_root="$(mktemp -d "${TMPDIR:-/tmp}/alasio-uv-python.XXXXXX")"
cleanup() { rm -rf "$py_root"; }
trap cleanup EXIT

say "installing Python $version with uv"
uv python install --install-dir "$(native_path "$py_root")" "$version"

# Find the python-build-standalone root uv just installed.
python_home=""
if [ "$platform" = windows ]; then
  python_home="$(find "$py_root" -maxdepth 4 -type f -name python.exe | LC_ALL=C sort)"
else
  python_home="$(find "$py_root" -maxdepth 4 \( -type f -o -type l \) -name "python${major}.${minor}" | LC_ALL=C sort)"
fi
count="$(printf '%s\n' "$python_home" | grep -c . || true)"
[ "$count" -eq 1 ] || die "expected one Python $version installation, found $count in $py_root"
if [ "$platform" = windows ]; then
  python_home="$(dirname "$python_home")"
else
  python_home="$(cd "$(dirname "$python_home")/.." && pwd)"
fi
say "Python installation: $python_home"

mkdir -p "$toolkit"
cp -a "$python_home/." "$toolkit/"

# The uv-installed standalone Python carries a PEP 668 EXTERNALLY-MANAGED
# marker; the toolkit is a private distribution that installs the locked
# dependencies into its own site-packages, so the marker is removed.
rm -f "$toolkit/Lib/EXTERNALLY-MANAGED"
rm -f "$toolkit"/lib/python*/EXTERNALLY-MANAGED

if [ "$platform" = windows ]; then
  py="$toolkit/python.exe"
else
  # Python resolves the symlink to bin/python3.x and finds the stdlib in
  # toolkit/lib/python3.x next to it (config.ts expects toolkit/python on POSIX,
  # with the .exe suffix stripped from the template default).
  [ -e "$toolkit/bin/python${major}.${minor}" ] || die "interpreter is missing: $toolkit/bin/python${major}.${minor}"
  ln -s "bin/python${major}.${minor}" "$toolkit/python"
  py="$toolkit/python"
fi
[ -f "$py" ] || die "toolkit Python is missing: $py"

probe="$(toolkit_probe "$py" "$version" base)" || die "fresh toolkit probe failed"
say "interpreter OK: $probe"

# uv >= some versions require --system to install into a non-venv interpreter;
# probe the help text instead of assuming the flag exists.
system_args=()
if uv pip install --help 2>/dev/null | grep -q -- '--system'; then system_args+=(--system); fi

say "installing locked backend dependencies"
uv pip install \
  --python "$(native_path "$py")" \
  ${system_args[@]+"${system_args[@]}"} \
  --no-deps \
  --index-url https://pypi.org/simple \
  --extra-index-url "${PY38DEPS_INDEX:-https://py38deps.github.io/py38deps/simple/}" \
  --index-strategy unsafe-best-match \
  -r "$(native_path "$lock_file")"

say "installing the alasio wheel (--no-deps)"
uv pip install \
  --python "$(native_path "$py")" \
  ${system_args[@]+"${system_args[@]}"} \
  --no-deps \
  "$(native_path "$wheel")"

check_args=()
if uv pip check --help 2>/dev/null | grep -q -- '--system'; then check_args+=(--system); fi
say "uv pip check"
uv pip check --python "$(native_path "$py")" ${check_args[@]+"${check_args[@]}"}

installed="$(toolkit_probe "$py")" || die "installed toolkit probe failed"
say "installed toolkit: $installed"
say "OK: toolkit ready at $toolkit"
