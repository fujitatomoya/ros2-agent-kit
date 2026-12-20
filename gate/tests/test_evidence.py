# Copyright 2026 Tomoya Fujita
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers
from ros2_gate import claims, cli, evidence, guard, lint
from ros2_gate.findings import WARNING

OSRA = helpers.load_profile('osra-ros2')
IDS = helpers.identities()


class Ledger(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo()
        helpers.commit(self.repo, 'base', signoff=True)

    def test_tree_hash_tracks_changes_but_not_build_dirs(self):
        h0 = evidence.tree_hash(self.repo)
        self.assertEqual(h0, evidence.tree_hash(self.repo))
        Path(self.repo, 'build').mkdir()
        Path(self.repo, 'build', 'x.o').write_text('obj')
        Path(self.repo, '.ros2-agent-kit').mkdir()
        Path(self.repo, '.ros2-agent-kit', 'evidence.jsonl').write_text('{}\n')
        self.assertEqual(h0, evidence.tree_hash(self.repo))
        Path(self.repo, 'new.cpp').write_text('int x;\n')
        h1 = evidence.tree_hash(self.repo)
        self.assertNotEqual(h0, h1)
        Path(self.repo, 'file.txt').write_text('edited\n')
        self.assertNotEqual(h1, evidence.tree_hash(self.repo))

    def test_run_records_and_evidence_filters_by_tree(self):
        code = evidence.run_and_record([sys.executable, '-c', 'print("colcon test fake")'], self.repo)
        self.assertEqual(code, 0)
        code = evidence.run_and_record(['no-such-program-xyz', 'build'], self.repo)
        self.assertEqual(code, 127)
        entries = evidence.read_entries(self.repo)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['exit_code'], 0)
        self.assertEqual(sorted(entries[0]['kinds']), ['lint', 'test'])
        self.assertEqual(entries[1]['exit_code'], 127)
        self.assertEqual(len(evidence.matching_entries(self.repo)), 2)
        exclude = Path(self.repo, '.git', 'info', 'exclude').read_text()
        self.assertIn('.ros2-agent-kit/', exclude)
        Path(self.repo, 'file.txt').write_text('changed after the run\n')
        self.assertEqual(evidence.matching_entries(self.repo), [])


    def test_prune_drops_entries_of_commits_that_are_no_branch_tip(self):
        self.assertEqual(evidence.prune(self.repo), (0, 0))
        ok = [sys.executable, '-c', 'print("colcon build fake")']
        helpers.git(self.repo, 'switch', '-q', '-c', 'topic')
        helpers.commit(self.repo, 'work', signoff=True)
        evidence.run_and_record(ok, self.repo)            # at the tip of topic
        helpers.git(self.repo, 'switch', '-q', 'rolling')
        evidence.run_and_record(ok, self.repo)            # at the tip of rolling
        helpers.commit(self.repo, 'next', signoff=True)   # that commit is no tip any more
        with evidence.ledger_path(self.repo).open('a', encoding='utf-8') as fh:
            fh.write('not json\n')
        self.assertEqual(evidence.prune(self.repo), (1, 2))
        self.assertEqual(evidence.prune(self.repo), (1, 0))
        helpers.git(self.repo, 'branch', '-q', '-D', 'topic')
        self.assertEqual(evidence.prune(self.repo), (0, 1))
        self.assertEqual(evidence.read_entries(self.repo), [])
        gate = helpers.GATE_DIR / 'ros2-gate'
        proc = subprocess.run([sys.executable, str(gate), '--cwd', self.repo, 'evidence',
                               '--prune'], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('dropped 0 entries', proc.stdout)

    def test_classify(self):
        self.assertEqual(evidence.classify('colcon build --packages-select rclcpp'), ['build'])
        self.assertEqual(sorted(evidence.classify('colcon test --packages-select rclcpp')), ['lint', 'test'])
        self.assertEqual(evidence.classify('ament_flake8 src'), ['lint'])
        self.assertEqual(evidence.classify('ls'), [])

    def test_classify_beyond_colcon(self):
        for command, kinds in (
                ('python3 -m unittest discover -s gate/tests -t gate', ['test']),
                ('python3.12 -m pytest test/', ['test']),
                ('tox -e py312', ['test']),
                ('bash -c source ros2doc/bin/activate && make html', ['build']),
                ('make', ['build']),
                ('make -j 8 -C docs html', ['build']),
                ('make test', ['test']),
                ('make test-tools', ['test']),
                ('make lint spellcheck', ['lint']),
                ('make html test', ['build', 'test']),
                ('make clean', []),
                ('python3 -m sphinx -b html . build/html', ['build']),
                ('sphinx-build -b linkcheck source build/linkcheck', ['lint']),
                ('docker exec -w /ws c colcon test --packages-select a', ['test', 'lint']),
                ('cmake -S . -B build', []),
                ('colcon build --cmake-args -DX=1 --make-args all', ['build']),
                ('python3 make_sitemapindex.py', []),
                ('doc8 --ignore D001 source', ['lint'])):
            self.assertEqual(evidence.classify(command), kinds, command)

    def test_classify_declared_commands(self):
        declared = {'test': ["bash -c 'cd fw && ./run_tests.sh'"], 'build': ['./build.sh'],
                    'other': ['ls']}
        self.assertEqual(evidence.classify('bash -c cd fw && ./run_tests.sh --all', declared),
                         ['test'])
        self.assertEqual(evidence.classify('docker exec c ./build.sh', declared), ['build'])
        self.assertEqual(evidence.classify('ls', declared), [])


class PushGate(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo()
        helpers.commit(self.repo, 'base', signoff=True)
        helpers.git(self.repo, 'branch', 'origin/rolling')
        helpers.git(self.repo, 'checkout', '-q', '-b', 'feature')
        helpers.commit(self.repo, 'work', signoff=True)

    def check(self, cmd):
        return guard.guard(cmd, OSRA, IDS, cwd=self.repo)

    def test_push_blocked_without_evidence(self):
        d = self.check('git push -u origin feature')
        self.assertFalse(d.allowed)
        self.assertEqual(d.gate, 'G2')
        self.assertIn('build and test', d.reason)

    def test_push_allowed_with_evidence(self):
        evidence.run_and_record(['true'], self.repo)  # not build or test
        self.assertFalse(self.check('git push').allowed)
        # Fake build and test commands that exist on every system.
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        self.assertIn('test', self.check('git push').reason)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        self.assertTrue(self.check('git push origin feature').allowed)

    def test_push_blocked_by_unsigned_commit(self):
        helpers.commit(self.repo, 'oops no signoff')
        d = self.check('git push')
        self.assertFalse(d.allowed)
        self.assertIn('G1', d.reason)

    def test_dry_run_and_delete_allowed(self):
        self.assertTrue(self.check('git push --dry-run').allowed)
        self.assertTrue(self.check('git push origin --delete old').allowed)


class CheckPush(unittest.TestCase):
    """G2 without a ``git push``, for a program that pushes in place of the agent."""

    def setUp(self):
        self.repo = helpers.new_repo()
        helpers.commit(self.repo, 'base', signoff=True)
        helpers.git(self.repo, 'branch', 'origin/rolling')
        helpers.git(self.repo, 'checkout', '-q', '-b', 'feature')
        helpers.commit(self.repo, 'work', signoff=True)

    def cli(self, *argv, stdin=''):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch('sys.stdin', io.StringIO(stdin)):
            code = cli.main(['--cwd', self.repo, '--profile', 'osra-ros2', '--json', *argv])
        return code, json.loads(out.getvalue())

    def test_report_names_every_problem(self):
        helpers.commit(self.repo, 'oops no signoff')
        report = guard.check_push(OSRA, IDS, self.repo)
        self.assertFalse(report.ok)
        errors = [f for f in report.findings if f.level == 'error']
        self.assertEqual(sorted({f.gate for f in errors}), ['G1', 'G2'])
        missing = next(f for f in errors if f.gate == 'G2')
        self.assertIn('build and test', missing.message)
        self.assertIn('verify-plan', missing.fix)

    def test_passes_with_signed_commits_and_evidence(self):
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        report = guard.check_push(OSRA, IDS, self.repo)
        self.assertTrue(report.ok, report.format_text())
        notes = ' '.join(f.message for f in report.findings)
        self.assertIn('colcon build', notes)
        self.assertIn('colcon test', notes)

    def test_a_change_after_the_evidence_fails_again(self):
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        Path(self.repo, 'file.txt').write_text('changed after the test\n')
        self.assertFalse(guard.check_push(OSRA, IDS, self.repo).ok)

    def test_agrees_with_the_guard_on_git_push(self):
        def decided():
            return guard.guard('git push', OSRA, IDS, cwd=self.repo).allowed
        self.assertEqual(decided(), guard.check_push(OSRA, IDS, self.repo).ok)
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        self.assertEqual(decided(), guard.check_push(OSRA, IDS, self.repo).ok)
        self.assertTrue(decided())

    def test_command_line_exit_code_and_json(self):
        code, data = self.cli('check-push')
        self.assertEqual(code, cli.FAIL)
        self.assertFalse(data['ok'])
        self.assertIn('G2', [f['gate'] for f in data['findings'] if f['level'] == 'error'])
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        code, data = self.cli('check-push')
        self.assertEqual(code, cli.PASS)
        self.assertTrue(data['ok'])

    def test_base_can_be_named(self):
        report = guard.check_push(OSRA, IDS, self.repo, base='HEAD')
        self.assertIn('no commits between', report.format_text())

    def test_pr_body_from_standard_input(self):
        template = str(helpers.FIXTURES / 'ros2_PULL_REQUEST_TEMPLATE.md')
        code, data = self.cli('check-pr-body', '-', '--template', template, stdin='')
        self.assertEqual(code, cli.FAIL)
        self.assertFalse(data['ok'])
        code, data = self.cli('check-pr-body', '-', '--template', template, '--draft',
                              stdin=Path(template).read_text())
        self.assertIn('G4', [f['gate'] for f in data['findings']])


class Claims(unittest.TestCase):

    def test_find_claims(self):
        kinds = {k for k, _ in claims.find_claims(
            'I ran the suite and all tests pass. The build succeeded and lint is clean.')}
        self.assertEqual(kinds, {'test', 'build', 'lint'})
        self.assertEqual(claims.find_claims('You should make sure the tests pass before pushing.'), [])
        self.assertEqual(claims.find_claims('Two tests fail on this branch.'), [])

    def test_check_claims_against_ledger(self):
        repo = helpers.new_repo()
        helpers.commit(repo, 'base', signoff=True)
        report = claims.check_claims('All tests pass now.', repo)
        self.assertTrue(any(f.level == WARNING and 'no successful test' in f.message
                            for f in report.findings))
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], repo)
        self.assertEqual(claims.check_claims('All tests pass now. Lint is clean.', repo).findings, [])


class Lint(unittest.TestCase):

    def test_builtin_checks(self):
        repo = helpers.new_repo()
        cpp = Path(repo, 'a.cpp')
        cpp.write_text('int x;\n' + 'x' * 120 + '\n\tint y;\n')
        report = lint.lint_file(str(cpp), repo)
        msgs = [f.message for f in report.findings if f.level == WARNING]
        self.assertTrue(any('over 100 columns' in m for m in msgs))
        self.assertTrue(any('tabs' in m for m in msgs))
        doc = Path(repo, 'README.md')
        doc.write_text('# Title\n\nOne sentence. Two sentences here.\n\n```\ncode. Not checked.\n```\n')
        report = lint.lint_file(str(doc), repo)
        self.assertTrue(any('one sentence per line' in f.message for f in report.findings))
        doc.write_text('## 1. Gather the facts\n\n1. One item.\n2. Another item.\n')
        self.assertEqual(lint.lint_file(str(doc), repo).findings, [])
        self.assertIsNone(lint.kind_of('x.unknown'))
        self.assertEqual(lint.kind_of('CMakeLists.txt'), 'cmake')


class StopHook(unittest.TestCase):

    def test_stop_hook_advises(self):
        repo = helpers.new_repo()
        helpers.commit(repo, 'base', signoff=True)
        adapter = helpers.GATE_DIR.parent / 'adapters' / 'claude_codex_hook.py'
        payload = {'hook_event_name': 'Stop', 'cwd': repo, 'stop_hook_active': False,
                   'last_assistant_message': 'Done. The build succeeds and all tests pass.'}
        env = dict(os.environ)
        env.pop('ROS2_GATE_PROFILE', None)
        proc = subprocess.run([sys.executable, str(adapter)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out['hookSpecificOutput']['hookEventName'], 'Stop')
        self.assertIn('G7', out['hookSpecificOutput']['additionalContext'])
        payload['stop_hook_active'] = True
        proc = subprocess.run([sys.executable, str(adapter)], input=json.dumps(payload),
                              capture_output=True, text=True, env=env)
        self.assertEqual(proc.stdout.strip(), '')


if __name__ == '__main__':
    unittest.main()
