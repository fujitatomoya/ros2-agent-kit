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

"""G9: the size of a change, the split it suggests, and the gate on a pull request."""

import contextlib
import copy
import io
import json
import unittest
from pathlib import Path

from tests import helpers
from ros2_gate import cli, gitinfo, guard, profile as profile_mod, size

IDS = helpers.identities()
# The app profile names no target branch, so the command names the base of the pull request.
CREATE = 'gh pr create --fill --base rolling'
PACKAGE = '<package format="3"><name>{name}</name>{depends}</package>\n'


def profile(pull_request='confirm', advise=20, limit=50, base='osra-ros2'):
    """A profile with small numbers, so a test repository does not need a thousand lines."""
    data = copy.deepcopy(helpers.load_profile(base).data)
    data['rules']['change_size'] = {'pull_request': pull_request, 'advise_lines': advise,
                                    'limit_lines': limit}
    return profile_mod.Profile(base, data, reason='test')


def write(repo, rel, lines, word='line'):
    path = Path(repo, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(''.join(f'{word} {i}\n' for i in range(lines)))


def commit_all(repo, message='change'):
    helpers.git(repo, 'add', '-A')
    helpers.git(repo, 'commit', '-q', '-s', '-m', message)


def new_repo():
    """Two packages on ``rolling``, demo_core depending on demo_msgs, and a topic branch."""
    repo = helpers.new_repo(remote='git@github.com:ros2/demo.git')
    Path(repo, 'msgs').mkdir()
    Path(repo, 'msgs', 'package.xml').write_text(PACKAGE.format(name='demo_msgs', depends=''))
    Path(repo, 'core').mkdir()
    Path(repo, 'core', 'package.xml').write_text(
        PACKAGE.format(name='demo_core', depends='<depend>demo_msgs</depend>'))
    write(repo, 'core/src/node.cpp', 10)
    write(repo, 'core/include/demo_core/node.hpp', 10)
    Path(repo, '.gitattributes').write_text('core/generated/** linguist-generated\n')
    commit_all(repo, 'base')
    helpers.git(repo, 'switch', '-q', '-c', 'topic')
    return repo


class Measure(unittest.TestCase):

    def setUp(self):
        self.repo = new_repo()

    def measure(self, **kwargs):
        return size.measure(profile(), self.repo, **kwargs)

    def test_counts_added_and_removed_lines_by_kind_and_package(self):
        write(self.repo, 'core/src/node.cpp', 4)                  # 6 removed
        write(self.repo, 'core/src/extra.cpp', 30)                # 30 added
        write(self.repo, 'core/test/test_node.cpp', 12)
        write(self.repo, 'msgs/msg/Status.msg', 3)
        write(self.repo, 'README.md', 5)
        commit_all(self.repo)
        m = self.measure(target='HEAD')
        self.assertEqual(m.base_ref, 'rolling')
        self.assertEqual((m.lines, m.added, m.removed, len(m.files)), (56, 50, 6, 5))
        self.assertEqual(m.by_kind(), {'code': 39, 'tests': 12, 'documentation': 5})
        # demo_core depends on demo_msgs, so demo_msgs comes first although c sorts before m.
        self.assertEqual(m.by_package(), [('demo_msgs', 3), ('demo_core', 48),
                                          (size.OUTSIDE, 5)])
        self.assertEqual([f.path for f in m.api_files], ['msgs/msg/Status.msg'])
        self.assertEqual(size.summary(m), '56 lines in 5 files across 2 packages '
                                          '(code 39, tests 12, documentation 5)')

    def test_moves_generated_vendored_and_binary_files_are_not_counted(self):
        helpers.git(self.repo, 'mv', 'core/src/node.cpp', 'core/src/renamed.cpp')
        write(self.repo, 'core/generated/big.cpp', 500)           # .gitattributes
        write(self.repo, 'core/third_party/lib.c', 500)
        write(self.repo, 'package-lock.json', 500)
        Path(self.repo, 'core/logo.png').write_bytes(b'\x89PNG\0\0' * 50)
        write(self.repo, 'core/src/real.cpp', 7)
        commit_all(self.repo)
        m = self.measure(target='HEAD')
        self.assertEqual((m.lines, m.moved), (7, 1))
        self.assertEqual(sorted(m.skipped), ['core/generated/big.cpp', 'core/logo.png',
                                             'core/third_party/lib.c', 'package-lock.json'])
        self.assertIn('the 1 file move first, on their own', size.split_hint(m))

    def test_working_tree_staged_changes_and_commits_are_three_targets(self):
        write(self.repo, 'core/src/committed.cpp', 5)
        commit_all(self.repo)
        write(self.repo, 'core/src/staged.cpp', 7)
        helpers.git(self.repo, 'add', 'core/src/staged.cpp')
        write(self.repo, 'core/src/node.cpp', 12)                 # tracked, not staged: 2 added
        write(self.repo, 'core/src/untracked.cpp', 11)
        write(self.repo, 'build/output.cpp', 900)                 # colcon output
        self.assertEqual(self.measure(target='HEAD').lines, 5)
        self.assertEqual(self.measure(target=size.INDEX).lines, 12)
        self.assertEqual(self.measure(target=size.TRACKED).lines, 14)
        self.assertEqual(self.measure().lines, 25)

    def test_public_headers_interfaces_and_new_packages_are_named(self):
        write(self.repo, 'core/include/demo_core/node.hpp', 4)    # 6 lines removed from the API
        write(self.repo, 'core/src/detail/private.hpp', 9)        # not under include/
        Path(self.repo, 'extra').mkdir()
        Path(self.repo, 'extra', 'package.xml').write_text(
            PACKAGE.format(name='demo_extra', depends=''))
        commit_all(self.repo)
        m = self.measure(target='HEAD')
        self.assertEqual([f.path for f in m.api_files], ['core/include/demo_core/node.hpp'])
        self.assertEqual(m.new_packages, ['demo_extra'])
        messages = [f.message for f in size.report(m, size.limits(profile(), self.repo)).findings]
        self.assertTrue(any('1 public header or interface file' in t and 'removes 6 lines' in t
                            for t in messages), messages)
        self.assertTrue(any('adds the package demo_extra' in t for t in messages), messages)

    def test_an_explicit_base_and_a_missing_one(self):
        write(self.repo, 'core/src/a.cpp', 5)
        commit_all(self.repo)
        first = helpers.git(self.repo, 'rev-parse', 'HEAD').strip()
        write(self.repo, 'core/src/b.cpp', 9)
        commit_all(self.repo)
        self.assertEqual(self.measure(base=first, target='HEAD').lines, 9)
        with self.assertRaises(gitinfo.GitError):
            self.measure(base='no-such-branch')
        # Without the target branch of the profile and without a default branch: no base.
        helpers.git(self.repo, 'branch', '-m', 'rolling', 'elsewhere')
        self.assertIsNone(self.measure())
        # The base of the pull request wins over the target of the profile.
        self.assertEqual(self.measure(wanted='elsewhere', target='HEAD').base_ref, 'elsewhere')


class Limits(unittest.TestCase):

    def setUp(self):
        self.repo = new_repo()

    def declare(self, text):
        Path(self.repo, '.ros2-gate.json').write_text(text)
        commit_all(self.repo, 'declare')

    def test_the_shipped_profiles_confirm_a_pull_request_over_1000_lines(self):
        for name in ('osra-ros2', 'generic-dco', 'app'):
            found = size.limits(helpers.load_profile(name))
            self.assertEqual((found.mode, found.advise, found.limit), ('confirm', 500, 1000))
            self.assertEqual(found.source, f'profile {name}')
        self.assertEqual([size.level(n, found) for n in (500, 501, 1000, 1001)],
                         ['ok', 'advise', 'advise', 'limit'])

    def test_a_profile_without_the_rule_allows_and_an_unknown_mode_denies(self):
        plain = profile_mod.Profile('old', {'rules': {}})
        self.assertEqual(size.mode(plain), 'allow')
        self.assertEqual(size.level(10 ** 6, size.limits(plain)), 'ok')
        self.assertEqual(size.mode(profile(pull_request='confrim')), 'deny')

    def test_the_repository_replaces_the_numbers_on_its_base_branch_only(self):
        helpers.git(self.repo, 'switch', '-q', 'rolling')
        self.declare('{"change_size": {"advise_lines": 200, "limit_lines": null}}')
        helpers.git(self.repo, 'switch', '-q', 'topic')
        helpers.git(self.repo, 'merge', '-q', 'rolling')
        found = size.limits(profile(), self.repo, 'rolling')
        self.assertEqual((found.advise, found.limit), (200, None))
        self.assertEqual(found.source, '.ros2-gate.json on the base branch')
        self.assertEqual(found.mode, 'confirm')     # the mode stays the profile's
        # A branch cannot raise its own limit: the file is read from the base commit.
        self.declare('{"change_size": {"advise_lines": 9000, "limit_lines": 9000}}')
        self.assertEqual(size.limits(profile(), self.repo, 'rolling').advise, 200)

    def test_a_broken_declaration_is_ignored_with_a_note(self):
        self.declare('[1, 2]')
        found = size.limits(profile(), self.repo, 'HEAD')
        self.assertEqual((found.advise, found.limit), (20, 50))
        self.assertIn('not a JSON object', found.notes[0])
        self.declare('{"change_size": {"limit_lines": "many", "advise_lines": true}}')
        found = size.limits(profile(), self.repo, 'HEAD')
        self.assertEqual((found.advise, found.limit), (None, None))


class Gate(unittest.TestCase):
    """G9 at ``gh pr create`` and at the commit that crosses a number."""

    def setUp(self):
        self.repo = new_repo()

    def check(self, command, prof=None):
        return guard.guard(command, prof or profile(), IDS, cwd=self.repo)

    def grow(self, lines, name='core/src/grow.cpp'):
        write(self.repo, name, lines)
        write(self.repo, 'msgs/msg/Grow.msg', 2)
        commit_all(self.repo)

    def test_a_small_pull_request_is_left_to_the_other_gates(self):
        self.grow(30)
        d = self.check('gh pr create --fill')
        self.assertEqual((d.decision, d.gate), (guard.ASK, 'G3'))
        self.assertTrue(self.check(CREATE, profile(base='app')).allowed)

    def test_a_large_pull_request_needs_the_humans_confirmation(self):
        self.grow(60)
        d = self.check(CREATE, profile(base='app'))
        self.assertEqual((d.decision, d.gate), (guard.ASK, 'G9'))
        self.assertIn('62 lines in 2 files across 2 packages against rolling, over the 50 lines '
                      'that profile app sets as the limit', d.reason)
        self.assertIn('one pull request per package in the order they build: demo_msgs (2), '
                      'then demo_core (60)', d.reason)
        self.assertIn('it changes 1 public header or interface file (msgs/msg/Grow.msg)',
                      d.reason)
        self.assertIn('the human confirms it', d.reason)
        # Under osra-ros2 the submission is confirmed anyway: one prompt carries both reasons.
        both = self.check('gh pr create --fill')
        self.assertEqual((both.decision, both.gate), (guard.ASK, 'G9, G3'))
        # Reading and editing a pull request is not measured.
        for command in ('gh pr view 1', 'gh pr edit 1 --title x', 'gh pr list'):
            self.assertNotIn('G9', self.check(command).gate or '', command)

    def test_deny_blocks_and_allow_and_old_profiles_do_nothing(self):
        self.grow(60)
        d = self.check(CREATE, profile('deny', base='app'))
        self.assertEqual((d.decision, d.gate), (guard.BLOCK, 'G9'))
        self.assertTrue(self.check(CREATE, profile('allow', base='app')).allowed)
        old = profile(base='app')
        del old.data['rules']['change_size']
        self.assertTrue(self.check(CREATE, old).allowed)
        # Without a base branch to compare with, nothing is measured and nothing is stopped.
        self.assertTrue(self.check('gh pr create --fill', profile('deny', base='app')).allowed)

    def test_the_base_and_the_head_of_the_command_are_measured(self):
        self.grow(60)
        helpers.git(self.repo, 'branch', 'release', 'HEAD')
        helpers.git(self.repo, 'switch', '-q', '-c', 'small', 'rolling')
        write(self.repo, 'core/src/small.cpp', 3)
        commit_all(self.repo)
        app = profile(base='app')
        self.assertTrue(self.check(CREATE, app).allowed)
        self.assertEqual(self.check(CREATE + ' --head me:topic', app).gate, 'G9')
        self.assertEqual(self.check('gh pr create -B rolling -H topic', app).gate, 'G9')
        # Against a base that already holds the large change, the branch topic adds nothing.
        self.assertTrue(self.check('gh pr create --head topic --base release', app).allowed)

    def test_uncommitted_work_is_not_part_of_the_pull_request(self):
        write(self.repo, 'core/src/untracked.cpp', 400)
        self.assertTrue(self.check(CREATE, profile(base='app')).allowed)

    def test_outside_a_repository_nothing_is_measured(self):
        d = guard.guard(CREATE, profile(base='app'), IDS, cwd='/')
        self.assertTrue(d.allowed)

    def stage(self, lines, name):
        write(self.repo, name, lines)
        helpers.git(self.repo, 'add', '-A')
        return self.check('git commit -s -m grow')

    def test_the_commit_that_crosses_a_number_carries_a_note_once(self):
        d = self.stage(15, 'core/src/a.cpp')
        self.assertTrue(d.allowed)
        self.assertIsNone(d.advice)
        commit_all(self.repo)
        d = self.stage(15, 'core/src/b.cpp')            # 30 lines: past 20
        self.assertTrue(d.allowed)
        self.assertEqual(d.gate, 'G9')
        self.assertIn('with this commit the branch is 30 lines in 2 files against rolling, '
                      'past the 20 lines from which profile osra-ros2 suggests a split', d.advice)
        self.assertIn('Tell the human now', d.advice)
        commit_all(self.repo)
        self.assertIsNone(self.stage(5, 'core/src/c.cpp').advice)   # 35: nothing new to say
        commit_all(self.repo)
        d = self.stage(30, 'core/src/d.cpp')            # 65: past 50
        self.assertIn('past the 50 lines that profile osra-ros2 sets as the limit of a pull '
                      'request; G9 asks the human to confirm one of this size', d.advice)
        self.assertEqual(d.to_dict()['advice'], d.advice)

    def test_commit_all_counts_the_tracked_files_and_a_block_wins_over_a_note(self):
        write(self.repo, 'core/src/node.cpp', 40)       # tracked and not staged: 30 added
        self.assertIsNone(self.check('git commit -s -m x').advice)
        self.assertIn('30 lines', self.check('git commit -a -s -m x').advice)
        self.assertIn('30 lines', self.check('git commit -sam x').advice)
        blocked = self.check('git commit -a -m unsigned')
        self.assertEqual((blocked.decision, blocked.gate), (guard.BLOCK, 'G1'))
        self.assertIsNone(blocked.advice)
        # The note travels with a compound command line.
        self.assertIn('30 lines', self.check('git add -u && git commit -a -s -m x').advice)


class Command(unittest.TestCase):

    def setUp(self):
        self.repo = new_repo()

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(['--cwd', self.repo, '--profile', 'osra-ros2'] + list(argv))
        return code, out.getvalue()

    def test_check_size_prints_the_numbers_and_passes_within_the_limit(self):
        write(self.repo, 'core/src/new.cpp', 8)
        write(self.repo, 'msgs/msg/New.msg', 2)
        code, out = self.run_cli('check-size')
        self.assertEqual(code, cli.PASS)
        self.assertIn('; measured: the working tree', out)
        self.assertIn('changed: 10 lines (10 added, 0 removed) in 2 files', out)
        self.assertIn('by package, in the order they build: demo_msgs 2, demo_core 8', out)
        self.assertIn('limits (profile osra-ros2): a split is suggested from 500 lines, a pull '
                      'request has a limit of 1000 lines', out)
        self.assertIn('within what profile osra-ros2 takes as reviewable', out)
        self.assertEqual(self.run_cli('check-size', '--head', 'HEAD')[1].count('changed: 0'), 1)

    def test_check_size_warns_over_the_numbers_and_says_where_to_split(self):
        write(self.repo, 'core/src/new.cpp', 600)
        write(self.repo, 'msgs/msg/New.msg', 2)
        code, out = self.run_cli('check-size')
        self.assertEqual(code, cli.PASS)
        self.assertIn('warning (G9): the change is 602 lines, over the 500 from which profile '
                      'osra-ros2 suggests a split', out)
        self.assertIn('one pull request per package in the order they build: demo_msgs (2), '
                      'then demo_core (600)', out)
        write(self.repo, 'core/src/more.cpp', 600)
        code, out = self.run_cli('--json', 'check-size')
        data = json.loads(out)
        self.assertEqual(code, cli.PASS)        # confirm is a warning; only deny fails
        self.assertEqual(data['measurement']['lines'], 1202)
        self.assertEqual(data['limits'], {'pull_request': 'confirm', 'advise_lines': 500,
                                          'limit_lines': 1000, 'source': 'profile osra-ros2'})
        self.assertIn('over the 1000 that profile osra-ros2 sets as the limit',
                      data['findings'][0]['message'])
        self.assertIn('the human confirms a pull request of this size',
                      data['findings'][0]['fix'])

    def test_check_size_without_a_base_and_with_a_wrong_one(self):
        helpers.git(self.repo, 'switch', '-q', '--detach')
        helpers.git(self.repo, 'branch', '-D', 'rolling')
        code, out = self.run_cli('check-size')
        self.assertEqual(code, cli.PASS)
        self.assertIn('cannot determine a base branch', out)
        self.assertEqual(self.run_cli('check-size', '--base', 'nowhere')[0], cli.USAGE)

    def test_guard_prints_the_note_of_an_allowed_commit(self):
        write(self.repo, 'core/src/new.cpp', 600)
        helpers.git(self.repo, 'add', '-A')
        code, out = self.run_cli('guard', '--', 'git', 'commit', '-s', '-m', 'x')
        self.assertEqual(code, cli.PASS)
        self.assertTrue(out.startswith('allow\nnote (G9, advisory): with this commit the branch is 600'), out)


if __name__ == '__main__':
    unittest.main()
