"""
Tests of telling a call that did not fit the signature from a body that raised.

The executor calls a migration function with the arguments migrate.index.json
declares, so a TypeError it catches comes from one of two places: the index does
not match the source, and the function was never entered, or the body (or
something the body calls) raised one. ``body_started()`` answers which, from the
frames of the traceback rather than from a signature.
"""
import functools

import pytest

from alasio.config.migrate.runner import body_started
from alasio.logger import logger
from tests.config.migrate.helpers import (
    TYPE_ERROR, migrate, row_value, step, use_chain, use_no_alasio_chain, write_mod, write_row
)

pytestmark = [
    pytest.mark.parallel,
]


@pytest.fixture(autouse=True)
def no_alasio_chain(monkeypatch, mod):
    """The tests of this module state the chain of the mod on its own"""
    use_no_alasio_chain(monkeypatch, mod)


def catch_type_error(func, **kwargs):
    """
    Call a function and answer the TypeError it raised.

    Args:
        func (callable): The function to call
        kwargs (dict): The arguments to call it with

    Returns:
        TypeError: The error the call raised
    """
    try:
        func(**kwargs)
    except TypeError as e:
        return e
    raise AssertionError('the call was expected to raise TypeError')


def signature_mismatch(a, b):
    pass


def body_raises(a):
    return 1 + 'x'


def helper_raises(value):
    return 1 + value


def body_calls_helper(a):
    return helper_raises(a)


def plain_wrapper(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)
    return wrapper


def double_wrapper(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return plain_wrapper(func)(*args, **kwargs)
    return wrapper


class TestBodyStarted:
    """
    The frame the error was raised in decides, not the depth of the traceback.
    """

    def test_an_unexpected_keyword_is_a_signature_mismatch(self):
        error = catch_type_error(signature_mismatch, c=1)

        assert body_started(error, signature_mismatch) is False

    def test_a_missing_argument_is_a_signature_mismatch(self):
        error = catch_type_error(signature_mismatch, a=1)

        assert body_started(error, signature_mismatch) is False

    def test_a_type_error_of_the_body_is_a_body_error(self):
        error = catch_type_error(body_raises, a=1)

        assert body_started(error, body_raises) is True

    def test_a_type_error_raised_by_a_helper_is_a_body_error(self):
        """The raise happens outside the function, its caller frame is the proof"""
        error = catch_type_error(body_calls_helper, a='x')

        assert body_started(error, body_calls_helper) is True

    def test_the_body_of_a_decorated_function_that_raised_is_a_body_error(self):
        func = plain_wrapper(body_raises)
        error = catch_type_error(func, a=1)

        assert body_started(error, func) is True

    def test_a_decorated_function_that_was_not_run_is_a_signature_mismatch(self):
        """The wrapper adds a frame, the wrapped function still has none"""
        func = plain_wrapper(signature_mismatch)
        error = catch_type_error(func, c=1)

        assert body_started(error, func) is False

    def test_a_function_behind_two_decorators_is_unwrapped(self):
        wrapped = double_wrapper(signature_mismatch)

        assert body_started(catch_type_error(wrapped, c=1), wrapped) is False
        assert body_started(catch_type_error(double_wrapper(body_raises), a=1),
                            double_wrapper(body_raises)) is True

    def test_a_callable_without_a_code_object_falls_back_to_the_frames(self):
        """
        A callable written in C has no frame to look for, so a call that left a
        callee frame is the only evidence there is, see body_started().
        """
        error = catch_type_error(len, a=1)

        assert body_started(error, len) is False

    def test_a_wrapped_link_that_points_at_itself_does_not_loop(self):
        """A decorator may claim a function it wraps as itself"""
        def self_wrapped(a):
            pass

        self_wrapped.__wrapped__ = self_wrapped
        error = catch_type_error(self_wrapped, b=1)

        assert body_started(error, self_wrapped) is False


class TestReportedKind:
    """
    What the executor logs for the two kinds of TypeError.
    """

    def test_a_type_error_in_the_body_is_reported_as_raised(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "Main_Emotion['Mode'] = 1 + 'x'"),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_one() raised: TypeError: unsupported operand type(s) for +: 'int' and 'str'
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == ()
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_type_error_of_a_function_the_body_calls_is_reported_as_raised(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        source = (
            "def helper(value):\n"
            "    return 1 + value\n"
            "\n"
            "def migrate_one(Main_Emotion: dict) -> None:\n"
            "    Main_Emotion['Mode'] = helper('x')\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with logger.mock_capture_writer() as capture:
            migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_one() raised: TypeError: unsupported operand type(s) for +: 'int' and 'str'
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""

    def test_the_arguments_that_do_not_match_the_index_are_reported_as_not_run(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        # the function takes Main_Emotion, the index hands it Main_Fleet
        source = (
            "def migrate_one(Main_Emotion: dict) -> None:\n"
            "    Main_Emotion['Mode'] = 'calculate'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_one', {'Main_Fleet': ('Main', 'Fleet1')})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | _migrate/v1.py: migrate_one() was not run, TypeError: {TYPE_ERROR}
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == ()
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_decorated_function_that_was_not_run_is_reported_as_not_run(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        source = (
            "import functools\n"
            "\n"
            "def passthrough(func):\n"
            "    @functools.wraps(func)\n"
            "    def wrapper(**kwargs):\n"
            "        return func(**kwargs)\n"
            "    return wrapper\n"
            "\n"
            "@passthrough\n"
            "def migrate_one(Main_Emotion: dict) -> None:\n"
            "    Main_Emotion['Mode'] = 'calculate'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_one', {'Main_Fleet': ('Main', 'Fleet1')})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == f"""\
WARNING | _migrate/v1.py: migrate_one() was not run, TypeError: {TYPE_ERROR}
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        assert result.version.runs == ()
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}

    def test_a_decorated_function_that_raised_is_reported_as_raised(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        source = (
            "import functools\n"
            "\n"
            "def passthrough(func):\n"
            "    @functools.wraps(func)\n"
            "    def wrapper(**kwargs):\n"
            "        return func(**kwargs)\n"
            "    return wrapper\n"
            "\n"
            "@passthrough\n"
            "def migrate_one(Main_Emotion: dict) -> None:\n"
            "    Main_Emotion['Mode'] = 1 + 'x'\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with logger.mock_capture_writer() as capture:
            migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_one() raised: TypeError: unsupported operand type(s) for +: 'int' and 'str'
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""

    def test_the_other_errors_keep_their_message(self, monkeypatch, mod):
        """A ValueError is never a signature mismatch"""
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        use_chain(monkeypatch, mod, {
            1: step('migrate_one', {'Main_Emotion': ('Main', 'Emotion')},
                    "raise ValueError('boom')"),
        })

        with logger.mock_capture_writer() as capture:
            migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_one() raised: ValueError: boom
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""

    def test_a_callable_whose_frames_cannot_be_read_does_not_fail_the_migration(self, monkeypatch, mod):
        write_mod()
        write_row('Main', 'Emotion', {'Mode': 'ignore'})
        # a callable object that is its own function, and refuses to answer what
        # it wraps: telling the kinds apart cannot read a frame of it
        source = (
            "class Migrate:\n"
            "    @property\n"
            "    def __wrapped__(self):\n"
            "        raise RuntimeError('no frames here')\n"
            "\n"
            "    def __call__(self, Main_Emotion: dict) -> None:\n"
            "        return 1 + 'x'\n"
            "\n"
            "migrate_one = Migrate()\n"
        )
        use_chain(monkeypatch, mod, {
            1: (source, [('migrate_one', {'Main_Emotion': ('Main', 'Emotion')})]),
        })

        with logger.mock_capture_writer() as capture:
            result = migrate(mod)

        assert capture.concat() == """\
WARNING | _migrate/v1.py: migrate_one() cannot be traced, RuntimeError: no frames here
WARNING | _migrate/v1.py: migrate_one() raised: TypeError: unsupported operand type(s) for +: 'int' and 'str'
WARNING | [ConfigMigration] ":memory:" example_mod v1: failed
INFO | [ConfigMigration] ":memory:" example_mod v0 -> v1
"""
        # the migration still ran, the failing version is stamped
        assert result.status == 'migrated'
        assert result.version.runs == ()
        assert row_value('Main', 'Emotion') == {'Mode': 'ignore'}
