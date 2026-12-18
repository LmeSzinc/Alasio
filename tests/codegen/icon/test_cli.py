"""
Tests of the icon generator command line interface.
"""
import importlib

import pytest

from alasio.codegen.icon.const import IconError
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

cli = importlib.import_module('alasio.codegen.icon.__main__')


class TestParser:
    def test_source_is_required(self):
        """Running without --source is refused instead of using a default path"""
        with pytest.raises(SystemExit) as excinfo:
            cli.build_parser().parse_args([])
        assert excinfo.value.code == 2


class TestMain:
    def test_generate_output(self, monkeypatch, capsys):
        calls = []

        def fake_generate(origin_file):
            calls.append(origin_file)
            return [
                ('app-icon.ico', 123, True),
                ('app-icon.png', 45, False),
            ]

        monkeypatch.setattr(cli, 'generate', fake_generate)

        code = cli.main(['--source', '/icons/origin.webp'])

        assert code == 0
        assert calls == ['/icons/origin.webp']
        assert capsys.readouterr().out == (
            'Origin: /icons/origin.webp\n'
            'Write   app-icon.ico (123 bytes)\n'
            'Skip    app-icon.png (45 bytes)\n'
            'Done: 1 written, 1 unchanged, 2 outputs\n'
        )

    def test_check_passed(self, monkeypatch, capsys):
        def fake_check(origin_file):
            return [('a.png', 'ok'), ('b.png', 'ok')]

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--source', '/icons/origin.webp', '--check'])

        assert code == 0
        assert capsys.readouterr().out == (
            'Origin: /icons/origin.webp\n'
            'OK      a.png\n'
            'OK      b.png\n'
            'Check passed: 2 outputs match\n'
        )

    def test_check_failed(self, monkeypatch, capsys):
        def fake_check(origin_file):
            return [('a.png', 'ok'), ('b.png', 'stale'), ('c.png', 'missing')]

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--source', '/icons/origin.webp', '--check'])

        assert code == 1
        assert capsys.readouterr().out == (
            'Origin: /icons/origin.webp\n'
            'OK      a.png\n'
            'STALE   b.png\n'
            'MISSING c.png\n'
            'Check failed: 1 ok, 1 stale, 1 missing\n'
        )

    def test_reports_icon_error(self, monkeypatch, capsys):
        def fake_check(origin_file):
            raise IconError('bad origin')

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--source', '/icons/origin.webp', '--check'])

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == 'Origin: /icons/origin.webp\n'
        assert captured.err == 'Error: bad origin\n'

    def test_reports_missing_origin(self, fs, capsys):
        code = cli.main(['--source', '/missing/origin.webp', '--check'])

        captured = capsys.readouterr()
        assert code == 1
        assert 'Origin: ' in captured.out
        assert captured.err.startswith('Error: ')
