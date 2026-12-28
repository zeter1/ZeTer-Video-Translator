"""Native AppContainer/Job Object compatibility gate, using synthetic data only."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from tools.qwen_fixture_runtime import staged_fixture_runtime, fixture_import_report
from videotranslator.tts import windows_appcontainer as ac, windows_job


# No Python socket hooks: a normal CPython process and its descendants try the
# same numeric TCP endpoints with and without the OS security capability list.
_PROBE = '''import json, socket, subprocess, sys
from pathlib import Path
level, mode, root, addresses = int(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), json.loads(sys.argv[4])
# Both controls use identical binaries. Prove the isolated token cannot modify
# those binaries' directory, while the ordinary positive control can.
marker = Path(sys.executable).parent / ('zvt-write-test-' + mode + str(level))
try:
    with marker.open('xb') as stream:
        stream.write(b'fixture')
except OSError as exc:
    if mode != 'isolated' or getattr(exc, 'winerror', None) != 5:
        raise
else:
    marker.unlink()
    if mode == 'isolated':
        raise RuntimeError('Isolated runtime directory is writable')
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
        base = Path(sys.base_prefix)
        with ac.private_profile() as (sid, folder), staged_fixture_runtime(base, sid) as runtime, socket.socket() as listener:
            # #165 and exact-byte diagnostics isolated the loader failure to the
            # profile runtime/PATH. The neutral app-owned runtime grants RX only
            # to this fresh SID; the profile remains the writable scratch.
            root = folder / 'zvt-network-fixture'; root.mkdir(parents=True)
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
            control = subprocess.run(run_args('control'), cwd=root, env=env, timeout=120,
                                     capture_output=True, encoding='utf-8', errors='replace')
            if control.returncode:
                # The original interpreter is a diagnostic comparison, never a
                # substitute for the identical staged positive/negative controls.
                original = subprocess.run([str(base / 'python.exe'), '-I', '-S', '-B',
                                           '-c', 'import socket, subprocess; print("bootstrap OK")'],
                                          cwd=root, env=private_runtime_env(base, root, os.environ),
                                          timeout=30, capture_output=True, encoding='utf-8', errors='replace')
                system32 = Path(os.environ['SystemRoot']) / 'System32'
                report = fixture_import_report(base, runtime, system32)
                report.update(control_exit=f'0x{control.returncode & 0xffffffff:08x}',
                              original_bootstrap_exit=f'0x{original.returncode & 0xffffffff:08x}',
                              control_stderr=control.stderr[-4000:], original_stderr=original.stderr[-4000:])
                print('CPython fixture diagnostic: ' + json.dumps(report, sort_keys=True), flush=True)
                self.fail('Staged positive control failed: ' + report['control_exit'])
            self.assertEqual(result('control'), [[0, 0]] * 3, 'positive TCP control must work')
            with open(os.devnull, 'rb') as empty:
                process = windows_job.start_job_process(run_args('isolated'), cwd=root, stdin=empty,
                                                        env=env, appcontainer_sid=sid)
                try:
                    deadline = time.monotonic() + 120
                    while process.poll() is None and time.monotonic() < deadline:
                        time.sleep(.05)
                    code = process.poll()
                    if code not in (0, None):
                        print(f'Isolated fixture exit 0x{code & 0xffffffff:08x}', flush=True)
                        if code & 0xffffffff == 0xc0000135:
                            print('CPython fixture diagnostic: ' + json.dumps(fixture_import_report(
                                base, runtime, Path(os.environ['SystemRoot']) / 'System32'), sort_keys=True), flush=True)
                    self.assertEqual(code, 0, 'isolated root must actually complete')
                finally:
                    process.finish()
                self.assertTrue(process.tree_stopped)
            self.assertEqual(result('isolated'), [[10013, 10013]] * 3,
                             'require explicit WSAEACCES, not timeout or missing result')
            print('Native AppContainer TCP: positive 6/6, WSAEACCES 6/6, job empty; runtime write control 3/3 denied 3/3', flush=True)
