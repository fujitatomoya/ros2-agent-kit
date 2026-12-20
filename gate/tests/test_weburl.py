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

"""The link to GitHub's pull request form (design section 8.2)."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tests import helpers
from ros2_gate import cli, guard, weburl

OSRA = helpers.load_profile('osra-ros2')
APP = helpers.load_profile('app')
IDS = helpers.identities()
git = helpers.git
UPSTREAM = ('github.com', 'ros2', 'rclcpp')
FORK = ('github.com', 'jane', 'rclcpp')


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class Compose(unittest.TestCase):

    def test_fork_branch_title_and_body(self):
        link = weburl.compose(UPSTREAM, 'rolling', 'fix/timer', 'Fix the timer & more',
                              '## Description\n\nIt was "wrong" #1 100%.\n', FORK)
        self.assertTrue(link.url.startswith(
            'https://github.com/ros2/rclcpp/compare/rolling...jane:fix/timer?quick_pull=1&'))
        self.assertEqual(query(link.url), {
            'quick_pull': '1', 'title': 'Fix the timer & more',
            'body': '## Description\n\nIt was "wrong" #1 100%.\n'})
        self.assertTrue(link.body_included)
        self.assertIsNone(link.note)
        self.assertNotIn(' ', link.url)
        self.assertNotIn('\n', link.url)

    def test_head_forms(self):
        same = weburl.compose(UPSTREAM, 'rolling', 'topic', head_repository=UPSTREAM)
        self.assertIn('/compare/rolling...topic?', same.url)
        renamed = weburl.compose(UPSTREAM, 'rolling', 'topic',
                                 head_repository=('github.com', 'jane', 'my-rclcpp'))
        self.assertIn('/compare/rolling...jane:my-rclcpp:topic?', renamed.url)
        given = weburl.compose(UPSTREAM, 'rolling', 'bob:topic', head_repository=FORK)
        self.assertIn('/compare/rolling...bob:topic?', given.url)
        odd = weburl.compose(UPSTREAM, 'rolling', 'fix #1?x', head_repository=UPSTREAM)
        self.assertIn('/compare/rolling...fix%20%231%3Fx?', odd.url)

    def test_a_long_body_stays_in_its_file(self):
        link = weburl.compose(UPSTREAM, 'rolling', 'topic', 'Title', 'word ' * 4000, FORK)
        self.assertFalse(link.body_included)
        self.assertLessEqual(len(link.url), weburl.MAX_URL)
        self.assertEqual(query(link.url), {'quick_pull': '1', 'title': 'Title'})
        self.assertIn('too long', link.note)


class FromRepository(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo()
        git(self.repo, 'remote', 'add', 'upstream', 'https://github.com/ros2/rclcpp.git')
        git(self.repo, 'remote', 'add', 'origin', 'git@github.com:jane/rclcpp.git')
        helpers.commit(self.repo, 'base', signoff=True)
        git(self.repo, 'update-ref', 'refs/remotes/upstream/rolling', 'refs/heads/rolling')
        git(self.repo, 'checkout', '-q', '-b', 'fix/timer')
        helpers.commit(self.repo, 'work', signoff=True)
        self.prof = helpers.load_profile('osra-ros2')
        self.prof.matched_remote = 'github.com/ros2/rclcpp'

    def test_everything_is_read_from_git(self):
        link = weburl.build(self.prof, self.repo)
        self.assertEqual((link.repository, link.base, link.head),
                         ('ros2/rclcpp', 'rolling', 'jane:fix/timer'))
        self.assertFalse(link.body_included)

    def test_the_packet_is_the_default_body(self):
        packet = Path(self.repo, weburl.DEFAULT_BODY)
        packet.parent.mkdir()
        packet.write_text('## Description\n\nWritten by hand.\n')
        link = weburl.build(self.prof, self.repo, title='Fix the timer')
        self.assertEqual(query(link.url)['body'], '## Description\n\nWritten by hand.\n')
        self.assertEqual(link.title, 'Fix the timer')

    def test_the_branch_name_on_the_remote_wins(self):
        git(self.repo, 'update-ref', 'refs/remotes/origin/timer-fix', 'HEAD')
        git(self.repo, 'config', 'branch.fix/timer.remote', 'origin')
        git(self.repo, 'config', 'branch.fix/timer.merge', 'refs/heads/timer-fix')
        git(self.repo, 'config', 'push.default', 'upstream')
        self.assertEqual(weburl.build(self.prof, self.repo).head, 'jane:timer-fix')

    def test_the_default_branch_when_the_profile_names_none(self):
        git(self.repo, 'update-ref', 'refs/remotes/upstream/main', 'refs/heads/rolling')
        git(self.repo, 'symbolic-ref', 'refs/remotes/upstream/HEAD', 'refs/remotes/upstream/main')
        self.assertEqual(weburl.build(APP, self.repo).base, 'main')

    def test_what_cannot_be_found_is_named(self):
        git(self.repo, 'checkout', '-q', '--detach')
        with self.assertRaisesRegex(ValueError, '--head'):
            weburl.build(self.prof, self.repo)
        bare = helpers.new_repo()
        helpers.commit(bare, 'base', signoff=True)
        with self.assertRaisesRegex(ValueError, '--repo'):
            weburl.build(OSRA, bare)

    def test_gh_pr_create_options(self):
        tokens = guard.segments('gh pr create --base jazzy -H bob:topic --title "A b" '
                                '--body-file=body.md -R ros2/rcl --draft')[0]
        self.assertEqual(weburl.gh_pr_create_options(tokens), {
            'base': 'jazzy', 'head': 'bob:topic', 'title': 'A b', 'body_file': 'body.md',
            'repo': 'ros2/rcl'})
        for other in ('gh pr edit 1 --title x', 'gh pr view 1', 'gh issue create -t x'):
            self.assertIsNone(weburl.gh_pr_create_options(guard.segments(other)[0]), other)

    def test_the_guard_attaches_the_link_to_a_held_pull_request(self):
        Path(self.repo, 'body.md').write_text('By hand.\n')
        d = guard.guard('git status && gh pr create --title "Fix it" --body-file body.md',
                        self.prof, IDS, cwd=self.repo)
        self.assertTrue(d.needs_confirmation)
        self.assertEqual(query(d.web_url), {'quick_pull': '1', 'title': 'Fix it',
                                            'body': 'By hand.\n'})
        self.assertIn('/ros2/rclcpp/compare/rolling...jane:fix/timer?', d.web_url)
        self.assertIn(d.web_url, d.hand_over())
        self.assertEqual(d.to_dict()['web_url'], d.web_url)

    def test_no_link_for_what_is_not_a_new_pull_request(self):
        for cmd in ('gh pr comment 1 -b hi', 'gh pr edit 1 --title x', 'gh issue create -t x',
                    'gh pr merge 1'):
            d = guard.guard(cmd, self.prof, IDS, cwd=self.repo)
            self.assertFalse(d.allowed, cmd)
            self.assertIsNone(d.web_url, cmd)
            self.assertEqual(d.hand_over(), '', cmd)
        allowed = guard.guard('gh pr create --fill', APP, IDS, cwd=self.repo)
        self.assertTrue(allowed.allowed)

    def test_command_line(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['--cwd', self.repo, '--profile', 'osra-ros2', 'pr-url',
                             '--title', 'Fix it'])
        self.assertEqual(code, cli.PASS)
        self.assertIn('/compare/rolling...jane:fix/timer?quick_pull=1&title=Fix%20it',
                      out.getvalue())
        self.assertIn('presses "Create pull request"', err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(['--cwd', self.repo, '--profile', 'osra-ros2', '--json', 'pr-url'])
        self.assertEqual(json.loads(out.getvalue())['head'], 'jane:fix/timer')
        git(self.repo, 'checkout', '-q', '--detach')
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(['--cwd', self.repo, 'pr-url']), cli.USAGE)


if __name__ == '__main__':
    unittest.main()
