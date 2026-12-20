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

import datetime
import tempfile
import unittest

from tests import helpers
from ros2_gate import guard, profile as profile_mod

DAY = datetime.date(2026, 12, 9)  # Kilted reached end of life on 2026-11-30
OSRA = helpers.load_profile('osra-ros2')
APP = helpers.load_profile('app')
DCO = helpers.load_profile('generic-dco')
IDS = helpers.identities()


class Segments(unittest.TestCase):

    def test_splits_compound_commands(self):
        segs = guard.segments('colcon build && git commit -s -m "a b" ; gh pr view 1 | cat')
        self.assertEqual(segs, [['colcon', 'build'], ['git', 'commit', '-s', '-m', 'a b'],
                                ['gh', 'pr', 'view', '1'], ['cat']])

    def test_unbalanced_quotes_do_not_crash(self):
        self.assertEqual(guard.segments('git commit -m "oops'), [['git', 'commit', '-m', '"oops']])


class GhPosting(unittest.TestCase):

    # A directory outside any repository: G9 measures the branch around the command, and these
    # tests are about G3 alone, whatever branch the test run itself is on.
    nowhere = tempfile.mkdtemp(prefix='ros2gate-norepo-')

    def check(self, cmd, prof=OSRA):
        return guard.guard(cmd, prof, IDS, cwd=self.nowhere)

    def test_read_only_gh_allowed(self):
        for cmd in ('gh pr view 123', 'gh pr list', 'gh pr diff 1', 'gh issue view 5',
                    'gh pr checkout 7', 'gh api repos/ros2/rclcpp/pulls/1', 'gh auth status'):
            self.assertTrue(self.check(cmd).allowed, cmd)

    def test_submission_needs_confirmation(self):
        for cmd in ('gh pr create --title x', 'gh issue create', 'gh pr edit 1 --body y',
                    'gh pr merge 1', 'gh pr close 1', 'gh issue close 3',
                    'gh api repos/o/r/issues -f title=x',
                    'gh api graphql -f query="mutation { x }"'):
            d = self.check(cmd)
            self.assertEqual(d.decision, guard.ASK, cmd)
            self.assertTrue(d.needs_confirmation, cmd)
            self.assertFalse(d.allowed, cmd)
            self.assertEqual(d.gate, 'G3', cmd)
            self.assertIn('confirm', d.reason, cmd)

    def test_discussion_blocked(self):
        for cmd in ('gh pr comment 1 -b hi', 'gh pr review 1 --approve',
                    'gh issue comment 2 -b x', 'gh pr close 1 --comment done',
                    'gh issue close 2 -c bye', 'gh issue reopen 2 --comment=again',
                    'gh api -X POST repos/o/r/issues/1/comments -f body=hi',
                    'gh api -X POST repos/o/r/pulls/1/reviews -f event=APPROVE',
                    'gh api graphql -f query="mutation { addComment(input: {}) { id } }"'):
            d = self.check(cmd)
            self.assertEqual(d.decision, guard.BLOCK, cmd)
            self.assertFalse(d.needs_confirmation, cmd)
            self.assertEqual(d.gate, 'G3', cmd)

    def test_nested_shell_is_inspected(self):
        d = self.check('bash -c "gh issue create -t x"')
        self.assertTrue(d.needs_confirmation)
        self.assertEqual(d.command, 'gh issue create -t x')
        self.assertEqual(self.check('sh -c "gh pr comment 1 -b x"').decision, guard.BLOCK)

    def test_compound_command_blocked_on_any_segment(self):
        d = self.check('colcon build && gh pr comment 1 -b done')
        self.assertFalse(d.allowed)
        self.assertEqual(d.command, 'gh pr comment 1 -b done')

    def test_block_wins_over_confirmation(self):
        d = self.check('gh pr create --fill && gh pr comment 1 -b done')
        self.assertEqual(d.decision, guard.BLOCK)
        self.assertEqual(d.command, 'gh pr comment 1 -b done')
        d = self.check('gh pr create --fill && git status')
        self.assertTrue(d.needs_confirmation)
        self.assertEqual(d.command, 'gh pr create --fill')

    def test_upstream_ci_tool_comment_is_not_a_gh_post(self):
        # ros-ci-for-pr -c posts the tool's own badges after the human confirmed the command
        # in the ci-trigger skill; G3 covers gh only, and gets no exception for the same block
        # sent through gh.
        cmd = 'ros-ci-for-pr --target rolling --pulls ros2/rclcpp#3451 --packages rclcpp --build -c'
        for prof in (OSRA, APP, DCO):
            self.assertTrue(self.check(cmd, prof).allowed, prof.id)
        later = 'gh pr comment 3451 --repo ros2/rclcpp --body-file ci_comment.md'
        self.assertEqual(self.check(later).decision, guard.BLOCK)
        self.assertTrue(self.check(later, APP).allowed)

    def test_app_profile_allows_posting(self):
        for cmd in ('gh pr create', 'gh pr comment 1 -b hi'):
            self.assertTrue(self.check(cmd, APP).allowed, cmd)
            self.assertTrue(self.check(cmd, DCO).allowed, cmd)

    def test_profile_modes(self):
        def prof(**authorship):
            return profile_mod.Profile('custom', {'rules': {'authorship': authorship}})
        deny = prof(agent_submission='deny', agent_discussion='deny')
        self.assertEqual(self.check('gh pr create', deny).decision, guard.BLOCK)
        both = prof(agent_submission='confirm', agent_discussion='confirm')
        self.assertTrue(self.check('gh pr comment 1 -b hi', both).needs_confirmation)
        # A profile from before the split, and a misspelled value, both fail closed.
        legacy = prof(agent_may_post=False)
        self.assertEqual(self.check('gh pr create', legacy).decision, guard.BLOCK)
        self.assertEqual(self.check('gh pr comment 1 -b hi', legacy).decision, guard.BLOCK)
        self.assertTrue(self.check('gh pr create', prof(agent_may_post=True)).allowed)
        typo = prof(agent_submission='confrim')
        self.assertEqual(self.check('gh pr create', typo).decision, guard.BLOCK)


class GitCommit(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo()

    def check(self, cmd, prof=OSRA):
        return guard.guard(cmd, prof, IDS, cwd=self.repo)

    def test_signoff_required(self):
        self.assertFalse(self.check('git commit -m "x"').allowed)
        self.assertEqual(self.check('git commit -m "x"').gate, 'G1')
        for cmd in ('git commit -s -m x', 'git commit -sm x', 'git commit -asm "x y"',
                    'git commit --signoff', 'git commit -a --signoff -m x',
                    'git commit -m "x" -s'):
            self.assertTrue(self.check(cmd).allowed, cmd)

    def test_message_with_signoff_text_is_enough(self):
        msg = 'git commit -m "Fix\n\nSigned-off-by: Jane Developer <jane@example.com>"'
        self.assertTrue(self.check(msg).allowed)

    def test_no_signoff_flag_blocked(self):
        self.assertFalse(self.check('git commit -s --no-signoff -m x').allowed)

    def test_no_verify_blocked(self):
        d = self.check('git commit -s -m x --no-verify')
        self.assertFalse(d.allowed)
        self.assertIn('bypass', d.reason)
        self.assertFalse(self.check('git commit -sn -m x').allowed)

    def test_amend_no_edit_checks_head(self):
        helpers.commit(self.repo, 'signed', signoff=True)
        self.assertTrue(self.check('git commit --amend --no-edit').allowed)
        helpers.commit(self.repo, 'unsigned')
        self.assertFalse(self.check('git commit --amend --no-edit').allowed)
        self.assertTrue(self.check('git commit --amend --no-edit -s').allowed)

    def test_agent_identity_blocked(self):
        d = self.check('git -c user.name=Claude -c user.email=noreply@anthropic.com commit -s -m x')
        self.assertFalse(d.allowed)
        self.assertIn('agent identity', d.reason)
        d = self.check('git commit -s -m x --author="Claude <noreply@anthropic.com>"')
        self.assertFalse(d.allowed)
        agent_repo = helpers.new_repo(name='Claude', email='noreply@anthropic.com')
        self.assertFalse(guard.guard('git commit -s -m x', OSRA, IDS, cwd=agent_repo).allowed)

    def test_other_git_commands_allowed(self):
        for cmd in ('git status', 'git push --dry-run', 'git log --oneline', 'git add -A',
                    'git -C /tmp status', 'git rebase -i HEAD~2'):
            self.assertTrue(self.check(cmd).allowed, cmd)

    def test_app_profile_commit_without_signoff(self):
        self.assertTrue(self.check('git commit -m x', APP).allowed)

    def test_generic_dco_requires_signoff(self):
        self.assertFalse(self.check('git commit -m x', DCO).allowed)

    def test_non_git_commands_untouched(self):
        for cmd in ('colcon build --symlink-install', 'rm -rf build', 'ls', ''):
            self.assertTrue(self.check(cmd).allowed, cmd)


class EndOfLifeTarget(unittest.TestCase):
    """G8: work that targets a distribution past its end of life stops before it starts."""

    def setUp(self):
        self.repo = helpers.new_repo(remote='git@github.com:me/rclcpp.git')
        helpers.git(self.repo, 'remote', 'add', 'upstream', 'https://github.com/ros2/rclcpp.git')

    def check(self, cmd, prof=OSRA, day=DAY):
        return guard.guard(cmd, prof, IDS, cwd=self.repo, today=day)

    def assert_blocked(self, cmd, name, **kwargs):
        d = self.check(cmd, **kwargs)
        self.assertEqual(d.decision, guard.BLOCK, cmd)
        self.assertEqual(d.gate, 'G8', cmd)
        self.assertIn(f'ROS 2 {name} reached end of life', d.reason, cmd)
        self.assertIn('humble, jazzy, lyrical, rolling', d.reason, cmd)

    def test_new_branch_from_an_eol_distribution_is_blocked(self):
        for cmd in ('git switch -c fix upstream/kilted',
                    'git switch --create fix origin/kilted',
                    'git switch --create=fix origin/kilted',
                    'git switch -C fix kilted',
                    'git checkout -b fix upstream/kilted',
                    'git checkout -B fix refs/remotes/upstream/kilted',
                    'git worktree add -b fix ../wt upstream/kilted',
                    'git branch fix upstream/kilted',
                    'git branch --no-track fix kilted',
                    'git switch -c backport/kilted/fix upstream/kilted',
                    'git fetch upstream && git switch -c fix upstream/kilted',
                    'bash -c "git switch -c fix upstream/kilted"'):
            self.assert_blocked(cmd, 'kilted')
        self.assert_blocked('git checkout -b fix upstream/iron', 'iron')
        self.assert_blocked('git switch -c fix origin/foxy', 'foxy')
        d = self.check('git switch -c fix upstream/kilted')
        self.assertIn('2026-11-30', d.reason)
        self.assertIn('before any work is done', d.reason)

    def test_active_distributions_and_other_commands_are_allowed(self):
        for cmd in ('git switch -c fix upstream/rolling',
                    'git switch -c fix upstream/jazzy',
                    'git checkout -b fix upstream/humble',
                    'git switch -c fix',
                    'git switch -c kilted-notes upstream/rolling',
                    'git switch -c fix fix/kilted',
                    'git switch -c fix backport/kilted/topic',
                    'git switch kilted',
                    'git checkout upstream/kilted',
                    'git switch --detach upstream/kilted',
                    'git worktree add ../wt upstream/kilted',
                    'git branch',
                    'git branch -d kilted',
                    'git branch --list kilted',
                    'git branch -m kilted old',
                    'git log upstream/kilted',
                    'git diff upstream/kilted upstream/lyrical',
                    'git cherry-pick -x abc1234'):
            self.assertTrue(self.check(cmd).allowed, cmd)

    def test_new_branch_from_the_current_eol_branch_is_blocked(self):
        helpers.commit(self.repo, 'first', signoff=True)
        for cmd in ('git switch -c fix', 'git checkout -b fix', 'git branch fix'):
            self.assertTrue(self.check(cmd).allowed, cmd)
        helpers.git(self.repo, 'switch', '-q', '-c', 'kilted')
        for cmd in ('git switch -c fix', 'git checkout -b fix', 'git branch fix',
                    'git worktree add -b fix ../wt'):
            self.assert_blocked(cmd, 'kilted')
        self.assertIn('current branch kilted', self.check('git switch -c fix').reason)
        self.assertTrue(self.check('git switch -c fix upstream/rolling').allowed)

    def test_pull_request_base_is_blocked(self):
        for cmd in ('gh pr create --base kilted --title x',
                    'gh pr create --base=kilted --fill',
                    'gh pr create -B kilted',
                    'gh pr edit 5 --base kilted',
                    'gh api repos/ros2/rclcpp/pulls -f title=x -f head=me:fix -f base=kilted'):
            self.assert_blocked(cmd, 'kilted')

    def test_other_pull_request_commands_keep_their_g3_decision(self):
        for cmd in ('gh pr create --base rolling --title x', 'gh pr create --base jazzy',
                    'gh pr create --base feature/kilted', 'gh pr create --fill',
                    'gh api repos/ros2/rclcpp/pulls -f title=x -f base=rolling'):
            d = self.check(cmd)
            self.assertEqual((d.decision, d.gate), (guard.ASK, 'G3'), cmd)
        for cmd in ('gh pr list --base kilted', 'gh pr view 5', 'gh pr checkout 5'):
            self.assertTrue(self.check(cmd).allowed, cmd)
        self.assertEqual(self.check('gh pr comment 5 -b kilted').gate, 'G3')

    def test_the_date_decides(self):
        self.assertTrue(self.check('git switch -c fix upstream/kilted',
                                   day=datetime.date(2026, 11, 30)).allowed)
        self.assert_blocked('git switch -c fix upstream/kilted', 'kilted',
                            day=datetime.date(2026, 12, 1))
        d = self.check('git switch -c fix upstream/humble', day=datetime.date(2027, 6, 1))
        self.assertEqual((d.decision, d.gate), (guard.BLOCK, 'G8'))
        self.assertIn('jazzy, lyrical, rolling', d.reason)
        self.assertNotIn('humble,', d.reason)

    def test_app_and_dco_profiles_ask_the_human(self):
        for prof in (APP, DCO):
            for cmd in ('git switch -c fix upstream/kilted', 'gh pr create --base kilted'):
                d = self.check(cmd, prof)
                self.assertEqual((d.decision, d.gate), (guard.ASK, 'G8'), cmd)
                self.assertIn('human confirms', d.reason, cmd)
            self.assertTrue(self.check('git switch -c fix upstream/jazzy', prof).allowed)
            self.assertTrue(self.check('gh pr create --base jazzy', prof).allowed)

    def test_profile_modes(self):
        def prof(eol=None, **authorship):
            rules = {'authorship': authorship}
            if eol is not None:
                rules['branching'] = {'eol_target': eol}
            return profile_mod.Profile('custom', {'rules': rules})
        # A profile from before G8 has no rule and is not affected.
        self.assertTrue(self.check('git switch -c fix upstream/kilted', prof()).allowed)
        self.assertTrue(self.check('gh pr create --base kilted', prof()).allowed)
        self.assertTrue(self.check('git switch -c fix upstream/kilted', prof('allow')).allowed)
        self.assert_blocked('git switch -c fix upstream/kilted', 'kilted', prof=prof('confrim'))
        # Both gates ask: one prompt carries both reasons.
        both = self.check('gh pr create --base kilted',
                          prof('confirm', agent_submission='confirm'))
        self.assertEqual((both.decision, both.gate), (guard.ASK, 'G8, G3'))
        self.assertIn('end of life', both.reason)
        self.assertIn('wrote the description', both.reason)
        # A block from G3 wins over a confirmation from G8.
        denied = self.check('gh pr create --base kilted', prof('confirm', agent_submission='deny'))
        self.assertEqual((denied.decision, denied.gate), (guard.BLOCK, 'G3'))


if __name__ == '__main__':
    unittest.main()
