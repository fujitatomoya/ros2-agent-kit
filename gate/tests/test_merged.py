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

"""Local branches whose work is already in a base branch (design section 8.8)."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from tests import helpers
from ros2_gate import merged

OSRA = helpers.load_profile('osra-ros2')
git = helpers.git


def write(repo, name, text):
    path = Path(repo, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, 'add', name)


def publish(repo, branch='rolling', remote='origin'):
    """Stand in for a fetch: the remote-tracking ref now shows the local branch."""
    git(repo, 'update-ref', f'refs/remotes/{remote}/{branch}', f'refs/heads/{branch}')


def track(repo, branch, remote='origin', exists=True):
    """Stand in for ``git push -u``; without ``exists`` the remote branch is gone again."""
    git(repo, 'config', f'branch.{branch}.remote', remote)
    git(repo, 'config', f'branch.{branch}.merge', f'refs/heads/{branch}')
    if exists:
        git(repo, 'update-ref', f'refs/remotes/{remote}/{branch}', f'refs/heads/{branch}')


def topic(repo, name, files=('a.txt', 'b.txt')):
    """A topic branch from rolling with one commit per file; leaves rolling checked out."""
    git(repo, 'switch', '-q', '-c', name, 'rolling')
    for index, filename in enumerate(files):
        write(repo, filename, f'{name} change {index}\n')
        git(repo, 'commit', '-q', '-s', '-m', f'{name}: edit {filename}')
    git(repo, 'switch', '-q', 'rolling')


def states(repo, **kwargs):
    return {b.name: b for b in merged.inspect(OSRA, repo, **kwargs)}


class Merged(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo(remote='git@github.com:ros2/rclcpp.git')
        write(self.repo, 'a.txt', 'base\n')
        write(self.repo, 'b.txt', 'base\n')
        write(self.repo, 'other.txt', 'base\n')
        git(self.repo, 'commit', '-q', '-s', '-m', 'base')
        publish(self.repo)

    def advance(self, text='more\n'):
        """Another pull request lands on rolling first."""
        write(self.repo, 'other.txt', text)
        git(self.repo, 'commit', '-q', '-s', '-m', 'unrelated change')

    def test_merge_commit_is_seen_as_ancestor(self):
        topic(self.repo, 'fix-merge')
        self.advance()
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge pull request #1', 'fix-merge')
        publish(self.repo)
        branch = states(self.repo)['fix-merge']
        self.assertEqual((branch.state, branch.how, branch.base),
                         (merged.MERGED, merged.ANCESTOR, 'origin/rolling'))

    def test_squash_merge_is_seen_by_its_combined_patch(self):
        topic(self.repo, 'fix-squash')
        self.advance()
        git(self.repo, 'merge', '-q', '--squash', '--ff', 'fix-squash')
        git(self.repo, 'commit', '-q', '-s', '-m', 'Fix it (#2)')
        publish(self.repo)
        branch = states(self.repo)['fix-squash']
        self.assertEqual((branch.state, branch.how, branch.base),
                         (merged.MERGED, merged.SQUASH, 'origin/rolling'))
        self.assertEqual(branch.ahead, 2)

    def test_rebase_merge_is_seen_commit_by_commit(self):
        topic(self.repo, 'fix-rebase')
        self.advance()
        for sha in git(self.repo, 'rev-list', '--reverse', 'rolling..fix-rebase').split():
            git(self.repo, 'cherry-pick', sha)
        publish(self.repo)
        branch = states(self.repo)['fix-rebase']
        self.assertEqual((branch.state, branch.how), (merged.MERGED, merged.PATCH))

    def test_a_merge_is_not_seen_before_the_fetch(self):
        topic(self.repo, 'fix-merge')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge', 'fix-merge')
        # The local rolling holds the merge, and it is a base as well.
        self.assertEqual(states(self.repo)['fix-merge'].base, 'rolling')
        git(self.repo, 'reset', '-q', '--hard', 'origin/rolling')
        self.assertEqual(states(self.repo)['fix-merge'].state, merged.OPEN)

    def test_unmerged_work_stays_open(self):
        topic(self.repo, 'wip')
        self.advance()
        publish(self.repo)
        branch = states(self.repo)['wip']
        self.assertEqual((branch.state, branch.ahead, branch.base),
                         (merged.OPEN, 2, 'origin/rolling'))

    def test_a_squash_of_other_content_does_not_count(self):
        topic(self.repo, 'wip')
        write(self.repo, 'a.txt', 'somebody else changed this\n')
        git(self.repo, 'commit', '-q', '-s', '-m', 'Different fix (#3)')
        publish(self.repo)
        self.assertEqual(states(self.repo)['wip'].state, merged.OPEN)

    def test_a_new_branch_without_commits_is_fresh_not_merged(self):
        git(self.repo, 'branch', 'next-task', 'origin/rolling')
        self.advance()
        publish(self.repo)
        found = states(self.repo)
        self.assertEqual(found['next-task'].state, merged.FRESH)
        self.assertEqual(merged.notice(found.values()), '')

    def test_a_pushed_branch_without_new_commits_counts_as_merged(self):
        # Checked out from the remote on another machine: one reflog entry, but it has an
        # upstream of its own, so it is somebody's pushed work and not a fresh branch.
        topic(self.repo, 'fix-merge')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge', 'fix-merge')
        publish(self.repo)
        tip = git(self.repo, 'rev-parse', 'fix-merge').strip()
        git(self.repo, 'branch', '-q', '-D', 'fix-merge')
        git(self.repo, 'branch', '-q', 'fix-merge', tip)
        track(self.repo, 'fix-merge')
        self.assertEqual(states(self.repo)['fix-merge'].state, merged.MERGED)

    def test_gone_remote_branch_with_unmerged_commits(self):
        topic(self.repo, 'closed-pr')
        track(self.repo, 'closed-pr', exists=False)
        branch = states(self.repo)['closed-pr']
        self.assertTrue(branch.upstream_gone)
        self.assertEqual((branch.state, branch.upstream, branch.upstream_branch),
                         (merged.GONE, 'origin/closed-pr', 'closed-pr'))
        topic(self.repo, 'open-pr', files=('c.txt',))
        track(self.repo, 'open-pr')
        branch = states(self.repo)['open-pr']
        self.assertFalse(branch.upstream_gone)
        self.assertEqual(branch.state, merged.OPEN)

    def test_long_lived_branches_are_never_candidates(self):
        for name in ('jazzy', 'main', 'humble-devel', 'release/1.x'):
            git(self.repo, 'branch', name, 'rolling')
        self.assertEqual(states(self.repo), {})
        self.assertTrue(merged.is_long_lived('Rolling', {'rolling'}))
        self.assertFalse(merged.is_long_lived('fix-main-loop'))
        self.assertFalse(merged.is_long_lived('backport/jazzy/fix', {'jazzy'}))

    def test_default_branch_of_a_remote_is_long_lived(self):
        git(self.repo, 'branch', 'trunk-next', 'rolling')
        publish(self.repo, 'trunk-next')
        git(self.repo, 'symbolic-ref', 'refs/remotes/origin/HEAD',
            'refs/remotes/origin/trunk-next')
        self.assertIn('trunk-next', merged.long_lived_names(OSRA, self.repo))
        self.assertNotIn('trunk-next', states(self.repo))

    def test_backport_branch_is_compared_with_its_distribution(self):
        git(self.repo, 'branch', 'jazzy', 'rolling')
        git(self.repo, 'switch', '-q', 'jazzy')
        write(self.repo, 'other.txt', 'jazzy only\n')
        git(self.repo, 'commit', '-q', '-s', '-m', 'jazzy diverges')
        git(self.repo, 'switch', '-q', '-c', 'backport/jazzy/fix')
        write(self.repo, 'a.txt', 'backported\n')
        git(self.repo, 'commit', '-q', '-s', '-m', '[jazzy] fix')
        git(self.repo, 'switch', '-q', 'jazzy')
        git(self.repo, 'merge', '-q', '--squash', '--ff', 'backport/jazzy/fix')
        git(self.repo, 'commit', '-q', '-s', '-m', '[jazzy] fix (#9)')
        publish(self.repo, 'jazzy')
        git(self.repo, 'switch', '-q', 'rolling')
        branch = states(self.repo)['backport/jazzy/fix']
        self.assertEqual((branch.state, branch.base), (merged.MERGED, 'origin/jazzy'))

    def test_upstream_remote_is_preferred_as_the_base(self):
        topic(self.repo, 'fix-merge')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge', 'fix-merge')
        publish(self.repo, remote='upstream')
        self.assertEqual(states(self.repo)['fix-merge'].base, 'upstream/rolling')

    def test_current_branch_and_worktree_are_reported(self):
        topic(self.repo, 'here')
        topic(self.repo, 'there', files=('c.txt',))
        git(self.repo, 'switch', '-q', 'here')
        tree = self.repo + '-wt'
        git(self.repo, 'worktree', 'add', '-q', tree, 'there')
        found = states(self.repo)
        self.assertTrue(found['here'].current)
        self.assertFalse(found['there'].current)
        self.assertEqual(os.path.realpath(found['there'].worktree), os.path.realpath(tree))
        self.assertIn('(checked out)', merged.describe(found['here']))
        self.assertIn('checked out in', merged.describe(found['there']))

    def test_limit_keeps_the_newest_and_no_time_leaves_branches_unknown(self):
        day = {'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z'}
        git(self.repo, 'switch', '-q', '-c', 'old', 'rolling')
        write(self.repo, 'a.txt', 'old\n')
        git(self.repo, 'commit', '-q', '-s', '-m', 'old', env=day)
        git(self.repo, 'switch', '-q', 'rolling')
        topic(self.repo, 'new')
        self.assertEqual(list(states(self.repo, limit=1)), ['new'])
        self.assertEqual(merged.inspect(OSRA, self.repo, budget=0.0), [])
        self.assertEqual(merged.session_note(OSRA, '/nonexistent-directory'), '')

    def test_not_a_repository(self):
        self.assertEqual(merged.inspect(OSRA, '/'), [])

    def test_notice_names_merged_and_gone_branches(self):
        self.assertEqual(merged.session_note(OSRA, self.repo), '')
        topic(self.repo, 'fix-merge')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge', 'fix-merge')
        publish(self.repo)
        topic(self.repo, 'closed-pr', files=('c.txt',))
        track(self.repo, 'closed-pr', exists=False)
        topic(self.repo, 'wip', files=('d.txt',))
        note = merged.session_note(OSRA, self.repo)
        self.assertIn('the work of 1 local branch is already in its base branch (fix-merge)',
                      note)
        self.assertIn('the remote branch of 1 local branch is gone (closed-pr)', note)
        self.assertIn('pr-cleanup', note)
        self.assertNotIn('wip', note)
        many = [merged.Branch(f'b{i}', 'x', state=merged.MERGED) for i in range(8)]
        self.assertIn('b0, b1, b2, b3, b4, and 3 more', merged.notice(many))

    def test_cli_lists_left_over_branches(self):
        topic(self.repo, 'fix-merge')
        git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge', 'fix-merge')
        publish(self.repo)
        topic(self.repo, 'wip', files=('d.txt',))
        gate = helpers.GATE_DIR / 'ros2-gate'
        env = dict(os.environ)
        env.pop('ROS2_GATE_PROFILE', None)

        def run(*args):
            proc = subprocess.run([sys.executable, str(gate), '--cwd', self.repo] + list(args),
                                  capture_output=True, text=True, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout

        out = run('merged-branches')
        self.assertIn('fix-merge: merged, its commits are in origin/rolling', out)
        self.assertNotIn('wip', out)
        self.assertIn('wip: 1 commit(s) are not in origin/rolling', run('merged-branches',
                                                                        '--all'))
        data = json.loads(run('--json', 'merged-branches'))
        self.assertEqual([b['name'] for b in data['branches']], ['fix-merge'])
        self.assertEqual(data['branches'][0]['how'], 'ancestor')


if __name__ == '__main__':
    unittest.main()
