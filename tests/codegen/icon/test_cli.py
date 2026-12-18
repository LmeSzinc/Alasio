"""
Tests of the icon generator command line interface.
"""
import importlib
import os

import pytest

from alasio.codegen.icon.const import ORIGIN_FILE, IconError
from alasio.testing.filesystem import fs  # noqa: F401

pytestmark = [
    pytest.mark.parallel,
]

cli = importlib.import_module('alasio.codegen.icon.__main__')


class TestDefaultRoot:
    def test_points_to_project_root(self):
        root = cli.default_root()
        assert os.path.isfile(os.path.join(root, 'alasio', 'codegen', 'icon', 'const.py'))
        assert os.path.isfile(os.path.join(root, ORIGIN_FILE))


class TestMain:
    def test_generate_output(self, monkeypatch, capsys):
        calls = []

        def fake_generate(root, origin_file):
            calls.append((root, origin_file))
            return [
                ('webapp/resources/icon.ico', 123, True),
                ('webapp/resources/icon.png', 45, False),
            ]

        monkeypatch.setattr(cli, 'generate', fake_generate)

        code = cli.main([], root='/project')

        assert code == 0
        assert calls == [('/project', '/project/webapp/resources/icon-origin.webp')]
        assert capsys.readouterr().out == (
            'Origin: /project/webapp/resources/icon-origin.webp\n'
            'Write   webapp/resources/icon.ico (123 bytes)\n'
            'Skip    webapp/resources/icon.png (45 bytes)\n'
            'Done: 1 written, 1 unchanged, 2 outputs\n'
        )

    def test_check_passed(self, monkeypatch, capsys):
        def fake_check(root, origin_file):
            return [('a.png', 'ok'), ('b.png', 'ok')]

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--check'], root='/project')

        assert code == 0
        assert capsys.readouterr().out == (
            'Origin: /project/webapp/resources/icon-origin.webp\n'
            'OK      a.png\n'
            'OK      b.png\n'
            'Check passed: 2 outputs match\n'
        )

    def test_check_failed(self, monkeypatch, capsys):
        def fake_check(root, origin_file):
            return [('a.png', 'ok'), ('b.png', 'stale'), ('c.png', 'missing')]

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--check'], root='/project')

        assert code == 1
        assert capsys.readouterr().out == (
            'Origin: /project/webapp/resources/icon-origin.webp\n'
            'OK      a.png\n'
            'STALE   b.png\n'
            'MISSING c.png\n'
            'Check failed: 1 ok, 1 stale, 1 missing\n'
        )

    def test_source_override(self, monkeypatch):
        calls = []

        def fake_check(root, origin_file):
            calls.append((root, origin_file))
            return [('a.png', 'ok')]

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--check', '--source', '/icons/origin.webp'], root='/project')

        assert code == 0
        assert calls == [('/project', '/icons/origin.webp')]

    def test_reports_icon_error(self, monkeypatch, capsys):
        def fake_check(root, origin_file):
            raise IconError('bad origin')

        monkeypatch.setattr(cli, 'check', fake_check)

        code = cli.main(['--check'], root='/project')

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == 'Origin: /project/webapp/resources/icon-origin.webp\n'
        assert captured.err == 'Error: bad origin\n'

    def test_reports_missing_origin(self, fs, capsys):
        code = cli.main(['--check'], root=fs.root_dir.path)

        captured = capsys.readouterr()
        assert code == 1
        assert 'Origin: ' in captured.out
        assert captured.err.startswith('Error: ')
