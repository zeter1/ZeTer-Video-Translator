"""Native AppContainer/Job Object compatibility gate, using synthetic data only."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from videotranslator.tts import windows_appcontainer as ac, windows_job


# No Python socket hooks: a normal CPython process and its descendants try the
# same numeric TCP endpoints with and without the OS security capability list.
_PROBE = '''import json, socket, subprocess, sys
from pathlib import Path
level, mode, root, addresses = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), json.loads(sys.argv[4])
result = []
for host, port in addresses:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(8)
        try:
            sock.connect((host, port))
        except OSError as exc:
            result.append(exc.winerror if hasattr(exc, 'winerror') else None)
        else:
            result.append(0)
(root / (mode + str(level) + '.json')).write_text(json.dumps(result), encoding='utf-8')
if level < 2:
    subprocess.run([sys.executable, '-I', '-S', '-B', __file__, str(level + 1), mode, str(root), sys.argv[4]], check=True, timeout=60)
'''


class QwenNetworkContainmentTests(unittest.TestCase):
    def test_denial_policy_failure_prevents_any_launch(self):
        with patch.object(ac, 'require_no_loopback_exemption', side_effect=OSError('policy unavailable')), \
             patch.object(windows_job, '_api') as api:
            with self.assertRaisesRegex(OSError, 'policy unavailable'):
                windows_job.start_job_process([sys.executable], cwd='unused', stdin=None, env={}, appcontainer_sid=1)
            api.assert_not_called()

    def test_empty_sid_cannot_request_uncontained_fallback(self):
        with patch.object(windows_job, '_api') as api:
            with self.assertRaisesRegex(ValueError, 'SID required'):
                windows_job.start_job_process([sys.executable], cwd='unused', stdin=None, env={}, appcontainer_sid=0)
            api.assert_not_called()

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('GITHUB_ACTIONS') == 'true'
                         and os.environ.get('VT_RUN_MEDIA_TESTS') == '1',
                         'requires hosted Windows real-media gate and working TCP control')
    def test_native_appcontainer_blocks_root_child_grandchild(self):
        from videotranslator.tts.local_worker import private_runtime_env
        with ac.private_profile() as (sid, folder), socket.socket() as listener:
            # Never grant permissions on the original interpreter/model store.
            # Use only the freshly owned AppContainer's own storage.
            root = folder / 'zvt-network-fixture'; root.mkdir(parents=True)
            runtime = root / 'python'; runtime.mkdir()
            base = Path(sys.base_prefix)
            for path in [base / 'python.exe', *base.glob('python*.dll'), *base.glob('vcruntime*.dll')]:
                shutil.copyfile(path, runtime / path.name)
            shutil.copytree(base / 'DLLs', runtime / 'DLLs')
            shutil.copytree(base / 'Lib', runtime / 'Lib',
                            ignore=shutil.ignore_patterns('site-packages', '__pycache__', 'test', 'tests'))
            script = root / 'probe.py'; script.write_text(_PROBE, encoding='utf-8')
            listener.bind(('127.0.0.1', 0)); listener.listen(8)
            external = socket.getaddrinfo('github.com', 443, socket.AF_INET, socket.SOCK_STREAM)[0][4]
            endpoints = json.dumps([listener.getsockname(), external])
            env = private_runtime_env(runtime, root, os.environ)
            command = [str(runtime / 'python.exe'), '-I', '-S', '-B', str(script), '0']
            def run_args(mode):
                return command + [mode, str(root), endpoints]
            def result(mode):
                return [json.loads((root / (mode + str(i) + '.json')).read_text(encoding='utf-8')) for i in range(3)]
            subprocess.run(run_args('control'), cwd=root, env=env, check=True, timeout=120)
            self.assertEqual(result('control'), [[0, 0]] * 3, 'positive TCP control must work')
            with open(os.devnull, 'rb') as empty:
                process = windows_job.start_job_process(run_args('isolated'), cwd=root, stdin=empty,
                                                        env=env, appcontainer_sid=sid)
                try:
                    deadline = time.monotonic() + 120
                    while process.poll() is None and time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertEqual(process.poll(), 0, 'isolated root must actually complete')
                finally:
                    process.finish()
                self.assertTrue(process.tree_stopped)
            self.assertEqual(result('isolated'), [[10013, 10013]] * 3,
                             'require explicit WSAEACCES, not timeout or missing result')
            print('Native AppContainer TCP: positive 6/6, WSAEACCES 6/6, job empty', flush=True)
