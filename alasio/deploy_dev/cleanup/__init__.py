"""
Clean the files a distribution or the bundled python ships but a runtime never
reads.

One table of rules serves the two trees the project cleans: the Lib folder and
the site-packages folder of a release (alasio.deploy_dev.release.cleanup) and
the install tree of the wheel a pack is built from (PackWheel.tree). The
footprint of a pack is therefore the footprint the release cleanup leaves
behind, and a dependency update no longer installs the removed licenses,
documentation and test suites back.

The package holds:

- path.py: CleanupPath and the two roots a rule runs on, FolderRoot for a
  folder of the file system and TreeRoot for the install tree of a wheel
- registry.py: the decorator that registers a rule of a distribution
- generic.py: the rules of every distribution (documentation, Cython sources)
- cleanup_stdlib.py: the rules of the bundled standard library and tcl runtime
- cleanup_*.py: the rules of the distributions, by domain

Usage:
    from alasio.deploy_dev.cleanup import FolderRoot, cleanup_all

    root = FolderRoot(site_packages)
    cleanup_all(root)
    root.removed  # the files the rules took out
    root.missing  # the files the rules declared must exist and are not there
"""

from alasio.deploy.simple_pip.pip_list import normalize_name
from alasio.deploy_dev.cleanup import cleanup_stdlib
from alasio.deploy_dev.cleanup.cleanup_stdlib import cleanup_python_lib, cleanup_tcl
from alasio.deploy_dev.cleanup.generic import (
    CYTHON_EXT, DOC_NAME_PREFIX, KEEP_EXT, cleanup_generic, is_cython_source, is_doc_file
)
from alasio.deploy_dev.cleanup.path import (
    CleanupPath, CleanupRoot, FolderRoot, TreeRoot, installed_distributions, rm, rmtree
)
from alasio.deploy_dev.cleanup.registry import RULES, cleanup_rule, rule_of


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
    cleanup_generic(root.path)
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
    cleanup_generic(root.path)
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
    'CYTHON_EXT',
    'CleanupPath',
    'CleanupRoot',
    'DOC_NAME_PREFIX',
    'FolderRoot',
    'KEEP_EXT',
    'RULES',
    'TreeRoot',
    'cleanup_all',
    'cleanup_distribution',
    'cleanup_generic',
    'cleanup_python_lib',
    'cleanup_rule',
    'cleanup_stdlib',
    'cleanup_tcl',
    'installed_distributions',
    'is_cython_source',
    'is_doc_file',
    'normalize_name',
    'rm',
    'rmtree',
    'rule_of',
]
