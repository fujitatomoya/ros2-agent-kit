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

"""Unit tests with temporary repositories and recorded GitHub API shapes; no network."""

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pr_cleanup as pc  # noqa: E402
from abi_status import ApiError  # noqa: E402
from ros2_gate import profile as profile_mod  # noqa: E402

MERGED_AT = '2026-12-10T08:15:00Z'
PACKAGE_XML = '<package format="3"><name>{}</name></package>\n'


def osra():
    return profile_mod.Profile('osra-ros2', profile_mod.load_profiles()['osra-ros2'],
                               reason='test')


def git(repo, *args):
    env = dict(os.environ)
    env.pop('GIT_DIR', None)
    env.pop('GIT_WORK_TREE', None)
    proc = subprocess.run(['git', '-C', str(repo)] + list(args), capture_output=True,
                          text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f'git {args} failed: {proc.stderr}')
    return proc.stdout.strip()


def write(repo, name, text):
    path = Path(repo, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, 'add', name)


def new_repo(path=None, remote='git@github.com:jane/rclcpp.git'):
    """A clone of a two-package repository; origin/rolling is what the last fetch saw."""
    repo = str(path) if path else tempfile.mkdtemp(prefix='ros2cleanup-')
    Path(repo).mkdir(parents=True, exist_ok=True)
    git(repo, 'init', '-q', '-b', 'rolling')
    for key, value in (('user.name', 'Jane Developer'), ('user.email', 'jane@example.com'),
                       ('commit.gpgsign', 'false')):
        git(repo, 'config', key, value)
    if remote:
        git(repo, 'remote', 'add', 'origin', remote)
    write(repo, 'rclcpp/package.xml', PACKAGE_XML.format('rclcpp'))
    write(repo, 'rclcpp/src/node.cpp', 'int node;\n')
    write(repo, 'action/package.xml', PACKAGE_XML.format('rclcpp_action'))
    write(repo, 'action/src/server.cpp', 'int server;\n')
    git(repo, 'commit', '-q', '-s', '-m', 'base')
    git(repo, 'update-ref', 'refs/remotes/origin/rolling', 'refs/heads/rolling')
    git(repo, 'config', 'branch.rolling.remote', 'origin')
    git(repo, 'config', 'branch.rolling.merge', 'refs/heads/rolling')
    return repo


def topic(repo, name, filename='rclcpp/src/node.cpp', pushed=True):
    """A topic branch with one commit, pushed to origin; returns its tip, rolling checked out."""
    git(repo, 'switch', '-q', '-c', name, 'rolling')
    write(repo, filename, f'int changed_by_{name.replace("-", "_")};\n')
    git(repo, 'commit', '-q', '-s', '-m', f'{name}: change')
    if pushed:
        git(repo, 'config', f'branch.{name}.remote', 'origin')
        git(repo, 'config', f'branch.{name}.merge', f'refs/heads/{name}')
        git(repo, 'update-ref', f'refs/remotes/origin/{name}', f'refs/heads/{name}')
    git(repo, 'switch', '-q', 'rolling')
    return git(repo, 'rev-parse', name)


def land(repo, name, how='squash'):
    """GitHub merged the pull request and a fetch saw it: origin/rolling moves, rolling not."""
    git(repo, 'switch', '-q', '--detach', 'origin/rolling')
    if how == 'squash':
        git(repo, 'merge', '-q', '--squash', '--ff', name)
        git(repo, 'commit', '-q', '-s', '-m', f'{name} (#1)')
    elif how == 'merge':
        git(repo, 'merge', '-q', '--no-ff', '-m', f'Merge pull request from {name}', name)
    else:  # the maintainer resolved a conflict, so no local patch matches
        write(repo, 'rclcpp/src/node.cpp', 'int resolved_by_maintainer;\n')
        git(repo, 'commit', '-q', '-s', '-m', f'{name} (#1)')
    git(repo, 'update-ref', 'refs/remotes/origin/rolling', 'HEAD')
    git(repo, 'switch', '-q', 'rolling')


def gone(repo, name):
    """GitHub deleted the head branch after the merge, and a fetch --prune saw that."""
    git(repo, 'update-ref', '-d', f'refs/remotes/origin/{name}')


def pull(number, ref, sha, state='closed', merged_at=MERGED_AT, base='rolling', owner='jane',
         repo='jane/rclcpp'):
    return {'number': number, 'state': state, 'merged_at': merged_at,
            'updated_at': merged_at or '2026-12-09T00:00:00Z',
            'html_url': f'https://github.com/{repo}/pull/{number}', 'title': 'Fix\x1b[31m it',
            'head': {'sha': sha, 'ref': ref, 'user': {'login': owner},
                     'repo': {'full_name': repo}},
            'base': {'ref': base}}


class GitHub:
    """The four endpoints the script reads, answered from dictionaries."""

    def __init__(self, repos=None):
        self.repos = repos or {'jane/rclcpp': {'fork': False}}
        self.pulls = {}
        self.files = {}
        self.ignore_head = False
        self.fail = None
        self.calls = []

    def add(self, repo, *pulls):
        self.pulls.setdefault(repo, []).extend(pulls)

    def __call__(self, path, token):
        self.calls.append(path)
        if self.fail:
            raise ApiError(self.fail, path)
        parts = urllib.parse.urlsplit(path)
        query = urllib.parse.parse_qs(parts.query)
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)', parts.path)
        if m and m.group(1) in self.repos:
            return self.repos[m.group(1)]
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)/pulls', parts.path)
        if m:
            found = self.pulls.get(m.group(1), [])
            if self.ignore_head:
                return found
            owner, _, ref = query['head'][0].partition(':')
            return [p for p in found
                    if p['head']['ref'] == ref and p['head']['user']['login'] == owner]
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)/pulls/(\d+)/files', parts.path)
        if m:
            return [{'filename': f} for f in self.files.get(int(m.group(2)), [])]
        m = re.fullmatch(r'/repos/([^/]+/[^/]+)/pulls/(\d+)', parts.path)
        if m:
            return next(p for p in self.pulls[m.group(1)] if p['number'] == int(m.group(2)))
        raise ApiError(404, path)


def report(repo, github, only=None):
    return pc.Cleanup(repo, github, 'token', osra()).collect(only)


def commands(result, kind=None):
    return [s['command'] for s in result['plan'] if kind is None or s['kind'] == kind]


def by_name(result):
    return {b['name']: b for b in result['branches']}


def run_local_steps(repo, result):
    """Run the plan as the skill would, except the steps that change GitHub."""
    for step in result['plan']:
        if step['remote']:
            continue
        proc = subprocess.run(step['command'], shell=True, cwd=repo, capture_output=True,
                              text=True)
        if proc.returncode != 0:
            raise AssertionError(f'{step["command"]} failed: {proc.stderr}')


class Plan(unittest.TestCase):

    def setUp(self):
        self.repo = new_repo()
        self.github = GitHub()

    def test_squash_merged_branch_that_is_checked_out(self):
        tip = topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        git(self.repo, 'switch', '-q', 'fix-lifetime')
        self.github.add('jane/rclcpp', pull(7, 'fix-lifetime', tip))
        result = report(self.repo, self.github)
        branch = by_name(result)['fix-lifetime']
        self.assertEqual(branch['action'], pc.DELETE)
        self.assertEqual(branch['reason'],
                         'jane/rclcpp#7 was merged into rolling on 2026-12-10')
        self.assertEqual(branch['pull_request']['title'], 'Fix [31m it')
        self.assertEqual(commands(result), [
            'git switch rolling',
            'git merge --ff-only origin/rolling',
            'git branch -d fix-lifetime',
            'git push origin --delete fix-lifetime'])
        last = result['plan'][-1]
        self.assertTrue(last['remote'] and last['optional'])
        self.assertFalse(any(s['remote'] for s in result['plan'][:-1]))
        run_local_steps(self.repo, result)
        self.assertEqual(git(self.repo, 'branch', '--format=%(refname:short)'), 'rolling')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'),
                         git(self.repo, 'rev-parse', 'origin/rolling'))
        text = pc.render(result)
        self.assertIn('remove:\n  fix-lifetime: jane/rclcpp#7 was merged', text)
        self.assertIn('4. git push origin --delete fix-lifetime  [changes GitHub, optional]',
                      text)

    def test_merge_that_git_cannot_see_needs_capital_d_and_says_how_to_restore(self):
        tip = topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime', how='resolved')
        gone(self.repo, 'fix-lifetime')
        self.github.add('jane/rclcpp', pull(7, 'fix-lifetime', tip))
        result = report(self.repo, self.github)
        self.assertEqual(by_name(result)['fix-lifetime']['state'], 'gone')
        self.assertEqual(commands(result), ['git merge --ff-only origin/rolling',
                                            'git branch -D fix-lifetime'])
        self.assertIn(f'"git branch fix-lifetime {tip[:10]}" restores the branch',
                      result['plan'][-1]['why'])
        run_local_steps(self.repo, result)
        self.assertEqual(git(self.repo, 'branch', '--format=%(refname:short)'), 'rolling')

    def test_open_closed_and_later_commits_keep_the_branch(self):
        tips = {name: topic(self.repo, name, filename=f'rclcpp/src/{name}.cpp')
                for name in ('still-open', 'rejected', 'more-work', 'no-pr')}
        git(self.repo, 'switch', '-q', 'more-work')
        write(self.repo, 'rclcpp/src/extra.cpp', 'int extra;\n')
        git(self.repo, 'commit', '-q', '-s', '-m', 'after the merge')
        git(self.repo, 'switch', '-q', 'rolling')
        self.github.add('jane/rclcpp',
                        pull(1, 'still-open', tips['still-open'], state='open', merged_at=None),
                        pull(2, 'rejected', tips['rejected'], merged_at=None),
                        pull(3, 'more-work', tips['more-work']))
        result = report(self.repo, self.github)
        found = by_name(result)
        self.assertEqual({b['action'] for b in found.values()}, {pc.KEEP})
        self.assertEqual(found['still-open']['reason'], 'jane/rclcpp#1 is open')
        self.assertIn('closed without a merge, and 1 commit(s) exist only on this branch',
                      found['rejected']['reason'])
        self.assertIn('holds commits that were not part of it', found['more-work']['reason'])
        self.assertEqual(found['no-pr']['reason'],
                         'no pull request was found, and 1 commit(s) are not in origin/rolling')
        self.assertEqual(result['plan'], [])
        self.assertIn('nothing to remove', pc.render(result))

    def test_merged_head_that_this_clone_does_not_have_keeps_the_branch(self):
        topic(self.repo, 'pushed-elsewhere')
        self.github.add('jane/rclcpp', pull(4, 'pushed-elsewhere', 'c' * 40))
        branch = by_name(report(self.repo, self.github))['pushed-elsewhere']
        self.assertEqual(branch['action'], pc.KEEP)
        self.assertIn('its head commit cccccccccc is not in this clone', branch['reason'])

    def test_branches_git_can_check_share_one_command(self):
        tips = {name: topic(self.repo, name, filename=f'rclcpp/src/{name}.cpp')
                for name in ('one', 'two', 'three')}
        gone(self.repo, 'three')
        self.github.add('jane/rclcpp', *(pull(n, name, tips[name])
                                         for n, name in enumerate(tips, 1)))
        result = report(self.repo, self.github)
        safe, forced, remote = commands(result)
        self.assertEqual(sorted(safe.split()), sorted('git branch -d one two'.split()))
        self.assertEqual(forced, 'git branch -D three')
        self.assertEqual(sorted(remote.split()),
                         sorted('git push origin --delete one two'.split()))
        self.assertEqual([s['kind'] for s in result['plan']],
                         ['branch', 'branch', 'remote-branch'])
        run_local_steps(self.repo, result)
        self.assertEqual(git(self.repo, 'branch', '--format=%(refname:short)'), 'rolling')

    def test_closed_pull_request_whose_work_landed_anyway_goes(self):
        tip = topic(self.repo, 'landed-by-hand')
        land(self.repo, 'landed-by-hand', how='merge')
        self.github.add('jane/rclcpp', pull(2, 'landed-by-hand', tip, merged_at=None))
        result = report(self.repo, self.github)
        branch = by_name(result)['landed-by-hand']
        self.assertEqual(branch['action'], pc.DELETE)
        self.assertIn('closed without a merge, and its commits are in origin/rolling anyway',
                      branch['reason'])
        # Not merged on GitHub, so its remote branch is not ours to propose.
        self.assertEqual(commands(result, 'remote-branch'), [])

    def test_uncommitted_changes_keep_the_checked_out_branch(self):
        tip = topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        git(self.repo, 'switch', '-q', 'fix-lifetime')
        Path(self.repo, 'rclcpp/src/node.cpp').write_text('int not_committed;\n')
        self.github.add('jane/rclcpp', pull(7, 'fix-lifetime', tip))
        result = report(self.repo, self.github)
        branch = by_name(result)['fix-lifetime']
        self.assertEqual(branch['action'], pc.KEEP)
        self.assertIn('the working tree has uncommitted changes', branch['reason'])
        self.assertEqual(result['plan'], [])

    def test_answers_for_other_branches_are_not_trusted(self):
        tip = topic(self.repo, 'wip')
        self.github.ignore_head = True
        self.github.add('jane/rclcpp', pull(9, 'somebody-elses-branch', tip),
                        pull(10, 'wip', tip, owner='mallory', repo='mallory/rclcpp'))
        result = report(self.repo, self.github)
        self.assertIsNone(by_name(result)['wip']['pull_request'])
        self.assertEqual(by_name(result)['wip']['action'], pc.KEEP)

    def test_branch_name_used_twice_follows_the_open_pull_request(self):
        tip = topic(self.repo, 'fix')
        self.github.add('jane/rclcpp', pull(1, 'fix', 'a' * 40),
                        pull(2, 'fix', 'b' * 40, state='open', merged_at=None))
        self.assertEqual(by_name(report(self.repo, self.github))['fix']['reason'],
                         'jane/rclcpp#2 is open')
        self.assertEqual(pc.choose([pc.simplify(pull(1, 'fix', tip), 'r'),
                                    pc.simplify(pull(2, 'fix', 'b' * 40, state='open',
                                                     merged_at=None), 'r')], tip)['number'], 1)
        self.assertIsNone(pc.choose([], tip))

    def test_pull_request_of_a_fork_lives_in_the_parent(self):
        github = GitHub({'jane/rclcpp': {'fork': True, 'parent': {'full_name': 'ros2/rclcpp'}}})
        tip = topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        github.add('ros2/rclcpp', pull(3474, 'fix-lifetime', tip))
        cleanup = pc.Cleanup(self.repo, github, 'token', osra())
        self.assertEqual(cleanup.base_repos(), ['ros2/rclcpp', 'jane/rclcpp'])
        result = cleanup.collect()
        self.assertEqual(by_name(result)['fix-lifetime']['reason'],
                         'ros2/rclcpp#3474 was merged into rolling on 2026-12-10')
        self.assertEqual(commands(result, 'remote-branch'),
                         ['git push origin --delete fix-lifetime'])

    def test_remote_branch_is_left_alone_when_it_moved_or_is_long_lived(self):
        tip = topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        git(self.repo, 'update-ref', 'refs/remotes/origin/fix-lifetime', 'origin/rolling')
        self.github.add('jane/rclcpp', pull(7, 'fix-lifetime', tip))
        self.assertEqual(commands(report(self.repo, self.github), 'remote-branch'), [])
        tip = topic(self.repo, 'sync', filename='rclcpp/src/sync.cpp')
        git(self.repo, 'config', 'branch.sync.merge', 'refs/heads/develop')
        git(self.repo, 'update-ref', 'refs/remotes/origin/develop', tip)
        self.github.add('jane/rclcpp', pull(8, 'develop', tip))
        result = report(self.repo, self.github, ['sync'])
        self.assertEqual(by_name(result)['sync']['action'], pc.DELETE)
        self.assertEqual(commands(result, 'remote-branch'), [])

    def test_github_failure_falls_back_to_the_local_refs(self):
        topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        topic(self.repo, 'wip', filename='rclcpp/src/wip.cpp')
        self.github.fail = 403
        result = report(self.repo, self.github)
        self.assertFalse(result['online'])
        self.assertEqual(len(self.github.calls), 1)
        self.assertTrue(any('GitHub could not be asked' in n for n in result['notes']))
        found = by_name(result)
        self.assertEqual(found['fix-lifetime']['action'], pc.DELETE)
        self.assertEqual(found['fix-lifetime']['reason'],
                         'every commit has an equal patch in origin/rolling')
        self.assertEqual(found['wip']['action'], pc.KEEP)

    def test_offline_and_remotes_that_are_not_github(self):
        topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime')
        result = pc.Cleanup(self.repo, None, None, osra()).collect()
        self.assertFalse(result['online'])
        self.assertEqual(commands(result, 'branch'), ['git branch -d fix-lifetime'])
        other = new_repo(remote='git@gitlab.com:jane/rclcpp.git')
        result = report(other, self.github)
        self.assertTrue(any('github.com' in n for n in result['notes']))
        self.assertEqual(self.github.calls, [])

    def test_only_named_branches_and_names_with_shell_characters(self):
        topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime', how='merge')
        tip = topic(self.repo, 'fix;$(x)', filename='rclcpp/src/odd.cpp')
        git(self.repo, 'update-ref', 'refs/remotes/origin/rolling', tip)
        result = report(self.repo, self.github, ['fix;$(x)', 'missing'])
        self.assertEqual(list(by_name(result)), ['fix;$(x)'])
        self.assertIn("git branch -d 'fix;$(x)'", commands(result))
        self.assertTrue(any('missing is not a local topic branch' in n
                            for n in result['notes']))

    def test_stash_made_on_a_removed_branch_is_reported(self):
        topic(self.repo, 'fix-lifetime')
        git(self.repo, 'switch', '-q', 'fix-lifetime')
        Path(self.repo, 'rclcpp/src/node.cpp').write_text('int stashed;\n')
        git(self.repo, 'stash')
        land(self.repo, 'fix-lifetime')
        result = report(self.repo, self.github)
        self.assertTrue(any('stash@{0} was made on fix-lifetime; it is kept' in n
                            for n in result['notes']), result['notes'])


class Worktrees(unittest.TestCase):

    def setUp(self):
        self.repo = new_repo()
        self.github = GitHub()
        topic(self.repo, 'fix-lifetime')
        land(self.repo, 'fix-lifetime', how='merge')
        self.tree = self.repo + '-wt'

    def test_clean_linked_worktree_is_removed_with_its_branch(self):
        git(self.repo, 'worktree', 'add', '-q', self.tree, 'fix-lifetime')
        result = report(self.repo, self.github)
        self.assertEqual(commands(result), ['git merge --ff-only origin/rolling',
                                            f'git worktree remove {self.tree}',
                                            'git branch -d fix-lifetime'])
        run_local_steps(self.repo, result)
        self.assertFalse(Path(self.tree).exists())

    def test_worktree_with_files_keeps_the_branch(self):
        git(self.repo, 'worktree', 'add', '-q', self.tree, 'fix-lifetime')
        Path(self.tree, 'notes.txt').write_text('not committed\n')
        result = report(self.repo, self.github)
        branch = by_name(result)['fix-lifetime']
        self.assertEqual(branch['action'], pc.KEEP)
        self.assertIn('holds uncommitted or untracked files', branch['reason'])
        self.assertEqual(result['plan'], [])

    def test_seen_from_a_linked_worktree(self):
        topic(self.repo, 'second', filename='rclcpp/src/second.cpp')
        land(self.repo, 'second', how='merge')
        git(self.repo, 'switch', '-q', 'fix-lifetime')
        git(self.repo, 'worktree', 'add', '-q', self.tree, 'second')
        result = report(self.tree, self.github)
        found = by_name(result)
        # The main worktree cannot be removed, so its branch stays.
        self.assertIn('checked out in the main worktree', found['fix-lifetime']['reason'])
        self.assertEqual(found['second']['action'], pc.DELETE)
        self.assertEqual(commands(result), ['git switch rolling',
                                            'git merge --ff-only origin/rolling',
                                            'git branch -d second'])

    def test_base_checked_out_elsewhere_gives_a_detached_head(self):
        git(self.repo, 'worktree', 'add', '-q', self.tree, 'fix-lifetime')
        result = report(self.tree, self.github)
        self.assertEqual(commands(result), ['git switch --detach origin/rolling',
                                            'git branch -d fix-lifetime'])
        run_local_steps(self.tree, result)
        self.assertEqual(git(self.tree, 'rev-parse', 'HEAD'),
                         git(self.tree, 'rev-parse', 'origin/rolling'))


class BuildOutput(unittest.TestCase):

    def colcon(self, directory, layout='isolated', packages=()):
        for name, marker, text in (('build', '.built_by', 'colcon\n'),
                                   ('install', '.colcon_install_layout', layout + '\n'),
                                   ('log', 'COLCON_IGNORE', '')):
            Path(directory, name).mkdir(parents=True)
            Path(directory, name, marker).write_text(text)
        for package in packages:
            Path(directory, 'build', package).mkdir()
            Path(directory, 'install', package).mkdir()

    def merged_branch(self, repo, github):
        tip = topic(repo, 'fix-lifetime')
        land(repo, 'fix-lifetime')
        github.add('jane/rclcpp', pull(7, 'fix-lifetime', tip))
        github.files[7] = ['rclcpp/src/node.cpp', 'README.md']

    def test_output_inside_the_repository_goes_as_a_whole(self):
        repo, github = new_repo(), GitHub()
        self.merged_branch(repo, github)
        self.colcon(repo, packages=('rclcpp',))
        result = report(repo, github)
        self.assertEqual(commands(result, 'build'),
                         [f'rm -rf {repo}/build {repo}/install {repo}/log'])
        run_local_steps(repo, result)
        self.assertFalse(Path(repo, 'build').exists())
        self.assertEqual(pc.find_workspace(Path(repo)), None)

    def test_output_stays_while_another_branch_is_in_progress(self):
        repo, github = new_repo(), GitHub()
        self.merged_branch(repo, github)
        self.colcon(repo)
        topic(repo, 'wip', filename='rclcpp/src/wip.cpp')
        git(repo, 'switch', '-q', 'wip')
        result = report(repo, github)
        self.assertEqual(commands(result, 'branch'), ['git branch -d fix-lifetime'])
        self.assertEqual(commands(result, 'build'), [])

    def test_tracked_directories_and_plain_directories_are_not_colcon_output(self):
        repo, github = new_repo(), GitHub()
        self.merged_branch(repo, github)
        Path(repo, 'build').mkdir()
        Path(repo, 'build', 'notes.txt').write_text('a directory that is only named build\n')
        self.assertEqual(commands(report(repo, github), 'build'), [])
        Path(repo, 'build', '.built_by').write_text('colcon\n')
        git(repo, 'add', '-f', 'build/.built_by')
        git(repo, 'commit', '-q', '-s', '-m', 'track it')
        git(repo, 'update-ref', 'refs/remotes/origin/rolling', 'HEAD')
        self.assertEqual(commands(report(repo, github), 'build'), [])

    def test_workspace_above_the_repository_loses_the_changed_packages_only(self):
        ws = Path(tempfile.mkdtemp(prefix='ros2cleanup-ws-'))
        repo, github = new_repo(ws / 'src' / 'ros2' / 'rclcpp'), GitHub()
        self.merged_branch(repo, github)
        self.colcon(ws, packages=('rclcpp', 'rclcpp_action'))
        result = report(repo, github)
        self.assertEqual(by_name(result)['fix-lifetime']['packages'], ['rclcpp'])
        self.assertEqual(commands(result, 'build'),
                         [f'rm -rf {ws}/build/rclcpp {ws}/install/rclcpp'])
        self.assertTrue(any(f'rebuild in {ws}: colcon build --packages-select rclcpp' in n
                            for n in result['notes']))
        run_local_steps(repo, result)
        self.assertFalse((ws / 'build' / 'rclcpp').exists())
        self.assertTrue((ws / 'build' / 'rclcpp_action').is_dir())

    def test_merged_install_space_keeps_its_install_directory(self):
        ws = Path(tempfile.mkdtemp(prefix='ros2cleanup-ws-'))
        repo, github = new_repo(ws / 'src' / 'rclcpp'), GitHub()
        self.merged_branch(repo, github)
        self.colcon(ws, layout='merged', packages=('rclcpp',))
        result = report(repo, github)
        self.assertEqual(commands(result, 'build'), [f'rm -rf {ws}/build/rclcpp'])
        self.assertTrue(any('merged install space' in n for n in result['notes']))

    def test_packet_and_ledger(self):
        repo, github = new_repo(), GitHub()
        self.merged_branch(repo, github)
        kit = Path(repo, '.ros2-agent-kit')
        kit.mkdir()
        packet = kit / 'PR_BODY.md'
        packet.write_text('## Description\n')
        (kit / 'evidence.jsonl').write_text('{}\n')
        before = pc.parse_time('2026-12-09T00:00:00Z')
        os.utime(packet, (before, before))
        result = report(repo, github)
        self.assertEqual(commands(result, 'packet'), [f'rm -f {packet}'])
        ledger = commands(result, 'ledger')
        self.assertEqual(len(ledger), 1)
        self.assertRegex(ledger[0], rf'^python3 \S+/gate/ros2-gate --cwd {repo} evidence --prune$')
        run_local_steps(repo, result)
        self.assertFalse(packet.exists())
        self.assertEqual((kit / 'evidence.jsonl').read_text(), '')

    def test_packet_written_after_the_merge_or_with_unsubmitted_work_stays(self):
        repo, github = new_repo(), GitHub()
        self.merged_branch(repo, github)
        kit = Path(repo, '.ros2-agent-kit')
        kit.mkdir()
        packet = kit / 'PR_BODY.md'
        packet.write_text('## Description\n')
        self.assertEqual(commands(report(repo, github), 'packet'), [])
        before = pc.parse_time('2026-12-09T00:00:00Z')
        os.utime(packet, (before, before))
        topic(repo, 'next-pr', filename='rclcpp/src/next.cpp', pushed=False)
        self.assertEqual(commands(report(repo, github), 'packet'), [])


class Waiting(unittest.TestCase):

    def poller(self, states):
        answers = iter(states)
        return lambda: {'repo': 'jane/rclcpp', 'number': 7, 'state': next(answers)}

    def test_returns_when_the_pull_request_is_merged(self):
        slept, logged = [], []
        pr = pc.wait_for(self.poller(['open', 'open', 'merged']), timeout=600, interval=120,
                         sleep=slept.append, clock=lambda: 0.0, log=logged.append)
        self.assertEqual(pr['state'], 'merged')
        self.assertEqual(slept, [120, 120])
        self.assertEqual(logged, ['jane/rclcpp#7: open, waiting'])

    def test_gives_up_when_the_time_is_over(self):
        now = [0.0]

        def sleep(seconds):
            now[0] += seconds

        pr = pc.wait_for(self.poller(['open'] * 10), timeout=300, interval=120, sleep=sleep,
                         clock=lambda: now[0])
        self.assertEqual(pr['state'], 'open')
        self.assertEqual(now[0], 240.0)

    def test_a_pull_request_argument_needs_wait(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            pc.main(['jane/rclcpp#7'])
        self.assertEqual(ctx.exception.code, 2)

    def test_plan_from_the_command_line_without_github(self):
        repo = new_repo()
        topic(repo, 'fix-lifetime')
        land(repo, 'fix-lifetime')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = pc.main(['--cwd', repo, '--offline'])
        self.assertEqual(code, 0)
        self.assertIn('git branch -d fix-lifetime', out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pc.main(['--cwd', '/', '--offline']), 2)


if __name__ == '__main__':
    unittest.main()
