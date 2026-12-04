"""Exercise the real shell helper offline; only curl, git and the scanner are fakes."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASE = 'a' * 40
SCANNER = '''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['SCAN_LOG'], 'a') as log:
    log.write(json.dumps({'args': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')
sys.exit(int(os.environ.get('SCAN_STATUS', '0')))
'''


class OpengrepTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.project = self.root / 'project'
        self.project.mkdir()
        (self.project / 'foo_test.ts').touch()
        self.helper = self.root / 'helper'
        self.helper.mkdir()
        shutil.copy2(ROOT / 'lib/opengrep_scan.sh', self.helper)
        self.pins = dict(line.split('=', 1) for line in
                         (ROOT / 'lib/opengrep.env').read_text().splitlines())
        self.pins['OPENGREP_SHA256'] = hashlib.sha256(SCANNER.encode()).hexdigest()
        (self.helper / 'opengrep.env').write_text(''.join(
            f'{k}={v}\n' for k, v in self.pins.items()))
        self.cache = self.root / 'cache with spaces'
        self.log = self.root / 'scan.jsonl'
        self.calls = self.root / 'calls.jsonl'
        self.env = {**os.environ, 'PATH': f'{self.bin}:{os.environ["PATH"]}',
                    'SCAN_LOG': str(self.log), 'CALL_LOG': str(self.calls),
                    'XDG_CACHE_HOME': str(self.root / 'xdg')}
        self.write_stub('opengrep', SCANNER)
        self.write_stub('curl', '''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
with open(os.environ['CALL_LOG'], 'a') as log:
    log.write(json.dumps(['curl'] + sys.argv[1:]) + '\\n')
out = pathlib.Path(sys.argv[sys.argv.index('-o') + 1])
shutil.copyfile(shutil.which('opengrep'), out)
if os.environ.get('BAD_DOWNLOAD'):
    out.write_text('corrupted')
sys.exit(int(os.environ.get('CURL_STATUS', '0')))
''')
        self.write_stub('git', '''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['CALL_LOG'], 'a') as log:
    log.write(json.dumps(['git'] + args) + '\\n')
if args[0] == 'init':
    pathlib.Path(args[-1]).mkdir()
elif 'checkout' in args:
    for name in ('typescript', 'javascript', 'test_rules'):
        (pathlib.Path(args[1]) / name).mkdir()
elif 'fetch' in args:
    sys.exit(int(os.environ.get('FETCH_STATUS', '0')))
else:
    sys.exit(99)
''')

    def write_stub(self, name, content):
        path = self.bin / name
        path.write_text(content)
        path.chmod(0o755)

    def run_scan(self, *args, default_cache=True):
        command = [str(self.helper / 'opengrep_scan.sh')]
        if default_cache:
            command += ['--cache-dir', str(self.cache)]
        return subprocess.run(command + list(args), cwd=self.project, env=self.env,
                              text=True, capture_output=True)

    def records(self, path):
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_invalid_arguments(self):
        for args in ([], ['--rules'], ['--unknown'], ['--rules', ''],
                     ['--rules', '   '], ['--rules', '../typescript'],
                     ['--rules', 'TypeScript'], ['--rules', 'java-script'],
                     ['--rules', '*'], ['--exclude'], ['--baseline', 'HEAD'],
                     ['--baseline', ''], ['--baseline', '--report-only'],
                     ['--cache-dir', '']):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_scan(*args).returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.log.exists())

    def test_missing_rule_directory(self):
        result = self.run_scan('--rules', 'missing')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unknown rule directory: missing', result.stderr)
        self.assertFalse(self.log.exists())

    def test_cache_reuse_and_baseline_arguments(self):
        args = ['--rules', 'typescript javascript', '--exclude', '*_test.ts tests',
                '--baseline', BASE]
        self.env['SCAN_STATUS'] = '1'
        for _ in range(2):
            self.assertEqual(self.run_scan(*args).returncode, 1)
        calls = self.records(self.calls)
        self.assertEqual(sum(c[0] == 'curl' for c in calls), 1)
        self.assertEqual(sum('fetch' in c for c in calls), 1)
        self.assertIn(self.pins['OPENGREP_RULES_SHA'], next(c for c in calls if 'fetch' in c))
        self.assertIn('/' + self.pins['OPENGREP_VERSION'] + '/', calls[0][-1])
        rules = self.cache / ('rules-' + self.pins['OPENGREP_RULES_SHA'])
        for scan in self.records(self.log):
            self.assertEqual(scan['cwd'], str(self.project))
            self.assertEqual(scan['args'], ['scan', '--config', str(rules / 'typescript'),
                '--config', str(rules / 'javascript'), '--exclude', '*_test.ts',
                '--exclude', 'tests', '--baseline-commit', BASE, '--error', '.'])

    def test_download_checksum_mismatch_refused_even_report_only(self):
        self.env['BAD_DOWNLOAD'] = '1'
        result = self.run_scan('--rules', 'typescript', '--report-only')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA256 mismatch', result.stderr)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.cache / ('opengrep-' + self.pins['OPENGREP_VERSION'])).exists())

    def test_cached_binary_verified_on_every_run(self):
        self.assertEqual(self.run_scan('--rules', 'typescript').returncode, 0)
        binary = self.cache / ('opengrep-' + self.pins['OPENGREP_VERSION'])
        binary.write_text(SCANNER + '\n# tampered\n')
        result = self.run_scan('--rules', 'typescript')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SHA256 mismatch', result.stderr)
        self.assertEqual(len(self.records(self.log)), 1)
        self.assertEqual(sum(c[0] == 'curl' for c in self.records(self.calls)), 1)

    def test_report_only_and_combined_baseline(self):
        for baseline in ([], ['--baseline', BASE]):
            for status in ('0', '1', '2'):
                with self.subTest(baseline=baseline, status=status):
                    self.env['SCAN_STATUS'] = status
                    self.env['GITHUB_REF_NAME'] = 'main'
                    result = self.run_scan('--rules', 'typescript', '--report-only', *baseline)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual('::warning::Opengrep reported findings on main' in result.stdout,
                                     status != '0')
                    args = self.records(self.log)[-1]['args']
                    self.assertNotIn('--error', args)
                    self.assertEqual('--baseline-commit' in args, bool(baseline))

    def test_default_cache_and_full_scan(self):
        result = self.run_scan('--rules', 'test_rules', '--exclude', '', default_cache=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'xdg/mnscloud-opengrep').is_dir())
        args = self.records(self.log)[-1]['args']
        self.assertNotIn('--baseline-commit', args)
        self.assertNotIn('--error', args)
        self.assertNotIn('--exclude', args)

    def test_setup_failure_is_not_cached_and_can_retry(self):
        self.env['FETCH_STATUS'] = '1'
        result = self.run_scan('--rules', 'typescript', '--report-only')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.cache / ('rules-' + self.pins['OPENGREP_RULES_SHA'])).exists())
        self.env['FETCH_STATUS'] = '0'
        self.assertEqual(self.run_scan('--rules', 'typescript').returncode, 0)
        self.assertEqual(list(self.cache.glob('.opengrep.*')), [])


if __name__ == '__main__':
    unittest.main()
