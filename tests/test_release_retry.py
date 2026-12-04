"""Exercise publishing with local command stubs; no GitHub or git mutations."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


LIBRARY = Path(__file__).resolve().parents[1] / 'lib/release.sh'
FAKE_COMMAND = r'''
import json
import os
from pathlib import Path
import sys

root = Path(os.environ['STUB_ROOT'])
command = Path(sys.argv[0]).name
args = sys.argv[1:]
with (root / 'calls').open('a') as log:
    log.write(json.dumps([command, *args]) + '\n')
if command == 'git':
    # No remote and no existing tag; all writes are simulated.
    sys.exit(1 if args[0] in ('remote', 'rev-parse') else 0)
if command != 'gh':
    sys.exit(0)
action = args[1]
exists = root / 'exists'
if action == 'view':
    sys.exit(0 if exists.exists() else 1)
count_path = root / (action + '-count')
count = int(count_path.read_text()) + 1 if count_path.exists() else 1
count_path.write_text(str(count))
failures = int(os.environ.get(action.upper() + '_FAILURES', '0'))
if action == 'create' and os.environ.get('CREATE_DESPITE_ERROR') == '1':
    exists.touch()
if count <= failures:
    print('HTTP 502: Server Error', file=sys.stderr)
    sys.exit(1)
if action == 'create':
    exists.touch()
    with (root / 'created').open('a') as log:
        log.write('created\n')
'''


class ReleaseRetryTest(unittest.TestCase):
    def publish(self, create_failures=0, upload_failures=0, exists=False,
                create_despite_error=False, waits='0 0 0'):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bin_dir = root / 'bin'
            bin_dir.mkdir()
            for command in ('gh', 'git', 'deno', 'sleep'):
                stub = bin_dir / command
                stub.write_text(f'#!{sys.executable}\n' + FAKE_COMMAND)
                stub.chmod(0o755)
            if exists:
                (root / 'exists').touch()
            (root / 'asset with spaces.tar.gz').touch()
            env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}',
                   'STUB_ROOT': folder, 'CREATE_FAILURES': str(create_failures),
                   'UPLOAD_FAILURES': str(upload_failures),
                   'CREATE_DESPITE_ERROR': str(int(create_despite_error)),
                   'MRTK_RELEASE_TAG_ONLY': '1'}
            env.pop('MRTK_RELEASE_RETRY_WAITS', None)
            if waits is not None:
                env['MRTK_RELEASE_RETRY_WAITS'] = waits
            result = subprocess.run(
                ['bash', '-euo', 'pipefail', '-c',
                 'source "$1"; mrtk_release_prepare --product demo '
                 '--repository example/demo --version 1.2.3 --publish '
                 '--asset-glob "*.tar.gz"', 'test', str(LIBRARY)],
                cwd=root, env=env, capture_output=True, text=True, timeout=15)
            calls = [json.loads(line) for line in (root / 'calls').read_text().splitlines()]
            created = (root / 'created').read_text().splitlines() if (root / 'created').exists() else []
            return result, calls, created

    def actions(self, calls):
        return [call[2] for call in calls if call[0] == 'gh']

    def test_create_and_upload_recover_after_two_failures(self):
        result, calls, created = self.publish(create_failures=2, upload_failures=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(created, ['created'])
        self.assertEqual(self.actions(calls),
                         ['view', 'create', 'view', 'create', 'view', 'create',
                          'upload', 'upload', 'upload'])
        self.assertEqual(result.stdout.count('retrying gh release'), 4)
        self.assertEqual([call for call in calls if call[0] == 'sleep'], [['sleep', '0']] * 4)
        for call in calls:
            if call[:3] == ['gh', 'release', 'create']:
                self.assertEqual(call[3:], ['v1.2.3', '--repo', 'example/demo',
                                           '--title', 'demo v1.2.3', '--generate-notes'])
            if call[:3] == ['gh', 'release', 'upload']:
                self.assertEqual(call[3:], ['v1.2.3', '--repo', 'example/demo',
                                           '--clobber', 'asset with spaces.tar.gz'])

    def test_create_exhaustion_uses_default_backoff_and_stops_upload(self):
        result, calls, created = self.publish(create_failures=99, waits=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(created, [])
        self.assertEqual(self.actions(calls), ['view', 'create'] * 4)
        self.assertEqual([call for call in calls if call[0] == 'sleep'],
                         [['sleep', '10'], ['sleep', '30'], ['sleep', '60']])
        self.assertEqual(result.stdout.count('retrying gh release'), 3)

    def test_upload_exhaustion_returns_failure(self):
        result, calls, created = self.publish(upload_failures=99)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(created, ['created'])
        self.assertEqual(self.actions(calls), ['view', 'create'] + ['upload'] * 4)
        self.assertNotIn('uploaded 1 GitHub Release asset(s)', result.stdout)

    def test_release_created_despite_error_is_not_created_again(self):
        result, calls, _ = self.publish(create_failures=99, create_despite_error=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.actions(calls), ['view', 'create', 'view', 'upload'])
        self.assertIn('GitHub Release already exists: v1.2.3', result.stdout)

    def test_existing_release_skips_create(self):
        result, calls, _ = self.publish(exists=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.actions(calls), ['view', 'upload'])
        self.assertNotIn('retrying', result.stdout)

    def test_first_attempt_success_needs_no_wait(self):
        result, calls, created = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(created, ['created'])
        self.assertEqual(self.actions(calls), ['view', 'create', 'upload'])
        self.assertFalse(any(call[0] == 'sleep' for call in calls))

    def test_fourth_attempt_can_succeed(self):
        result, calls, created = self.publish(create_failures=3, upload_failures=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(created, ['created'])
        self.assertEqual(self.actions(calls).count('create'), 4)
        self.assertEqual(self.actions(calls).count('upload'), 4)


if __name__ == '__main__':
    unittest.main()
