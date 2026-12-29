"""
The registry of the cleanup rules of the distributions.

A rule is registered by a decorator under the PEP 503 names of the
distributions it cleans:

    @cleanup_rule('h11')
    def cleanup_h11(root, version):
        ...

The rule files of the package are imported by
alasio.deploy_dev.cleanup, so importing the package fills the registry with
every rule the project ships.

Usage:
    from alasio.deploy_dev.cleanup.registry import RULES, cleanup_rule, rule_of
"""

from alasio.deploy.simple_pip.pip_list import normalize_name

# {PEP 503 name: rule}, the rules of the distributions
RULES = {}


def cleanup_rule(*names):
    """
    Register a cleanup rule of the distributions it names.

    A rule may be registered under several names: the variants of a
    distribution ship the same package (opencv-python and
    opencv-python-headless), one function cleans them both. Two different
    functions under one name is a defect and raises.

    Args:
        *names (str): Names of the distributions, any case and separator
            style: the rule is registered by the PEP 503 form

    Returns:
        Callable: Decorator of the rule function `(root, version)`

    Raises:
        ValueError: If no name is given, or a name is registered to another
            function
    """
    if not names:
        raise ValueError('A cleanup rule has to be registered under a name')
    keys = [normalize_name(name) for name in names]

    def decorator(func):
        for key in keys:
            registered = RULES.get(key)
            if registered is not None and registered is not func:
                raise ValueError(
                    f'Duplicate cleanup rule of "{key}": '
                    f'{registered.__name__} and {func.__name__}')
            RULES[key] = func
        return func

    return decorator


def rule_of(distribution):
    """
    The cleanup rule of a distribution.

    Args:
        distribution (str): Name of the distribution, any case and separator
            style

    Returns:
        Callable | None: The rule, None when the distribution has no rule of
            its own and is cleaned with the generic rules only
    """
    return RULES.get(normalize_name(distribution))
