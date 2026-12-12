from msgspec import Struct

from alasio.config.table.base import AlasioConfigDB


class ConfigRow(Struct):
    task: str
    group: str
    # json in msgpack
    value: bytes
    # PRIMARY_KEY, AUTO_INCREMENT
    id: int = 0


class AlasioConfigTable(AlasioConfigDB):
    TABLE_NAME = 'config'
    CREATE_TABLE = """
        CREATE TABLE "{TABLE_NAME}" (
        "id" INTEGER NOT NULL,
        "task" TEXT NOT NULL,
        "group" TEXT NOT NULL,
        "value" BLOB NOT NULL,
        PRIMARY KEY ("id"),
        UNIQUE ("task", "group")
    );
    """
    MODEL = ConfigRow
    # One key binds two SQL variables, and older SQLite runtimes default to 999
    # variables per statement (Win7 / Python 3.8). A long list of keys, such as
    # the rows a long migration chain declares, is read in chunks of this size.
    READ_ROWS_CHUNK = 100

    def read_task_rows(self, tasks, groups):
        """
        Read tasks groups in config
        Note that the result might not match the given tasks group
        - might be missing (user config same as default)
        - might have unneeded (old groups that not being used anymore)

        Args:
            tasks (list[str]): List of task
            groups (list[tuple[str, str]]): List of (task, group)

        Returns:
            list[ConfigRow]:
        """
        conditions = []
        params = []
        if tasks:
            if len(tasks) == 1:
                # "task"="GemsFarming"
                conditions.append(f'"task"=?')
                params.append(tasks[0])
            else:
                # "task" IN ("Alas","General","GemsFarming")
                ts = ','.join(['?' for _ in tasks])
                conditions.append(f'"task" in ({ts})')
                params += tasks
        for t, g in groups:
            # ("task"="Main" AND "group"="Emotion")
            conditions.append(f'("task"=? AND "group"=?)')
            # Unpack and repack to ensure it's a [<task>, <group>]
            params.append(t)
            params.append(g)

        # SELECT * FROM "config" WHERE
        # "task" IN ("Alas", "General", "GemsFarming")
        # OR ("task"="Main" AND "group"="Emotion")
        # OR ("task"="Alas" AND "group"="EmulatorInfo")
        conditions = ' OR '.join(conditions)
        sql = f'SELECT * FROM "{self.TABLE_NAME}" WHERE {conditions}'

        # query
        rows = self.select_by_sql(sql, params)
        return rows

    def read_rows(self, events, _cursor_=None):
        """
        Read the given rows, one statement per chunk of READ_ROWS_CHUNK keys.

        A list that fits one statement goes straight to the read: it is not
        copied and no second statement is sent. A cursor keeps every chunk of
        one read on the same snapshot, so a read inside a transaction still
        sees one state of the table.

        Args:
            events (list): List of objects that have attribute "task" and "group"
            _cursor_:

        Returns:
            list[ConfigRow]:
        """
        if not events:
            return []
        count = len(events)
        if count <= self.READ_ROWS_CHUNK:
            return self._read_rows_chunk(events, _cursor_=_cursor_)
        rows = []
        for start in range(0, count, self.READ_ROWS_CHUNK):
            rows.extend(
                self._read_rows_chunk(events[start:start + self.READ_ROWS_CHUNK], _cursor_=_cursor_))
        return rows

    def _read_rows_chunk(self, events, _cursor_=None):
        """
        Read 1..READ_ROWS_CHUNK rows in one statement.

        Args:
            events (list): List of objects that have attribute "task" and "group"
            _cursor_:

        Returns:
            list[ConfigRow]:
        """
        # One (task, group) pair per key, in the order the statement asks for
        condition = '("task"=? AND "group"=?)'
        params = [value for event in events for value in (event.task, event.group)]
        conditions = ' OR '.join([condition] * len(events))
        sql = f'SELECT * FROM "{self.TABLE_NAME}" WHERE {conditions}'
        return self.select_by_sql(sql, params, _cursor_=_cursor_)
