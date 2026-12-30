"""
Tests for the imageio version branch of alasio.base.image.imgif.

The branch is decided once at import: an imageio before 2.21.3 takes the
`fps` argument, a newer one only takes the frame duration.

imageio is an optional dependency of the project: a run without it skips the
file, the module under test imports imageio itself.
"""
import importlib

import pytest

imageio = pytest.importorskip('imageio')

import alasio.base.image.imgif as imgif

pytestmark = [
    pytest.mark.parallel,
]


class TestMimsaveBranch:
    """The call of the module converts fps to duration by the imageio version."""

    @pytest.mark.parametrize('version, takes_fps', [
        ('2.20.0', True),
        ('2.21.2', True),
        ('2.21.3', False),
        ('2.21.3a1', True),
        ('2.21.4', False),
        ('not-a-version', False),
    ])
    def test_branch_follows_the_version(self, monkeypatch, version, takes_fps):
        """imageio before 2.21.3 takes fps, the newer release takes duration."""
        mimsave = imageio.mimsave
        try:
            monkeypatch.setattr(imageio, '__version__', version)
            module = importlib.reload(imgif)
            assert module._MIMSAVE_TAKES_FPS is takes_fps
            assert (module.mimsave is mimsave) is takes_fps
        finally:
            monkeypatch.undo()
            importlib.reload(imgif)

    def test_the_converting_call_passes_duration(self, monkeypatch):
        """The fallback converts fps to duration and does not pass fps."""
        calls = {}

        def mimsave(uri, ims, format=None, **kwargs):
            calls.update(uri=uri, ims=ims, format=format, kwargs=kwargs)

        try:
            monkeypatch.setattr(imageio, '__version__', '2.21.3')
            monkeypatch.setattr(imageio, 'mimsave', mimsave)
            module = importlib.reload(imgif)
            module.mimsave('demo.gif', ['frame'], format='gif', fps=5)
        finally:
            monkeypatch.undo()
            importlib.reload(imgif)
        assert calls == {
            'uri': 'demo.gif',
            'ims': ['frame'],
            'format': 'gif',
            'kwargs': {'duration': 200},
        }
