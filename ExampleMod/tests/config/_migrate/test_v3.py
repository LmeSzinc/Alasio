"""
Tests of v3, the renamed submarine distance and the retired enemy priority.

The version file is ``module/config/_migrate/v3.py``, so this file is the test
of that script and nothing else. The chain starts at v2: the rows a v2 user
has are the rows v3 receives.
"""
import pytest

pytestmark = [
    pytest.mark.parallel,
]


class TestSubmarineDistance:
    @pytest.mark.parametrize('distance, expected', [
        # 1 grid to the boss keeps its own name
        (1, '1_grid_to_boss'),
        # 2 grids and everything the options did not name are the default
        (2, '2_grid_to_boss'),
        (3, '2_grid_to_boss'),
    ])
    def test_the_submarine_distance_is_renamed(self, migrate, distance, expected):
        migrate.at_version(2)
        migrate.seed('Main', 'Submarine', {'DistanceToBoss': distance})

        report = migrate.run()

        assert report.effective('Main', 'Submarine')['DistanceToBoss'] == expected

    def test_the_default_distance_is_not_left_in_the_row(self, migrate):
        migrate.at_version(2)
        migrate.seed('Main', 'Submarine', {'DistanceToBoss': 2})

        report = migrate.run()

        # '2_grid_to_boss' restates the default of the field: the key is
        # removed rather than written, so a store between two releases keeps
        # the row as the script left it
        assert report.value('Main', 'Submarine') == {}


class TestEnemyPriority:
    def test_the_weights_are_retired(self, migrate):
        migrate.at_version(2)
        migrate.seed('Main', 'EnemyPriority', {'EnemyScaleBalanceWeight': 'S3_enemy_first'})

        report = migrate.run()

        # the group was cleared: the executor stores the empty map, not no row
        assert report.row('Main', 'EnemyPriority').value == b'\x80'
        assert report.value('Main', 'EnemyPriority') == {}
        assert report.effective('Main', 'EnemyPriority') == {
            'EnemyScaleBalanceWeight': 'default_mode'}


class TestUnreadableRow:
    def test_a_broken_row_of_a_declared_group_does_not_stop_the_chain(self, migrate):
        # v3 declares Main.Submarine, so a row no decoder reads is read as an
        # empty group, and the script writes the empty map back
        migrate.at_version(2)
        migrate.seed_raw('Main', 'Submarine', b'not msgpack')

        report = migrate.run(check_warnings=False)

        assert report.capture.concat() == """\
WARNING | Main.Submarine is stored as an unreadable value, read as an empty row: DecodeError: MessagePack data is malformed: trailing characters (byte 1)
INFO | [ConfigMigration] ":memory:" example_mod v2 -> v3
"""
        assert report.value('Main', 'Submarine') == {}
        assert report.get_version() == 3
