"""
Tests of v2, the two values an old config could hold outside the model range.

The version file is ``module/config/_migrate/v2.py``, so this file is the test
of that script and nothing else. The chain starts at v1: the rows a v1 user
has are the rows v2 receives, and a v0 row would be an input no v2 user has
(RunCount = -1 was repaired by v2 itself, not before it).
"""
import pytest

pytestmark = [
    pytest.mark.parallel,
]


class TestOilLimit:
    @pytest.mark.parametrize('seed, expected', [
        # below the lower bound of the model, 500
        ({'OilLimit': 0}, 500),
        # above the upper bound of the model, 20000
        ({'OilLimit': 30000}, 20000),
        # inside the range: kept as it is
        ({'OilLimit': 2000}, 2000),
    ])
    def test_the_oil_limit_is_brought_into_range(self, migrate, seed, expected):
        migrate.at_version(1)
        migrate.seed('OpsiGeneral', 'OpsiGeneral', seed)

        report = migrate.run()

        assert report.effective('OpsiGeneral', 'OpsiGeneral')['OilLimit'] == expected


class TestRunCount:
    @pytest.mark.parametrize('seed, expected', [
        # -1 used to mean "run until the oil runs out"; 0 is the default of the
        # field, so the repaired row keeps no key for it
        ({'RunCount': -1}, {}),
        # a count a user set is not touched
        ({'RunCount': 5}, {'RunCount': 5}),
    ])
    def test_only_a_negative_count_is_repaired(self, migrate, seed, expected):
        migrate.at_version(1)
        migrate.seed('Main', 'StopCondition', seed)

        report = migrate.run()

        assert report.value('Main', 'StopCondition') == expected
        assert report.effective('Main', 'StopCondition')['RunCount'] == expected.get('RunCount', 0)
