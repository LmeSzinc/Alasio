#!/usr/bin/env python3
"""Generate and update the CI requirement lock files under .github/requirements/.

The lock files pin the third party dependencies that the CI jobs and the
webapp toolkit install. They are compiled by `uv pip compile` with
`--universal`, so one file per Python version covers Windows, Linux and
macOS through environment markers.
"""

import argparse
import os
import subprocess
from pathlib import Path

# .github/scripts/requirements.py -> repository root
ROOT = Path(__file__).resolve().parents[2]
REQUIREMENTS_DIR = ".github/requirements"
PYPROJECT = "pyproject.toml"

INDEX_ARGS = (
    "--index-url", "https://pypi.org/simple",
    "--extra-index-url", "https://py38deps.github.io/py38deps/simple/",
    "--index-strategy", "unsafe-best-match",
)

# uv reads this variable when selecting macOS wheels; pin it so the generated
# files do not depend on the machine running the compile.
MACOSX_DEPLOYMENT_TARGET = "13.0"

# The version sets mirror the jobs that consume the locks:
# - all pinned: python-tests matrix in .github/workflows/ci.yml (3.8-3.14),
#   which also covers the wheel job (3.14)
# - all minimum: minimum matrix in .github/workflows/ci.yml (3.8, 3.10)
# - backend: toolkit python versions of the webapp packaging plan (3.8, 3.12)
SCOPES = {
    "all": {
        "extra": "all",
        "pinned": ("3.8", "3.9", "3.10", "3.11", "3.12", "3.13", "3.14"),
        "minimum": ("3.8", "3.10"),
    },
    "backend": {
        "extra": "backend",
        "pinned": ("3.8", "3.12"),
        "minimum": (),
    },
}


def lock_path(scope, version, minimum):
    """Return the repository relative path of one lock file.

    Args:
        scope (str): Extra name in SCOPES.
        version (str): Python version as major.minor.
        minimum (bool): Whether this is the lowest-direct variant.

    Returns:
        str: POSIX style repository relative path.
    """
    name = version + (".minimum.txt" if minimum else ".txt")
    return f"{REQUIREMENTS_DIR}/{scope}/{name}"


def build_command(scope, version, minimum, upgrade_args=()):
    """Build the uv pip compile invocation for one lock file.

    Args:
        scope (str): Extra name in SCOPES.
        version (str): Python version as major.minor.
        minimum (bool): Whether to resolve direct dependencies at their lowest version.
        upgrade_args (tuple): Extra uv flags such as --upgrade.

    Returns:
        list: Argument vector starting with uv.
    """
    command = [
        "uv", "pip", "compile", PYPROJECT,
        "--extra", SCOPES[scope]["extra"],
        "--no-emit-project",
        "--universal",
        "--python-version", version,
        *INDEX_ARGS,
        "--emit-index-annotation",
    ]
    if minimum:
        command += ["--resolution", "lowest-direct"]
    command += list(upgrade_args)
    command += ["--output-file", lock_path(scope, version, minimum)]
    return command


def run_compile(scope, version, minimum, upgrade_args=()):
    """Compile one lock file in place.

    When upgrade flags are given, a second compile without them rewrites the
    file header: uv keeps the pins from the existing output file, so the
    content stays the upgraded resolution while the committed header always
    shows the canonical command.

    Args:
        scope (str): Extra name in SCOPES.
        version (str): Python version as major.minor.
        minimum (bool): Whether this is the lowest-direct variant.
        upgrade_args (tuple): Upgrade flags passed to the first compile.
    """
    relative = lock_path(scope, version, minimum)
    (ROOT / relative).parent.mkdir(parents=True, exist_ok=True)
    _run(build_command(scope, version, minimum, upgrade_args))
    if upgrade_args:
        _run(build_command(scope, version, minimum))


def _run(command):
    """Run a uv command and fail the process when it fails.

    Args:
        command (list): Argument vector starting with uv.
    """
    env = os.environ.copy()
    env["MACOSX_DEPLOYMENT_TARGET"] = MACOSX_DEPLOYMENT_TARGET
    print("+ " + " ".join(command), flush=True)
    subprocess.run(command, cwd=str(ROOT), env=env, check=True)


def sync():
    """Compile every lock file, keeping the pins in existing files."""
    for scope, spec in SCOPES.items():
        for version in spec["pinned"]:
            run_compile(scope, version, False)
        for version in spec["minimum"]:
            run_compile(scope, version, True)


def upgrade(packages):
    """Upgrade the pinned lock files and create missing minimum lock files.

    The minimum locks track the declared lower bounds, not upstream releases:
    they are only created when missing and never upgraded by this command.

    Args:
        packages (list): Package names to upgrade; empty upgrades every package.
    """
    upgrade_args = ["--upgrade"] if not packages else []
    for package in packages:
        upgrade_args += ["--upgrade-package", package]
    for scope, spec in SCOPES.items():
        for version in spec["pinned"]:
            run_compile(scope, version, False, upgrade_args)
        for version in spec["minimum"]:
            if not (ROOT / lock_path(scope, version, True)).exists():
                run_compile(scope, version, True)


def parse_args(argv):
    """Parse the command line arguments.

    Args:
        argv (list): Command line arguments excluding the program name.

    Returns:
        argparse.Namespace: Parsed arguments.
    """
    parser = argparse.ArgumentParser(description="Update the CI requirement lock files.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "sync",
        help="compile every lock file, keeping the existing pins",
    )

    upgrade_parser = subparsers.add_parser(
        "upgrade",
        help="upgrade the pinned lock files, creating missing minimum locks",
    )
    upgrade_parser.add_argument(
        "--package",
        action="append",
        default=[],
        metavar="NAME",
        help="upgrade only this package; may be given multiple times (default: all)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    """Run the requested command.

    Args:
        argv (list, optional): Command line arguments, defaults to sys.argv[1:].

    Returns:
        int: Process exit code.
    """
    args = parse_args(argv)
    if args.command == "sync":
        sync()
    else:
        upgrade(args.package)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
