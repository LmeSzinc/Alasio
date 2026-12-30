"""
Clean the files a distribution or the bundled python ships but a runtime never
reads.

One table of rules serves the two trees the project cleans: the Lib folder and
the site-packages folder of a release (release.py) and
the install tree of the wheel a pack is built from (PackWheel.tree). The
footprint of a pack is therefore the footprint the release cleanup leaves
behind, and a dependency update no longer installs the removed licenses,
documentation and test suites back.

The package holds:

- path.py: CleanupPath and the two roots a rule runs on, FolderRoot for a
  folder of the file system and TreeRoot for the install tree of a wheel
- registry.py: the decorator that registers a rule of a distribution
- generic.py: the rules of every distribution (documentation, Cython sources)
- release.py: the release cleanup steps that run the rules on a release tree
- cli.py: command line entry of the release cleanup
- dep/cleanup_stdlib.py: the rules of the bundled standard library and tcl
  runtime
- dep/cleanup_*.py: the rules of the distributions, by domain

The rule functions are internal: importing the package imports no rule module
and leaves the registry empty, the first lookup in cleanup_distribution() or
cleanup_all() imports the rule modules and fills the registry.

Usage:
    from alasio.deploy_dev.cleanup import FolderRoot, cleanup_all

    root = FolderRoot(site_packages)
    cleanup_all(root)
    root.removed  # the files the rules took out
    root.missing  # the files the rules declared must exist and are not there
"""

from alasio.deploy.simple_pip.pip_list import normalize_name
from alasio.deploy_dev.cleanup import registry
from alasio.deploy_dev.cleanup.dep import load_rules
from alasio.deploy_dev.cleanup.generic import cleanup_generic as _cleanup_generic
from alasio.deploy_dev.cleanup.path import (
    CleanupPath, CleanupRoot, FolderRoot, TreeRoot, installed_distributions, rm, rmtree
)
from alasio.deploy_dev.cleanup.registry import RULES, cleanup_rule


def rule_of(distribution):
    """
    The cleanup rule of a distribution, loading the rule modules on the first
    lookup.

    Args:
        distribution (str): Name of the distribution, any case and separator
            style

    Returns:
        Callable | None: The rule, None when the distribution has no rule of
            its own and is cleaned with the generic rules only
    """
    load_rules()
    return registry.RULES.get(normalize_name(distribution))


def cleanup_distribution(root, distribution, version):
    """
    Clean the tree of one distribution: the generic rules, then its own.

    Args:
        root (CleanupRoot): The tree to clean, e.g. a TreeRoot of the install
            tree of a wheel or a FolderRoot of a site-packages folder
        distribution (str): Name of the distribution, any case and separator
            style: a distribution without a rule of its own is cleaned with
            the generic rules only
        version (str): Display version of the distribution, e.g. '0.28.1', the
            Version of its METADATA

    Returns:
        CleanupRoot: The root, its removed and missing entries filled
    """
    _cleanup_generic(root.path)
    rule = rule_of(distribution)
    if rule is not None:
        rule(root.path, version)
    return root


def cleanup_all(root):
    """
    Clean a tree with the generic rules and the rule of every distribution in it.

    The rules are anchored to the paths of site-packages: a rule of a
    distribution the tree does not hold finds nothing and removes nothing, so
    the distributions the tree holds decide which rules run.

    Args:
        root (CleanupRoot): The tree to clean, its installed mapping names the
            distributions and their versions

    Returns:
        CleanupRoot: The root, its removed and missing entries filled
    """
    _cleanup_generic(root.path)
    # one rule may be registered under several names (the variants of a
    # distribution): it runs once per tree
    seen = set()
    for name, version in root.installed.items():
        rule = rule_of(name)
        if rule is None or rule in seen:
            continue
        seen.add(rule)
        rule(root.path, version)
    return root


__all__ = [
    'CleanupPath',
    'CleanupRoot',
    'FolderRoot',
    'RULES',
    'TreeRoot',
    'cleanup_all',
    'cleanup_distribution',
    'cleanup_rule',
    'installed_distributions',
    'normalize_name',
    'rm',
    'rmtree',
    'rule_of',
]
