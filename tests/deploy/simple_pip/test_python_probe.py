"""
Real probe tests: the probe reads the interpreter running the tests.

The fake output tests of test_pip_install.py cover the parse of a probe
answer. Here the probe program itself runs: from_current() reads this
interpreter in process, from_python() starts probe_env.py in it, and the two
entry points have to answer the same.
"""
import os
import sys

import pytest

from alasio.deploy.simple_pip import probe_env, python_probe
from alasio.deploy.simple_pip.python_probe import PythonProbe, probe_current, probe_python
from alasio.ext.concurrent.cmd import run_cmd

pytestmark = [
    pytest.mark.parallel,
]


class TestProbeCurrent:
    def test_probe_current_is_probe_python(self):
        """The in-process read answers what the probe process of this interpreter answers."""
        assert probe_current() == probe_python(sys.executable)

    def test_probe_current_reads_this_interpreter(self):
        """The answer names the site-packages directory and the cache tag of this interpreter."""
        info = probe_current()
        assert sorted(info) == ['cache_tag', 'site_packages']
        assert info['cache_tag'] == sys.implementation.cache_tag
        assert info['site_packages'].endswith(('site-packages', 'dist-packages'))
        assert os.path.isabs(info['site_packages'])

    def test_probe_script_is_a_file(self):
        """The probe program is a file of the package, not a string on the command line."""
        assert os.path.isfile(probe_env.__file__)

    def test_output_is_tagged(self):
        """The probe prints the tag, and the tag is defined once, in the probe script."""
        output = run_cmd([sys.executable, '-I', probe_env.__file__]).stdout
        assert output.splitlines()[-1].startswith(probe_env.TAG)
        assert not hasattr(python_probe, 'TAG')


class TestFromPythonMatchesFromCurrent:
    def test_attributes(self):
        """from_python(sys.executable) and from_current() describe the same environment."""
        from_python = PythonProbe.from_python(sys.executable)
        from_current = PythonProbe.from_current()
        assert from_python.python_executable == sys.executable
        assert from_current.python_executable == sys.executable
        assert from_python.site_packages == from_current.site_packages
        assert from_python.prefix == from_current.prefix
        assert from_python.cache_tag == from_current.cache_tag
        assert repr(from_python.scheme) == repr(from_current.scheme)
