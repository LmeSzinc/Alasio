"""
Compile the dependencies of a project into the lock a client installs.

The compiler is the developer side of the pack channel: it reads the
``pyproject.toml`` of a project, resolves the versions of its dependencies
against the indexes the project declares, and writes the pins into its
requirements file. That file is the lock ``pack_deps`` decides the pack channel
over, and the file a client installs the dependency step from, so one run of
this package replaces a run of ``uv pip compile`` and needs no external binary.

The metadata of a version is read by alasio.deploy_dev.metadata, shared with
the pack_deps manager of the same instance: ``RequirementsCompile.pack_deps``
is the manager, and a compile followed by it in the same process reads every
index page and every METADATA once.

The rules are the ones of this project rather than the ones of uv: a wheel of
the target platforms (never a build), no URL or git dependency, one Python
version per lock (the target), the six forks of the supported systems (Windows,
Linux and macOS on x64 and arm64) in one lock with system markers, one version
per name, and the versions a previous lock pinned are preferred while they
still satisfy the declarations.

Usage:
    from alasio.deploy_dev.compile import RequirementsCompile

    with RequirementsCompile(header='# generated, do not edit') as job:
        result = job.compile()
        result.pins      # {'httpx2': '2.16.0', ...}
        job.pack_deps    # the PackDepsManager of the same mod, same reader
"""

from alasio.deploy_dev.compile.candidates import Candidate, Index, versions_of
from alasio.deploy_dev.compile.compiler import DEFAULT_INDEX, REQUIREMENTS_FILE, CompileResult, RequirementsCompile
from alasio.deploy_dev.compile.errors import CompileError
from alasio.deploy_dev.compile.markers import Fork, Forks, marker_forks, simplify_marker
from alasio.deploy_dev.compile.requirement import RequirementSpec, dependencies_of, requirements_of_pyproject
from alasio.deploy_dev.compile.resolver import PROJECT_ORIGIN, Resolution, Resolver
from alasio.deploy_dev.compile.writer import requirements_text

__all__ = [
    'DEFAULT_INDEX',
    'Forks',
    'PROJECT_ORIGIN',
    'REQUIREMENTS_FILE',
    'Candidate',
    'CompileError',
    'CompileResult',
    'Fork',
    'Index',
    'RequirementSpec',
    'RequirementsCompile',
    'Resolution',
    'Resolver',
    'dependencies_of',
    'marker_forks',
    'requirements_of_pyproject',
    'requirements_text',
    'simplify_marker',
    'versions_of',
]
