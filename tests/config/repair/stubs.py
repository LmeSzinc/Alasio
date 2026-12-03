"""
The scaffolding the repair tests share: a mod whose index and models are the
input of a pass, and helpers that write rows into a config table.

A repair reads nothing but those two things plus the table, so a test that
substitutes them exercises the real walkers of `ModScheduler` without building a
mod from disk.
"""
import datetime as d

from alasio.config.entry.mod_scheduler import ModScheduler
from alasio.config.table.config import AlasioConfigTable, ConfigRow

# The in-memory config database every repair test runs on
CONFIG_NAME = ':memory:'
# A value no msgpack decoder accepts, the row of the user that got corrupted
GARBAGE = b'not_msgpack_data'
# What a row becomes when nothing in it can be read back
EMPTY_ROW = b'\x80'
NOW = d.datetime(2024, 1, 2, 3, 4, 5, tzinfo=d.timezone.utc)


class StubGroupRef:
    """A group reference of a task index"""

    def __init__(self, task, file='model.py', cls='Group'):
        self.task = task
        self.file = file
        self.cls = cls

    def __repr__(self):
        return f'{self.cls}(task="{self.task}")'


class StubTaskRef:
    """A task entry of a task index"""

    def __init__(self, groups):
        self.group = groups


class StubMod(ModScheduler):
    """
    A mod that only answers the questions a repair pass asks.

    The index itself is the one of a mod, so the walkers of ModScheduler are the
    ones under test; only the index and the models are substituted.
    """

    def __init__(self, index, name='stub', models=None):
        self._index = index
        self.name = name
        self._models = models if models is not None else {}

    def task_index_data(self):
        return self._index

    def get_group_model(self, file, cls):
        return self._models.get((file, cls))


class RepairTestBase:
    """Helpers of the tests that write rows"""

    def table(self):
        return AlasioConfigTable(CONFIG_NAME)

    def put(self, task, group, value):
        """Store one row as the read path would find it"""
        row = ConfigRow(task=task, group=group, value=value)
        self.table().upsert_row(row, conflicts=('task', 'group'), updates='value')

    def get(self, task, group):
        """The stored bytes of one row, or None"""
        row = self.table().select_one(task=task, group=group)
        return None if row is None else row.value

    def start_trace(self):
        """
        Record the sql of the pooled connection.

        The cursor is closed before the statements run, so the repair uses the
        same connection: an in-memory database exists once per connection.
        """
        statements = []
        with self.table().cursor() as c:
            c.connection.set_trace_callback(statements.append)
            conn = c.connection
        return statements, conn
