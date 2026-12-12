"""
Tests of v1, the routing of the retired emotion mode.

The version file is ``module/config/_migrate/v1.py``, so this file is the test
of that script and nothing else. The chain runs from v0, the state of a config
that was never upgraded: the rows a v1 user has are the rows of v0.
"""
import pytest

pytestmark = [
    pytest.mark.parallel,
]


class TestEmotionMode:
    @pytest.mark.parametrize('seed, expected', [
        # a user who never touched the setting has no key in the row
        ({}, 'calculate'),
        # the old default, written by a release that predates the split
        ({'Mode': 'calculate'}, 'calculate'),
        # the value the split retired: it keeps its meaning and gains its own name
        ({'Mode': 'ignore'}, 'calculate_ignore'),
    ])
    def test_the_retired_mode_is_routed(self, migrate, seed, expected):
        migrate.seed('Main', 'Emotion', seed)

        report = migrate.run()

        assert report.effective('Main', 'Emotion') == {'Mode': expected}
        assert report.get_version() == 3
