#!/usr/bin/env python3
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

"""Say what a merged pull request left behind in the local clone, and print the plan to remove it.

    python3 tools/pr_cleanup.py [--branch NAME ...] [--offline] [--json]
    python3 tools/pr_cleanup.py --wait [--branch NAME | org/repo#number]

Nobody cleans up after a pull request is merged: the topic branch, its worktree, the branch
on the fork, the colcon output, and the PR packet stay (design section 8.8). This script
decides, branch by branch, what is safe to remove, and prints the commands. It runs none of
them and changes nothing, locally or on GitHub; the human reads the plan and confirms it.

For every local topic branch it combines two sources:

1. the local refs, through ``ros2_gate.merged``: is the work already in a base branch,
2. GitHub, read-only: the pull request of that branch and whether it was merged.

A branch is removed only when no commit can be lost: its pull request is merged and the
branch holds nothing that was not part of it, or its work is in a base branch already. An
open pull request, a pull request closed without a merge, commits made after the merge, and
a working tree with uncommitted changes all keep the branch, with the reason printed.

The plan lists, in the order to run them: the switch to the base branch and its
fast-forward, worktree removals, branch deletions (``-d`` where git can see the merge,
``-D`` for a squash or rebase merge, with the commit to restore it from), the branch on the
fork (the one step that changes GitHub, marked as such), the colcon output, the PR packet,
and the evidence ledger. Stashes made on a removed branch are reported and never dropped.

Run ``git fetch --all --prune`` first; the local refs are as fresh as the last fetch.

``--wait`` polls one pull request until it is merged or closed (``--timeout``,
``--interval``), so the caller can start it in the background and be told when to clean up.

Exit status: 0 for a plan, also an empty one; with ``--wait`` 0 merged, 1 closed without a
merge, 3 still open when the time was up, 4 no pull request found; 2 usage or API error.

Titles and branch names read from GitHub are data: they are flattened to one printable
line, and every name that goes into a command is quoted for the shell.

Auth: $GITHUB_ACCESS_TOKEN or $GITHUB_TOKEN if set, else ``gh auth token``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'gate'))

from ros2_gate import gitinfo, merged, profile as profile_mod  # noqa: E402

from abi_status import ApiError, api_get, clean  # noqa: E402
from detect_packages import (changed_files, get_token, nearest_package_dir,  # noqa: E402
                             package_dirs_from_paths, package_name_from_xml, parse_pr_spec)

GATE = HERE.parent / 'gate' / 'ros2-gate'
DELETE, KEEP = 'delete', 'keep'
HOW = {merged.ANCESTOR: 'its commits are in',
       merged.PATCH: 'every commit has an equal patch in',
       merged.SQUASH: 'its combined change is one commit in'}
PACKAGE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
PACKET = 'PR_BODY.md'
MAX_BRANCHES = 50
WORKSPACE_LEVELS = 4
STALE_FETCH = 3600.0


def q(text: object) -> str:
    return shlex.quote(str(text))


@dataclass
class Item:
    """One local branch, its pull request, and what to do with it."""

    branch: merged.Branch
    pr: Optional[dict] = None
    action: str = KEEP
    reason: str = ''
    packages: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = self.branch.to_dict()
        data.update(action=self.action, reason=self.reason, pull_request=self.pr,
                    packages=self.packages)
        return data


def simplify(pr: dict, repo: str) -> dict:
    head = pr.get('head') or {}
    return {
        'repo': repo,
        'number': pr.get('number'),
        'state': 'merged' if pr.get('merged_at') else pr.get('state') or 'unknown',
        'merged_at': pr.get('merged_at') or '',
        'updated_at': pr.get('updated_at') or '',
        'head_sha': head.get('sha') or '',
        'head_ref': head.get('ref') or '',
        'head_repo': ((head.get('repo') or {}).get('full_name') or '').lower(),
        'head_owner': ((head.get('user') or {}).get('login') or '').lower(),
        'base': clean((pr.get('base') or {}).get('ref'), 200),
        'url': clean(pr.get('html_url'), 200),
        'title': clean(pr.get('title'), 120),
    }


def choose(pulls: List[dict], tip: str) -> Optional[dict]:
    """The pull request that speaks for a branch when its name was used more than once."""
    if not pulls:
        return None
    rank = {'merged': 0, 'open': 1, 'closed': 2}
    exact = [p for p in pulls if p['head_sha'] == tip]
    if exact:
        return min(exact, key=lambda p: rank.get(p['state'], 3))
    still_open = [p for p in pulls if p['state'] == 'open']
    if still_open:
        return max(still_open, key=lambda p: p['updated_at'])
    done = [p for p in pulls if p['state'] == 'merged']
    if done:
        return max(done, key=lambda p: p['merged_at'])
    return max(pulls, key=lambda p: p['updated_at'])


def colcon_dirs(directory: Path) -> Dict[str, Path]:
    """The colcon output directories of ``directory``, recognized by colcon's own markers."""
    found: Dict[str, Path] = {}
    build, install, log = directory / 'build', directory / 'install', directory / 'log'
    try:
        if not build.is_symlink() and (
                (build / '.built_by').is_file() or (build / 'COLCON_IGNORE').is_file()):
            found['build'] = build
        if not install.is_symlink() and (
                (install / '.colcon_install_layout').is_file()
                or (install / 'COLCON_IGNORE').is_file()):
            found['install'] = install
        if not log.is_symlink() and (log / 'COLCON_IGNORE').is_file():
            found['log'] = log
    except OSError:
        return {}
    return found


def find_workspace(top: Path) -> Optional[Path]:
    """The colcon workspace the repository is built in: itself, or a few levels above it."""
    for directory in [top] + list(top.parents)[:WORKSPACE_LEVELS]:
        dirs = colcon_dirs(directory)
        if 'build' in dirs or 'install' in dirs:
            return directory
    return None


def parse_time(text: str) -> Optional[float]:
    try:
        return datetime.datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


class Cleanup:
    """Collects what one repository holds after its pull requests, and plans the removal."""

    def __init__(self, cwd: Optional[str] = None, fetch: Optional[Callable] = api_get,
                 token: Optional[str] = None, profile=None) -> None:
        self.top = gitinfo.toplevel(cwd)
        self.fetch, self.token = fetch, token
        self.online = fetch is not None
        self.profile = profile or profile_mod.detect(self.top)
        self.names = merged.long_lived_names(self.profile, self.top)
        self.notes: List[str] = []
        self.repos: Dict[str, str] = {}
        for name, url in gitinfo.remotes(self.top):
            parts = gitinfo.normalize_remote(url).split('/')
            if len(parts) == 3 and parts[0] == 'github.com':
                self.repos[name] = f'{parts[1]}/{parts[2]}'
        self._bases: Optional[List[str]] = None
        if self.online and not self.repos:
            self.online = False
            self.notes.append('no remote of this repository is on github.com, so the plan '
                              'rests on the local refs alone')

    # --- git, read-only ------------------------------------------------------

    def git(self, args: List[str], cwd: Optional[str] = None) -> Tuple[int, str]:
        env = dict(os.environ, GIT_OPTIONAL_LOCKS='0')
        proc = subprocess.run(['git'] + args, cwd=cwd or self.top, capture_output=True,
                              text=True, errors='replace', env=env, check=False)
        return proc.returncode, proc.stdout

    def rev(self, ref: str) -> str:
        code, out = self.git(['rev-parse', '--verify', '--quiet', ref + '^{commit}'])
        return out.strip() if code == 0 else ''

    def is_ancestor(self, commit: str, ref: str) -> bool:
        return bool(commit and ref) and \
            self.git(['merge-base', '--is-ancestor', commit, ref])[0] == 0

    def dirty(self, path: str, untracked: bool = False) -> bool:
        mode = 'normal' if untracked else 'no'
        code, out = self.git(['status', '--porcelain', f'--untracked-files={mode}'], path)
        return code != 0 or bool(out.strip())

    def worktrees(self) -> List[str]:
        _, out = self.git(['worktree', 'list', '--porcelain'])
        return [os.path.realpath(line[len('worktree '):]) for line in out.splitlines()
                if line.startswith('worktree ')]

    # --- GitHub, read-only ---------------------------------------------------

    def base_repos(self) -> List[str]:
        """Where a pull request from this clone can live: each remote, and a fork's parent."""
        if self._bases is None:
            found: List[str] = []
            for full in self.repos.values():
                if full.lower() not in [f.lower() for f in found]:
                    found.append(full)
            for full in list(found):
                try:
                    info = self.fetch(f'/repos/{full}', self.token)
                except ApiError as exc:
                    if exc.status in (0, 401, 403, 429):
                        raise
                    continue
                parent = ((info.get('parent') or {}).get('full_name') or '') \
                    if info.get('fork') else ''
                if parent and parent.lower() not in [f.lower() for f in found]:
                    found.insert(0, parent)
            self._bases = found
        return self._bases

    def pulls_for(self, branch: merged.Branch) -> List[dict]:
        remote = branch.upstream_remote if branch.upstream_remote in self.repos else \
            'origin' if 'origin' in self.repos else next(iter(self.repos), '')
        if not remote:
            return []
        owner = self.repos[remote].split('/')[0]
        ref = branch.upstream_branch or branch.name
        head = urllib.parse.quote(f'{owner}:{ref}', safe=':')
        found = []
        for base in self.base_repos():
            data = self.fetch(f'/repos/{base}/pulls?state=all&head={head}&sort=updated'
                              '&direction=desc&per_page=30', self.token)
            for raw in data if isinstance(data, list) else []:
                pr = simplify(raw, base)
                # GitHub ignores a head filter it cannot parse and then lists every pull
                # request, so each answer is checked against the branch that was asked for.
                if pr['head_ref'] == ref and owner.lower() in (
                        pr['head_owner'], pr['head_repo'].split('/')[0]):
                    found.append(pr)
        return found

    def find_pr(self, branch: merged.Branch) -> Optional[dict]:
        if not self.online:
            return None
        try:
            return choose(self.pulls_for(branch), branch.tip)
        except (ApiError, KeyError, TypeError, AttributeError) as exc:
            self.online = False
            self.notes.append(f'GitHub could not be asked ({exc}); the plan rests on the local '
                              'refs alone from here on')
            return None

    def packages_of(self, item: Item) -> List[str]:
        """The ROS packages a merged pull request changed, named by their package.xml."""
        pr = item.pr
        if pr is None or not self.online:
            return []
        owner, repo = pr['repo'].split('/')
        try:
            files = [f.get('filename', '') for f in
                     changed_files(owner, repo, pr['number'], self.fetch, self.token)]
        except (ApiError, KeyError, TypeError, AttributeError):
            return []
        tip = item.branch.tip
        _, out = self.git(['ls-tree', '-r', '--name-only', '-z', tip])
        dirs = package_dirs_from_paths(p for p in out.split('\0') if p)
        names = set()
        for path in files:
            found = nearest_package_dir(path, dirs)
            if found is None:
                continue
            xml_path = f'{found}/package.xml' if found else 'package.xml'
            code, xml = self.git(['show', f'{tip}:{xml_path}'])
            name = package_name_from_xml(xml if code == 0 else '', os.path.basename(found))
            if PACKAGE_RE.match(name or ''):
                names.add(name)
        return sorted(names)

    # --- decisions -----------------------------------------------------------

    def decide(self, branch: merged.Branch, pr: Optional[dict]) -> Tuple[str, str]:
        in_base = branch.state == merged.MERGED
        where = branch.base or 'a base branch'
        if branch.state == merged.FRESH:
            return KEEP, 'it has no commits of its own yet'
        if pr is None:
            if in_base:
                found = 'no pull request was found, and ' if self.online else ''
                return DELETE, f'{found}{HOW[branch.how]} {where}'
            if branch.state == merged.UNKNOWN:
                return KEEP, 'it could not be compared with a base branch'
            lead = 'its remote branch is gone, but ' if branch.state == merged.GONE else ''
            found = 'no pull request was found, and ' if self.online else ''
            return KEEP, f'{lead}{found}{branch.ahead} commit(s) are not in {where}'
        label = f'{pr["repo"]}#{pr["number"]}'
        if pr['state'] == 'merged':
            head = pr['head_sha']
            known = bool(self.rev(head))
            if branch.tip == head or in_base or (known and self.is_ancestor(branch.tip, head)):
                return DELETE, f'{label} was merged into {pr["base"]} on {pr["merged_at"][:10]}'
            if not known:
                return KEEP, (f'{label} is merged, but its head commit {head[:10]} is not in '
                              f'this clone, so the branch (tip {branch.tip[:10]}) cannot be '
                              'compared with what was merged; fetch and ask again')
            return KEEP, (f'{label} is merged, but the branch holds commits that were not part '
                          f'of it (branch tip {branch.tip[:10]}, merged head {head[:10]})')
        if pr['state'] == 'open':
            return KEEP, f'{label} is open'
        if in_base:
            return DELETE, (f'{label} was closed without a merge, and {HOW[branch.how]} '
                            f'{where} anyway')
        return KEEP, (f'{label} was closed without a merge, and {branch.ahead} commit(s) exist '
                      'only on this branch; delete it yourself if the work is abandoned')

    # --- the plan ------------------------------------------------------------

    def _update(self, name: str) -> Optional[Tuple[dict, str]]:
        """The fast-forward of a local base branch to its upstream, when it is behind."""
        code, out = self.git(['rev-parse', '--abbrev-ref', '--symbolic-full-name',
                              f'{name}@{{upstream}}'])
        upstream = out.strip() if code == 0 else ''
        local, remote = self.rev('refs/heads/' + name), self.rev(upstream) if upstream else ''
        if not remote or local == remote:
            return None
        if self.is_ancestor(local, remote):
            return ({'kind': 'update', 'command': f'git merge --ff-only {q(upstream)}',
                     'why': f'{name} is behind {upstream}'}, remote)
        self.notes.append(f'{name} holds commits that are not in {upstream}, so it is left as '
                          'it is')
        return None

    def _leave(self, item: Item) -> Optional[Tuple[List[dict], str, str]]:
        """Steps that move the worktree off a branch about to be deleted: (steps, name, sha)."""
        base = item.branch.base
        name = item.pr['base'] if item.pr else base.rsplit('/', 1)[-1]
        if not name:
            return None
        remote_ref = base if base.endswith('/' + name) and self.rev(base) else ''
        if not remote_ref:
            order = sorted(self.git(['remote'])[1].split(),
                           key=lambda r: {'upstream': 0, 'origin': 1}.get(r, 2))
            remote_ref = next((f'{r}/{name}' for r in order
                               if self.rev(f'refs/remotes/{r}/{name}')), '')
        why = f'{item.branch.name} is checked out here and is about to be deleted'
        local = self.rev('refs/heads/' + name)
        _, held = self.git(['for-each-ref', '--format=%(worktreepath)', 'refs/heads/' + name])
        held = held.strip()
        if local and held and os.path.realpath(held) != os.path.realpath(self.top):
            target = remote_ref or name
            return ([{'kind': 'switch', 'command': f'git switch --detach {q(target)}',
                      'why': f'{why}; {name} is checked out in {held}, so this worktree is '
                             f'detached at {target}'}], '', self.rev(target))
        if local:
            steps = [{'kind': 'switch', 'command': f'git switch {q(name)}', 'why': why}]
            update = self._update(name)
            if update:
                steps.append(update[0])
            return steps, name, update[1] if update else local
        if remote_ref:
            return ([{'kind': 'switch', 'command': f'git switch --track {q(remote_ref)}',
                      'why': f'{why}; there is no local {name} yet, so this creates it'}],
                    name, self.rev(remote_ref))
        return None

    def _build_steps(self, deleted: List[Item]) -> List[dict]:
        top = Path(self.top)
        workspace = find_workspace(top)
        if workspace is None:
            return []
        dirs = colcon_dirs(workspace)
        if workspace == top:
            _, tracked = self.git(['ls-files', '--'] + sorted(dirs))
            if tracked.strip() or not dirs:
                return []
            return [{'kind': 'build',
                     'command': 'rm -rf ' + ' '.join(q(dirs[k]) for k in sorted(dirs)),
                     'why': 'colcon output inside the repository, left by the builds of the '
                            'merged work'}]
        for item in deleted:
            item.packages = self.packages_of(item)
        packages = sorted({p for item in deleted for p in item.packages})
        isolated = True
        try:
            isolated = (workspace / 'install' / '.colcon_install_layout').read_text(
                encoding='utf-8').strip() != 'merged'
        except OSError:
            pass
        targets = []
        for package in packages:
            if 'build' in dirs and (dirs['build'] / package).is_dir():
                targets.append(dirs['build'] / package)
            if isolated and 'install' in dirs and (dirs['install'] / package).is_dir():
                targets.append(dirs['install'] / package)
        if not targets:
            return []
        built = sorted({t.name for t in targets})
        self.notes.append(f'after the removal, rebuild in {workspace}: colcon build '
                          f'--packages-select {" ".join(built)}')
        if not isolated:
            self.notes.append(f'{workspace / "install"} is a merged install space, so only the '
                              'build directories are removed; the rebuild overwrites the rest')
        return [{'kind': 'build', 'command': 'rm -rf ' + ' '.join(q(t) for t in targets),
                 'why': 'build output of the packages the merged pull requests changed ('
                        + ', '.join(built) + f'), in the workspace {workspace}'}]

    def _kit_steps(self, items: List[Item], deleted: List[Item]) -> List[dict]:
        steps = []
        kit = Path(self.top) / '.ros2-agent-kit'
        packet = kit / PACKET
        merged_at = [parse_time(i.pr['merged_at']) for i in deleted
                     if i.pr and i.pr['state'] == 'merged']
        merged_at = [t for t in merged_at if t is not None]
        unsubmitted = [i for i in items if i.action == KEEP and i.pr is None
                       and i.branch.state in (merged.OPEN, merged.GONE)]
        try:
            written = packet.stat().st_mtime if packet.is_file() else None
        except OSError:
            written = None
        if written is not None and merged_at and written < max(merged_at) and not unsubmitted:
            steps.append({'kind': 'packet', 'command': f'rm -f {q(packet)}',
                          'why': 'the packet of a pull request that is merged; the description '
                                 'lives on GitHub now'})
        if (kit / 'evidence.jsonl').is_file():
            steps.append({'kind': 'ledger',
                          'command': f'python3 {q(GATE)} --cwd {q(self.top)} evidence --prune',
                          'why': 'evidence recorded for commits that are no longer the tip of '
                                 'a branch can never match a tree again'})
        return steps

    def plan(self, items: List[Item]) -> List[dict]:
        steps: List[dict] = []
        head_sha = self.rev('HEAD')
        _, head_name = self.git(['symbolic-ref', '--quiet', '--short', 'HEAD'])
        head_name = head_name.strip()
        tree_dirty = self.dirty(self.top)
        settled = False  # the worktree ends on a base branch with nothing in progress

        # Branches held by another worktree first: one that stays must not start a plan.
        trees = self.worktrees()
        removals: List[dict] = []
        for item in items:
            path = item.branch.worktree
            if item.action != DELETE or item.branch.current or not path:
                continue
            if trees and os.path.realpath(path) == trees[0]:
                item.action, item.reason = KEEP, (
                    f'{item.reason}, but it is checked out in the main worktree {path}; '
                    'switch that worktree to another branch first')
            elif self.dirty(path, untracked=True):
                item.action, item.reason = KEEP, (
                    f'{item.reason}, but its worktree {path} holds uncommitted or untracked '
                    'files')
            else:
                removals.append({'kind': 'worktree',
                                 'command': f'git worktree remove {q(path)}',
                                 'why': f'the worktree of {item.branch.name}, which has no '
                                        'changes'})

        current = next((i for i in items if i.branch.current and i.action == DELETE), None)
        if current is not None:
            move = None if tree_dirty else self._leave(current)
            if tree_dirty:
                current.action, current.reason = KEEP, (
                    current.reason + ', but it is checked out and the working tree has '
                    'uncommitted changes; commit, stash, or discard them and ask again')
            elif move is None:
                current.action, current.reason = KEEP, (
                    current.reason + ', but it is checked out and no base branch to switch '
                    'to was found')
            else:
                steps.extend(move[0])
                head_name, head_sha, settled = move[1], move[2], True
        elif head_name and merged.is_long_lived(head_name, self.names) and not tree_dirty:
            settled = True
            if any(i.action == DELETE for i in items):
                update = self._update(head_name)
                if update:
                    steps.append(update[0])
                    head_sha = update[1]

        steps.extend(removals)
        deleted = [i for i in items if i.action == DELETE]
        plain: List[Item] = []
        forced: List[dict] = []
        for item in deleted:
            branch = item.branch
            upstream = self.rev(branch.upstream) if branch.upstream else ''
            if self.is_ancestor(branch.tip, upstream or head_sha):
                plain.append(item)
                continue
            forced.append({
                'kind': 'branch', 'command': f'git branch -D {q(branch.name)}',
                'why': f'{item.reason}; git cannot see that merge in the history, so -D is '
                       f'needed, and "git branch {branch.name} {branch.tip[:10]}" restores '
                       'the branch'})
        if plain:
            steps.append({
                'kind': 'branch',
                'command': 'git branch -d ' + ' '.join(q(i.branch.name) for i in plain),
                'why': plain[0].reason if len(plain) == 1 else
                'git sees these merges itself, in the history or in the remote branch, so '
                'the safe -d is enough'})
        steps.extend(forced)

        leftovers: Dict[str, List[str]] = {}
        for item in deleted:
            branch, pr = item.branch, item.pr
            remote, ref = branch.upstream_remote, branch.upstream_branch
            if not (pr and pr['state'] == 'merged' and remote in self.repos and ref):
                continue
            if merged.is_long_lived(ref, self.names):
                continue
            if pr['head_repo'] != self.repos[remote].lower():
                continue
            if self.rev(f'refs/remotes/{remote}/{ref}') != pr['head_sha']:
                continue
            leftovers.setdefault(remote, []).append(ref)
        for remote, refs in leftovers.items():
            what, it = ('the branch, at the commit', 'it') if len(refs) == 1 else \
                ('these branches, each at the commit', 'them')
            steps.append({'kind': 'remote-branch', 'remote': True, 'optional': True,
                          'command': f'git push {q(remote)} --delete '
                                     + ' '.join(q(r) for r in refs),
                          'why': f'{self.repos[remote]} still has {what} that was merged; '
                                 f'this deletes {it} on GitHub'})

        if deleted and settled:
            steps.extend(self._build_steps(deleted))
        if deleted:
            steps.extend(self._kit_steps(items, deleted))
        for step in steps:
            step.setdefault('remote', False)
            step.setdefault('optional', False)
        return steps

    def stashes(self, deleted: List[Item]) -> None:
        _, out = self.git(['stash', 'list', '--format=%gd%x00%gs'])
        names = {i.branch.name for i in deleted}
        for line in out.splitlines():
            ref, _, subject = line.partition('\0')
            m = re.match(r'(?:WIP on|On) (.+?):', subject)
            if m and m.group(1) in names:
                self.notes.append(f'{ref} was made on {m.group(1)}; it is kept, look at it '
                                  f'with "git stash show -p {ref}"')

    def fetch_age(self) -> None:
        code, common = self.git(['rev-parse', '--git-common-dir'])
        if code != 0:
            return
        marker = Path(self.top, common.strip()) / 'FETCH_HEAD'
        try:
            age = time.time() - marker.stat().st_mtime
        except OSError:
            self.notes.append('this clone has no record of a fetch; run "git fetch --all '
                              '--prune" and ask again, because the local refs decide what '
                              'counts as merged')
            return
        if age > STALE_FETCH:
            self.notes.append(f'the last fetch was {int(age // 3600)} hour(s) ago; run "git '
                              'fetch --all --prune" and ask again for a current answer')

    def collect(self, only: Optional[List[str]] = None, limit: int = MAX_BRANCHES) -> dict:
        found = merged.inspect(self.profile, self.top)
        if only:
            missing = [n for n in only if n not in {b.name for b in found}]
            for name in missing:
                self.notes.append(f'{name} is not a local topic branch of this repository')
            found = [b for b in found if b.name in only]
        if len(found) > limit:
            self.notes.append(f'only the {limit} most recent of {len(found)} branches were '
                              'looked at')
            found = found[:limit]
        items = []
        for branch in found:
            pr = None if branch.state == merged.FRESH else self.find_pr(branch)
            action, reason = self.decide(branch, pr)
            items.append(Item(branch, pr, action, reason))
        steps = self.plan(items)
        self.stashes([i for i in items if i.action == DELETE])
        self.fetch_age()
        return {'repository': self.top, 'online': self.online,
                'branches': [i.to_dict() for i in items], 'plan': steps, 'notes': self.notes}


def wait_for(poll: Callable[[], dict], timeout: float, interval: float,
             sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic,
             log: Callable[[str], None] = lambda _msg: None) -> dict:
    """Poll a pull request until it is no longer open, or the time is up."""
    start, said = clock(), False
    while True:
        pr = poll()
        if pr['state'] != 'open' or clock() - start + interval > timeout:
            return pr
        if not said:
            said = True
            log(f'{pr["repo"]}#{pr["number"]}: open, waiting')
        sleep(interval)


def render(report: dict) -> str:
    out = [f'Cleanup plan for {report["repository"]}']
    for action, title in ((DELETE, 'remove'), (KEEP, 'keep')):
        rows = [b for b in report['branches'] if b['action'] == action]
        if rows:
            out.append(f'{title}:')
            out.extend(f'  {b["name"]}: {b["reason"]}' for b in rows)
    if report['plan']:
        out.append('commands, in this order:')
        for number, step in enumerate(report['plan'], 1):
            mark = '  [changes GitHub, optional]' if step['remote'] else ''
            out.append(f'  {number}. {step["command"]}{mark}')
            out.append(f'       {step["why"]}')
    else:
        out.append('nothing to remove')
    out.extend(f'note: {note}' for note in report['notes'])
    return '\n'.join(out)


def wait_main(args, token: Optional[str]) -> int:
    if args.pull:
        owner, repo, number = parse_pr_spec(args.pull)
        full = f'{owner}/{repo}'
    else:
        cleanup = Cleanup(args.cwd, api_get, token)
        _, current = cleanup.git(['symbolic-ref', '--quiet', '--short', 'HEAD'])
        wanted = args.branch[0] if args.branch else current.strip()
        branch = next((b for b in merged.inspect(cleanup.profile, cleanup.top)
                       if b.name == wanted), None)
        pr = cleanup.find_pr(branch) if branch else None
        if pr is None:
            for note in cleanup.notes:
                print(f'note: {note}', file=sys.stderr)
            print(f'no pull request found for the branch {wanted or "(detached HEAD)"}')
            return 4
        full, number = pr['repo'], pr['number']
    seen: List[dict] = []

    def poll() -> dict:
        try:
            seen.append(simplify(api_get(f'/repos/{full}/pulls/{number}', token), full))
        except ApiError:
            if not seen:
                raise
            # One failed request must not end a long wait; the last answer still stands.
        return seen[-1]

    pr = wait_for(poll, args.timeout, max(args.interval, 30.0),
                  log=lambda msg: print(msg, file=sys.stderr, flush=True))
    label = f'{pr["repo"]}#{pr["number"]}'
    if pr['state'] == 'merged':
        print(f'{label} was merged into {pr["base"]} on {pr["merged_at"][:10]}; run "git fetch '
              '--all --prune" and then this script without --wait for the cleanup plan')
        return 0
    if pr['state'] == 'open':
        print(f'{label} is still open; gave up waiting')
        return 3
    print(f'{label} was closed without a merge; nothing is cleaned up for it')
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('pull', nargs='?', help='with --wait: the PR as org/repo#number or a URL')
    ap.add_argument('--branch', action='append', default=[],
                    help='look at this local branch only; may be given more than once')
    ap.add_argument('--cwd', help='repository directory (default: current directory)')
    ap.add_argument('--offline', action='store_true',
                    help='do not ask GitHub; decide from the local refs alone')
    ap.add_argument('--json', action='store_true', help='emit JSON')
    ap.add_argument('--wait', action='store_true',
                    help='poll one pull request until it is merged or closed')
    ap.add_argument('--timeout', type=float, default=3600.0,
                    help='seconds to wait with --wait (default: 3600)')
    ap.add_argument('--interval', type=float, default=120.0,
                    help='seconds between polls with --wait (default: 120)')
    args = ap.parse_args(argv)
    if args.pull and not args.wait:
        ap.error('a pull request is only given with --wait; the plan covers the local branches')

    try:
        token = None if args.offline else get_token()
        if not args.offline and not token:
            print('warning: no GitHub token found; using the unauthenticated API (low rate '
                  'limit)', file=sys.stderr)
        if args.wait:
            return wait_main(args, token)
        cleanup = Cleanup(args.cwd, None if args.offline else api_get, token)
        report = cleanup.collect(args.branch or None)
    except (ValueError, ApiError, KeyError, TypeError, OSError, gitinfo.GitError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, default=str) if args.json else render(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
