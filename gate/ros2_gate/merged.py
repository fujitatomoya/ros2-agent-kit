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

"""Local branches whose work is already in a base branch (design section 8.8).

A pull request that was merged leaves its topic branch behind. This module finds those
branches from the local repository alone: no network, and nothing is written, so the answer
is as fresh as the last ``git fetch``. Whether a pull request was merged is GitHub's to say;
``tools/pr_cleanup.py`` asks it and builds on the facts collected here.

A branch is ``merged`` when one of these holds against a base branch:

  ancestor  every commit of the branch is in the base (merge commit or fast-forward)
  patch     every commit has a commit with the same patch in the base (rebase merge)
  squash    the combined change of the branch is one commit in the base (squash merge)

``gone`` means the remote branch it tracked was deleted while its commits are not in any
base, which is a pull request that was merged in a way the patches cannot show, or closed.
``fresh`` is a branch without work of its own yet, and ``open`` is everything else.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import asdict, dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import distros, gitinfo
from .profile import Profile

GATE = 'G5'

MERGED, GONE, OPEN, FRESH, UNKNOWN = 'merged', 'gone', 'open', 'fresh', 'unknown'
ANCESTOR, PATCH, SQUASH = 'ancestor', 'patch', 'squash'

# Names of branches that hold a line of development and never the work of one pull request.
LONG_LIVED = ('main', 'master', 'develop', 'development', 'devel', 'dev', 'trunk', 'staging',
              'production', 'release', 'gh-pages')
LONG_LIVED_PREFIXES = ('release/', 'releases/')
LONG_LIVED_SUFFIXES = ('-devel',)

# The session-start hook looks at the most recent branches only, and gives up after a while.
HOOK_LIMIT = 20
HOOK_BUDGET = 2.5
MAX_BASES = 16
MAX_LOG = 1000
MAX_PATHS = 100
MAX_NAMES = 5

_DIFF_CONFIG = ['-c', 'diff.noprefix=false', '-c', 'diff.mnemonicPrefix=false',
                '--literal-pathspecs']
_DIFF_OPTIONS = ['--no-color', '--no-ext-diff', '--no-textconv', '--no-renames']
_FIELDS = ('%(refname)', '%(objectname)', '%(upstream:remotename)', '%(upstream:remoteref)',
           '%(upstream:short)', '%(upstream:track)', '%(HEAD)', '%(committerdate:unix)',
           '%(worktreepath)')


class _OutOfTime(Exception):
    pass


class _Clock:
    """The time left for the git calls of one inspection; no budget means no limit."""

    def __init__(self, budget: Optional[float]) -> None:
        self.end = None if budget is None else time.monotonic() + budget

    def left(self) -> Optional[float]:
        if self.end is None:
            return None
        left = self.end - time.monotonic()
        if left <= 0:
            raise _OutOfTime()
        return left


@dataclass
class Branch:
    name: str
    tip: str
    upstream: str = ''          # the configured upstream, such as origin/fix-lifetime
    upstream_remote: str = ''   # origin
    upstream_branch: str = ''   # fix-lifetime
    upstream_gone: bool = False
    current: bool = False       # checked out in the worktree that was inspected
    worktree: str = ''          # the worktree it is checked out in, if any
    state: str = UNKNOWN
    how: str = ''
    base: str = ''              # the base ref the state was decided against
    ahead: int = 0              # commits that are in no base

    def to_dict(self) -> dict:
        return asdict(self)


def _env() -> dict:
    env = dict(os.environ)
    env['GIT_OPTIONAL_LOCKS'] = '0'
    return env


def _git(args: Sequence[str], cwd: Optional[str], clock: _Clock) -> Tuple[int, str]:
    try:
        proc = subprocess.run(['git'] + list(args), cwd=cwd, capture_output=True, text=True,
                              errors='replace', timeout=clock.left(), env=_env(), check=False)
    except subprocess.TimeoutExpired as exc:
        raise _OutOfTime() from exc
    except FileNotFoundError as exc:
        raise gitinfo.GitError('git is not installed or not on PATH') from exc
    return proc.returncode, proc.stdout


def _patch_ids(args: Sequence[str], cwd: Optional[str], clock: _Clock) -> List[str]:
    """The patch ids of what ``git <args>`` prints, through ``git patch-id --stable``."""
    left = clock.left()
    try:
        source = subprocess.Popen(['git'] + list(args), cwd=cwd, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=_env())
        sink = subprocess.Popen(['git', 'patch-id', '--stable'], cwd=cwd, stdin=source.stdout,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=_env())
    except FileNotFoundError as exc:
        raise gitinfo.GitError('git is not installed or not on PATH') from exc
    source.stdout.close()
    try:
        out, _ = sink.communicate(timeout=left)
        source.wait(timeout=left)
    except subprocess.TimeoutExpired as exc:
        for proc in (source, sink):
            proc.kill()
            proc.wait()
        raise _OutOfTime() from exc
    return [line.split()[0] for line in out.decode('ascii', 'replace').splitlines()
            if line.strip()]


def is_long_lived(name: str, extra: Iterable[str] = ()) -> bool:
    """True for a branch name that is a line of development: ``main``, ``rolling``, ``jazzy``."""
    low = name.lower()
    return (low in LONG_LIVED or low in {e.lower() for e in extra}
            or low.startswith(LONG_LIVED_PREFIXES) or low.endswith(LONG_LIVED_SUFFIXES))


def _long_lived_names(profile: Profile, cwd: Optional[str], clock: _Clock) -> Set[str]:
    names = {d.name for d in distros.load()}
    target = profile.rule('branching.target')
    if isinstance(target, str) and target:
        names.add(target)
    _, out = _git(['for-each-ref', '--format=%(refname)%00%(symref)', 'refs/remotes'], cwd,
                  clock)
    for line in out.splitlines():
        ref, _, target_ref = line.partition('\0')
        if ref.endswith('/HEAD') and target_ref.startswith('refs/remotes/'):
            names.add(target_ref.split('/', 3)[3])
    return names


def long_lived_names(profile: Profile, cwd: Optional[str] = None) -> Set[str]:
    """The profile's target branch, every distribution, and the default branch of each remote."""
    try:
        return _long_lived_names(profile, cwd, _Clock(None))
    except (gitinfo.GitError, OSError):
        return set()


def _local_branches(cwd: Optional[str], clock: _Clock) -> List[Tuple[Branch, int]]:
    fields = list(_FIELDS)
    code, out = _git(['for-each-ref', '--format=' + '%00'.join(fields), 'refs/heads'], cwd,
                     clock)
    if code != 0:
        # git before 2.23 does not know %(worktreepath).
        fields.pop()
        code, out = _git(['for-each-ref', '--format=' + '%00'.join(fields), 'refs/heads'],
                         cwd, clock)
        if code != 0:
            return []
    result = []
    for line in out.splitlines():
        parts = line.split('\0')
        if len(parts) < 8 or not parts[0].startswith('refs/heads/'):
            continue
        remote = parts[2] if parts[2] != '.' else ''
        remote_branch = parts[3][len('refs/heads/'):] if parts[3].startswith('refs/heads/') \
            else ''
        branch = Branch(name=parts[0][len('refs/heads/'):], tip=parts[1],
                        upstream=parts[4] if remote else '', upstream_remote=remote,
                        upstream_branch=remote_branch if remote else '',
                        upstream_gone='gone' in parts[5] and bool(remote),
                        current=parts[6] == '*', worktree=parts[8] if len(parts) > 8 else '')
        try:
            when = int(parts[7])
        except ValueError:
            when = 0
        result.append((branch, when))
    return result


def _base_refs(names: Set[str], target: Optional[str], cwd: Optional[str],
               clock: _Clock) -> List[str]:
    """Refs of the long-lived branches, remote-tracking first, one per distinct commit.

    ``upstream`` comes before ``origin``, and the profile's target before the other names, so
    the first base that holds a branch is the one a human would name.
    """
    _, out = _git(['for-each-ref', '--format=%(refname)%00%(objectname)%00%(symref)',
                   'refs/remotes', 'refs/heads'], cwd, clock)
    found = []
    for line in out.splitlines():
        ref, sha, symref = (line.split('\0') + ['', ''])[:3]
        if symref:
            continue
        if ref.startswith('refs/remotes/'):
            remote, _, name = ref[len('refs/remotes/'):].partition('/')
            rank = {'upstream': 0, 'origin': 1}.get(remote, 2)
            short = f'{remote}/{name}'
        else:
            name = short = ref[len('refs/heads/'):]
            rank = 3
        if name and is_long_lived(name, names):
            found.append((rank, 0 if name == target else 1, name, short, sha))
    seen: Set[str] = set()
    result = []
    for _, _, _, short, sha in sorted(found):
        if sha not in seen:
            seen.add(sha)
            result.append(short)
    return result[:MAX_BASES]


def _is_ancestor(commit: str, ref: str, cwd: Optional[str], clock: _Clock) -> bool:
    return _git(['merge-base', '--is-ancestor', commit, ref], cwd, clock)[0] == 0


def _nearest_base(branch: Branch, bases: List[str], cwd: Optional[str],
                  clock: _Clock) -> Tuple[str, int]:
    """``(the base the branch started from, commits of the branch that are in no base)``."""
    _, out = _git(['rev-list', '--reverse', branch.tip, '--not'] + bases, cwd, clock)
    own = out.split()
    if not own:
        return '', 0
    code, parent = _git(['rev-parse', '--verify', '--quiet', own[0] + '^'], cwd, clock)
    parent = parent.strip()
    if code == 0 and parent:
        for base in bases:
            if _is_ancestor(parent, base, cwd, clock):
                return base, len(own)
    return '', len(own)


def _every_commit_picked(base: str, tip: str, cwd: Optional[str], clock: _Clock) -> bool:
    """Rebase merge: ``git cherry`` finds the patch of every commit in the base."""
    code, out = _git(['cherry', base, tip], cwd, clock)
    lines = [line for line in out.splitlines() if line.strip()]
    return code == 0 and bool(lines) and all(line.startswith('-') for line in lines)


def _squashed(base: str, tip: str, cwd: Optional[str], clock: _Clock) -> bool:
    """Squash merge: one commit in the base carries the combined change of the branch."""
    code, fork = _git(['merge-base', base, tip], cwd, clock)
    fork = fork.strip()
    if code != 0 or not fork:
        return False
    _, out = _git(['diff', '--name-only', '-z', '--no-renames', fork, tip], cwd, clock)
    paths = [p for p in out.split('\0') if p]
    if not paths:
        return False
    mine = _patch_ids(_DIFF_CONFIG + ['diff'] + _DIFF_OPTIONS + [fork, tip], cwd, clock)
    if not mine:
        return False
    log = _DIFF_CONFIG + ['log', '-p', '--format=commit %H', '--no-merges',
                          f'--max-count={MAX_LOG}'] + _DIFF_OPTIONS + [f'{fork}..{base}']
    if len(paths) <= MAX_PATHS:
        # The squash commit touches the same files, so only their history has to be read.
        log += ['--'] + paths
    return mine[0] in _patch_ids(log, cwd, clock)


def _has_no_work(branch: Branch, names: Set[str], cwd: Optional[str], clock: _Clock) -> bool:
    """A branch that was created and never moved, and was not pushed under its own name."""
    if branch.upstream_branch and not is_long_lived(branch.upstream_branch, names):
        return False
    _, out = _git(['reflog', 'show', '--format=%gs', '-n', '2', 'refs/heads/' + branch.name],
                  cwd, clock)
    return len([line for line in out.splitlines() if line.strip()]) <= 1


def _classify(branch: Branch, bases: List[str], holders: Dict[str, str], names: Set[str],
              cwd: Optional[str], clock: _Clock) -> None:
    if branch.name in holders:
        branch.base = holders[branch.name]
        if _has_no_work(branch, names, cwd, clock):
            branch.state = FRESH
        else:
            branch.state, branch.how = MERGED, ANCESTOR
        return
    branch.base, branch.ahead = _nearest_base(branch, bases, cwd, clock)
    if branch.base:
        if _every_commit_picked(branch.base, branch.tip, cwd, clock):
            branch.state, branch.how = MERGED, PATCH
            return
        if _squashed(branch.base, branch.tip, cwd, clock):
            branch.state, branch.how = MERGED, SQUASH
            return
    branch.state = GONE if branch.upstream_gone else OPEN


def inspect(profile: Profile, cwd: Optional[str] = None, limit: Optional[int] = None,
            budget: Optional[float] = None) -> List[Branch]:
    """Every local topic branch with its state, the most recently committed first.

    Long-lived branches are left out. ``limit`` keeps the newest branches only, and ``budget``
    is the time in seconds after which the remaining branches stay ``unknown``.
    """
    clock = _Clock(budget)
    try:
        if not gitinfo.is_repository(cwd):
            return []
        names = _long_lived_names(profile, cwd, clock)
        target = profile.rule('branching.target')
        listed = _local_branches(cwd, clock)
        topics = [b for b, _ in sorted(listed, key=lambda item: -item[1])
                  if not is_long_lived(b.name, names)]
        if limit is not None:
            topics = topics[:limit]
        if not topics:
            return []
        bases = _base_refs(names, target if isinstance(target, str) else None, cwd, clock)
        if not bases:
            return topics
        holders: Dict[str, str] = {}
        for base in bases:
            _, out = _git(['for-each-ref', '--format=%(refname)', '--merged', base,
                           'refs/heads'], cwd, clock)
            for line in out.splitlines():
                holders.setdefault(line[len('refs/heads/'):], base)
    except (_OutOfTime, gitinfo.GitError, OSError):
        return []
    for branch in topics:
        try:
            _classify(branch, bases, holders, names, cwd, clock)
        except _OutOfTime:
            break
        except (gitinfo.GitError, OSError):
            branch.state = UNKNOWN
    return topics


def describe(branch: Branch) -> str:
    """One line for a branch, for ``ros2-gate merged-branches``."""
    base = branch.base or 'a base branch'
    if branch.state == MERGED:
        how = {ANCESTOR: f'its commits are in {base}',
               PATCH: f'every commit has an equal patch in {base}',
               SQUASH: f'its combined change is one commit in {base}'}[branch.how]
        text = f'merged, {how}'
    elif branch.state == GONE:
        text = (f'its remote branch {branch.upstream} is gone, and {branch.ahead} commit(s) '
                f'are not in {base}')
    elif branch.state == FRESH:
        text = f'no commits of its own, starts from {base}'
    elif branch.state == OPEN:
        text = f'{branch.ahead} commit(s) are not in {base}'
    else:
        text = 'not inspected'
    where = ' (checked out)' if branch.current else \
        f' (checked out in {branch.worktree})' if branch.worktree else ''
    return f'{branch.name}{where}: {text}; tip {branch.tip[:10]}'


def _names(branches: List[Branch]) -> str:
    shown = ', '.join(b.name for b in branches[:MAX_NAMES])
    more = len(branches) - MAX_NAMES
    return shown + (f', and {more} more' if more > 0 else '')


def notice(branches: Iterable[Branch]) -> str:
    """The session-start sentence about branches that are left over, or '' when there is none."""
    branches = list(branches)
    merged = [b for b in branches if b.state == MERGED]
    gone = [b for b in branches if b.state == GONE]
    parts = []
    if merged:
        parts.append(('the work of 1 local branch is' if len(merged) == 1 else
                      f'the work of {len(merged)} local branches is')
                     + f' already in its base branch ({_names(merged)})')
    if gone:
        parts.append(('the remote branch of 1 local branch is gone'
                      if len(gone) == 1 else
                      f'the remote branches of {len(gone)} local branches are gone')
                     + f' ({_names(gone)})')
    if not parts:
        return ''
    return (' and '.join(parts) + '. Tell the human, and offer the pr-cleanup skill: it asks '
            'GitHub whether the pull requests were merged and removes the branches and the '
            'build output they left, after the human confirms the plan.')


def session_note(profile: Profile, cwd: Optional[str] = None) -> str:
    """G5: the notice for a session start, within the hook's time budget; never raises."""
    try:
        text = notice(inspect(profile, cwd, limit=HOOK_LIMIT, budget=HOOK_BUDGET))
    except Exception:  # a hook must not fail because of an advisory
        return ''
    return f' Left over from earlier work: {text}' if text else ''
