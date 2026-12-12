"""
Tests of reading the config table.
"""
from types import SimpleNamespace

import msgspec
import pytest

from alasio.config.table.config import AlasioConfigTable, ConfigRow

MEMORY = ':memory:'


def make_events(count, task='Main', prefix='Group'):
    """
    The rows a reader asks for, in the shape read_rows() takes.

    Args:
        count (int): Number of keys
        task (str): Owner task of every key
        prefix (str): Prefix of the group name, the index follows it

    Returns:
        list[SimpleNamespace]: Objects that have attribute "task" and "group"
    """
    return [SimpleNamespace(task=task, group=f'{prefix}{i}') for i in range(count)]


def make_rows(count, task='Main', prefix='Group'):
    """
    The rows a writer stores for the keys of make_events().

    Args:
        count (int): Number of rows
        task (str): Owner task of every row
        prefix (str): Prefix of the group name, the index follows it

    Returns:
        list[ConfigRow]:
    """
    return [
        ConfigRow(task=task, group=f'{prefix}{i}', value=msgspec.msgpack.encode({'Index': i}))
        for i in range(count)
    ]


class TestReadRows:
    @pytest.mark.parametrize('count, chunks', [
        (1, [1]),
        (100, [100]),
        (101, [100, 1]),
        (200, [100, 100]),
        (250, [100, 100, 50]),
    ])
    def test_a_key_list_is_read_in_chunks_of_a_hundred(self, monkeypatch, count, chunks):
        table = AlasioConfigTable(MEMORY)
        table.upsert_row(make_rows(count), conflicts=('task', 'group'), updates='value')

        sizes = []
        original = AlasioConfigTable.select_by_sql

        def spy(self, sql, params=None, _cursor_=None):
            sizes.append(sql.count('?') // 2)
            return original(self, sql, params, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioConfigTable, 'select_by_sql', spy)

        rows = table.read_rows(make_events(count))

        assert sizes == chunks
        assert len(rows) == count
        assert {row.group for row in rows} == {f'Group{i}' for i in range(count)}

    def test_an_empty_key_list_reads_nothing(self, monkeypatch):
        table = AlasioConfigTable(MEMORY)

        def fail(self, sql, params=None, _cursor_=None):
            pytest.fail('no query is expected for an empty key list')

        monkeypatch.setattr(AlasioConfigTable, 'select_by_sql', fail)

        assert table.read_rows([]) == []

    def test_a_key_list_that_fits_is_read_without_a_copy(self, monkeypatch):
        table = AlasioConfigTable(MEMORY)
        events = make_events(100)
        chunks = []

        def spy(self, events, _cursor_=None):
            chunks.append(events)
            return []

        monkeypatch.setattr(AlasioConfigTable, '_read_rows_chunk', spy)
        table.read_rows(events)

        # the fastpath hands the list over as it is, no slice of one statement
        assert len(chunks) == 1
        assert chunks[0] is events

    def test_a_key_list_over_the_chunk_size_is_split(self, monkeypatch):
        table = AlasioConfigTable(MEMORY)
        events = make_events(150)
        chunks = []

        def spy(self, events, _cursor_=None):
            chunks.append(events)
            return []

        monkeypatch.setattr(AlasioConfigTable, '_read_rows_chunk', spy)
        table.read_rows(events)

        assert [len(chunk) for chunk in chunks] == [100, 50]
        assert chunks[0] == events[:100]
        assert chunks[1] == events[100:]

    def test_every_chunk_reads_on_the_given_cursor(self, monkeypatch):
        table = AlasioConfigTable(MEMORY)
        table.upsert_row(make_rows(250), conflicts=('task', 'group'), updates='value')

        cursors = []
        original = AlasioConfigTable.select_by_sql

        def spy(self, sql, params=None, _cursor_=None):
            cursors.append(_cursor_)
            return original(self, sql, params, _cursor_=_cursor_)

        monkeypatch.setattr(AlasioConfigTable, 'select_by_sql', spy)

        with table.exclusive_transaction() as c:
            rows = table.read_rows(make_events(250), _cursor_=c)

        assert len(rows) == 250
        assert len(cursors) == 3
        assert all(cursor is c for cursor in cursors)
