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

"""G9: the size of a change, measured against its base branch (design section 8.9).

A pull request of thousands of lines waits for a review that may never come. ``measure()``
counts the lines a reviewer has to read: added and removed lines of every changed file, without
files that are generated, vendored, or binary, and without files that only moved. It names the
kinds of files, the colcon packages, and the public headers and interface definitions among
them, because a change to an API is discussed before it is written.

The profile gives two numbers, ``change_size.advise_lines`` and ``change_size.limit_lines``,
and says what happens to a pull request over the limit (``change_size.pull_request``). A
repository replaces the numbers in its ``.ros2-gate.json``, which is read from the base
commit, so a branch cannot raise its own limit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Tuple

from . import commit as commit_checks
from . import evidence, gitinfo, verification
from .findings import Report
from .profile import Profile

GATE = 'G9'
MODES = ('allow', 'confirm', 'deny')
SECTION = 'change_size'
WORKTREE, INDEX, TRACKED = 'the working tree', 'the staged changes', 'the tracked files'
CODE, TESTS, DOCUMENTATION = 'code', 'tests', 'documentation'
OUTSIDE = 'files outside a package'

_READ_LIMIT = 1024 * 1024
_MAX_UNTRACKED = 500
_DIFF_ARGS = {WORKTREE: [], TRACKED: [], INDEX: ['--cached']}
_LOCK_FILES = {'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'Cargo.lock', 'poetry.lock',
               'uv.lock', 'Pipfile.lock', 'go.sum'}
_GENERATED_RE = re.compile(r'(?:\.min\.(?:js|css)|_pb2(?:_grpc)?\.py|\.pb\.(?:h|cc|go))$')
_VENDORED_DIRS = {'vendor', 'third_party', 'thirdparty'}
_ATTRIBUTES = ('linguist-generated', 'linguist-vendored')
_TEST_DIRS = {'test', 'tests', 'testing'}
_TEST_FILE_RE = re.compile(r'^(?:test_.+|.+_tests?)\.(?:py|cpp|cc|c|hpp|h)$')
_DOC_DIRS = {'doc', 'docs'}
_DOC_SUFFIXES = {'.md', '.rst', '.adoc', '.dox'}
_INTERFACE_SUFFIXES = {'.msg', '.srv', '.action', '.idl'}
_HEADER_SUFFIXES = {'.h', '.hpp', '.hh', '.hxx'}
_COMMENT_RE = re.compile(r'<!--.*?-->', re.S)
_NAME_RE = re.compile(r'<name>\s*([\w.-]+)\s*</name>')
_DEPEND_RE = re.compile(r'<(?:build_|build_export_|buildtool_|exec_|run_)?depend[^>]*>'
                        r'\s*([\w.-]+)\s*</')

Row = Tuple[str, Optional[int], Optional[int]]   # path, added, removed; None for a binary


@dataclass
class FileChange:
    path: str
    added: int
    removed: int
    kind: str = CODE
    api: bool = False

    @property
    def lines(self) -> int:
        return self.added + self.removed


@dataclass
class Limits:
    """What the profile and the repository say about the size of a change."""

    mode: str = 'allow'
    advise: Optional[int] = None
    limit: Optional[int] = None
    source: str = ''
    notes: List[str] = field(default_factory=list)


@dataclass
class Measurement:
    top: Path
    base_ref: str
    base: str
    target: str
    files: List[FileChange] = field(default_factory=list)
    moved: int = 0
    skipped: List[str] = field(default_factory=list)
    new_packages: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    _packages: Optional[List[Tuple[str, int]]] = None

    @property
    def lines(self) -> int:
        return sum(f.lines for f in self.files)

    @property
    def added(self) -> int:
        return sum(f.added for f in self.files)

    @property
    def removed(self) -> int:
        return sum(f.removed for f in self.files)

    @property
    def api_files(self) -> List[FileChange]:
        return [f for f in self.files if f.api]

    def by_kind(self) -> Dict[str, int]:
        counts = {kind: sum(f.lines for f in self.files if f.kind == kind)
                  for kind in (CODE, TESTS, DOCUMENTATION)}
        return {kind: n for kind, n in counts.items() if n}

    def by_package(self) -> List[Tuple[str, int]]:
        """``(package, lines)`` in dependency order; files outside every package come last."""
        if self._packages is None:
            self._packages = _by_package(self.top, self.files)
        return self._packages

    def to_dict(self) -> dict:
        api = self.api_files
        return {'base_ref': self.base_ref, 'base': self.base, 'measured': self.target,
                'lines': self.lines, 'added': self.added, 'removed': self.removed,
                'files': len(self.files), 'by_kind': self.by_kind(),
                'by_package': [{'name': n, 'lines': c} for n, c in self.by_package()],
                'api': {'files': [f.path for f in api],
                        'removed': sum(f.removed for f in api)},
                'new_packages': self.new_packages, 'moved': self.moved,
                'not_counted': self.skipped, 'notes': self.notes}


# --- what the profile and the repository say ---------------------------------------------------

def mode(profile: Profile) -> str:
    """What happens to a pull request over the limit: ``allow``, ``confirm``, or ``deny``.

    A profile without the rule allows it, so profiles written before G9 keep working; an
    unknown value means ``deny``.
    """
    value = profile.rule(f'{SECTION}.pull_request')
    if value is None:
        return 'allow'
    return value if value in MODES else 'deny'


def _number(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def limits(profile: Profile, cwd: Optional[str] = None, base: Optional[str] = None) -> Limits:
    """The numbers of the profile, replaced by those of ``.ros2-gate.json`` at ``base``."""
    found = Limits(mode(profile), _number(profile.rule(f'{SECTION}.advise_lines')),
                   _number(profile.rule(f'{SECTION}.limit_lines')), f'profile {profile.id}')
    if base:
        text = gitinfo.run_git(['show', f'{base}:{verification.DECLARATION}'], cwd, check=False)
        try:
            section = json.loads(text).get(SECTION) if text.strip() else None
        except (json.JSONDecodeError, AttributeError):
            section = None
            found.notes.append(f'{verification.DECLARATION} on the base branch is not a JSON '
                               'object, so it is ignored')
        if isinstance(section, dict):
            for key, name in (('advise_lines', 'advise'), ('limit_lines', 'limit')):
                if key in section:
                    setattr(found, name, _number(section[key]))
                    found.source = f'{verification.DECLARATION} on the base branch'
    if found.advise and found.limit and found.advise > found.limit:
        found.advise = found.limit
    return found


def level(lines: int, found: Limits) -> str:
    """``limit``, ``advise``, or ``ok`` for a change of this many lines."""
    if found.limit and lines > found.limit:
        return 'limit'
    if found.advise and lines > found.advise:
        return 'advise'
    return 'ok'


# --- measuring ---------------------------------------------------------------------------------

def _classify(path: str) -> Tuple[str, bool]:
    """``(kind, public API)`` of a file, from its path."""
    pure = PurePosixPath(path)
    parents = set(pure.parts[:-1])
    suffix = pure.suffix.lower()
    if parents & _TEST_DIRS or _TEST_FILE_RE.match(pure.name):
        return TESTS, False
    if suffix in _INTERFACE_SUFFIXES or (suffix in _HEADER_SUFFIXES and 'include' in parents):
        return CODE, True
    if suffix in _DOC_SUFFIXES or parents & _DOC_DIRS:
        return DOCUMENTATION, False
    return CODE, False


def _numstat(top: Path, args: List[str]) -> List[Row]:
    """One row for every changed file, with renames followed."""
    out = gitinfo.run_git(['diff', '--numstat', '-z', '-M'] + args, str(top))
    tokens = out.split('\0')
    rows: List[Row] = []
    i = 0
    while i < len(tokens):
        parts = tokens[i].split('\t', 2)
        i += 1
        if len(parts) != 3:
            continue
        path = parts[2]
        if not path:        # a rename: the old and the new path follow as fields of their own
            path = tokens[i + 1] if i + 1 < len(tokens) else ''
            i += 2
        binary = parts[0] == '-'
        rows.append((path, None if binary else int(parts[0]), None if binary else int(parts[1])))
    return rows


def _untracked(top: Path) -> List[Row]:
    """Untracked files that git does not ignore, as added lines; colcon output is left out."""
    out = gitinfo.run_git(['ls-files', '-z', '--others', '--exclude-standard'], str(top))
    names = [p for p in out.split('\0') if p and not p.startswith(evidence.EXCLUDED_UNTRACKED)]
    rows: List[Row] = []
    for rel in names[:_MAX_UNTRACKED]:
        try:
            with (top / rel).open('rb') as fh:
                data = fh.read(_READ_LIMIT + 1)
        except OSError:
            continue
        if b'\0' in data[:8192] or len(data) > _READ_LIMIT:
            rows.append((rel, None, None))
        else:
            last = 1 if data and not data.endswith(b'\n') else 0
            rows.append((rel, data.count(b'\n') + last, 0))
    return rows


def _marked(top: Path, paths: List[str]) -> set:
    """The paths that ``.gitattributes`` marks as generated or vendored, as GitHub reads it."""
    if not paths:
        return set()
    out = gitinfo.run_git(['check-attr', '-z', '--stdin'] + list(_ATTRIBUTES), str(top),
                          check=False, stdin='\0'.join(paths) + '\0')
    fields = out.split('\0')
    return {fields[i] for i in range(0, len(fields) - 2, 3)
            if fields[i + 2] in ('set', 'true')}


def _not_counted(path: str) -> bool:
    pure = PurePosixPath(path)
    return (pure.name in _LOCK_FILES or bool(_GENERATED_RE.search(pure.name))
            or bool(set(pure.parts[:-1]) & _VENDORED_DIRS))


def measure(profile: Profile, cwd: Optional[str] = None, base: Optional[str] = None,
            target: str = WORKTREE, wanted: Optional[str] = None) -> Optional[Measurement]:
    """Measure the change between the base branch and ``target``; None when there is no base.

    ``target`` is ``WORKTREE`` (tracked and untracked files), ``TRACKED`` (what
    ``git commit -a`` takes), ``INDEX``, or a ref. ``base`` is an exact ref, and ``wanted``
    the name of a base branch, which is tried on the remotes first.
    Raises ``GitError`` outside a repository and for a base that does not exist.
    """
    top = Path(gitinfo.toplevel(cwd))
    head = 'HEAD' if target in _DIFF_ARGS else target
    if base is not None:
        gitinfo.run_git(['rev-parse', '--verify', '--quiet', base + '^{commit}'], str(top))
        base_ref, start = base, gitinfo.merge_base(base, head, str(top))
    else:
        found = commit_checks.default_base_ref(profile, str(top), wanted, head)
        if found is None:
            return None
        base_ref, start = found
    m = Measurement(top, base_ref, start or base_ref, target)
    if start is None:
        m.notes.append(f'{base_ref} and {head} have no common commit here (a shallow clone?), '
                       'so the two trees are compared as they are')
    rows = _numstat(top, [m.base] + _DIFF_ARGS.get(target, [target]))
    if target == WORKTREE:
        rows += _untracked(top)
    marked = _marked(top, [path for path, _, _ in rows])
    for path, added, removed in rows:
        if added is None or path in marked or _not_counted(path):
            m.skipped.append(path)
        elif added + removed == 0:
            m.moved += 1
        else:
            m.files.append(FileChange(path, added, removed, *_classify(path)))
    manifests = [f.path for f in m.files if PurePosixPath(f.path).name == 'package.xml']
    if manifests:
        out = gitinfo.run_git(['ls-tree', '-r', '-z', '--name-only', m.base, '--'] + manifests,
                              str(top), check=False)
        existing = set(out.split('\0'))
        m.new_packages = [_package_name(top, path) for path in manifests if path not in existing]
    return m


# --- packages, in the order they build ---------------------------------------------------------

def _manifest(top: Path, directory: str) -> str:
    try:
        with (top / directory / 'package.xml').open(encoding='utf-8', errors='replace') as fh:
            return _COMMENT_RE.sub('', fh.read(_READ_LIMIT))
    except OSError:
        return ''


def _package_name(top: Path, manifest: str) -> str:
    directory = str(PurePosixPath(manifest).parent)
    found = _NAME_RE.search(_manifest(top, directory))
    return found.group(1) if found else directory


def _by_package(top: Path, files: List[FileChange]) -> List[Tuple[str, int]]:
    try:
        packages = verification.packages(top)
    except (gitinfo.GitError, OSError):
        packages = []
    deepest = sorted(packages, key=lambda p: -len(PurePosixPath(p.path).parts))
    counts: Dict[str, int] = {}
    paths: Dict[str, str] = {}
    outside = 0
    for change in files:
        owner = next((p for p in deepest
                      if p.path == '.' or change.path.startswith(p.path + '/')), None)
        if owner is None:
            outside += change.lines
        else:
            counts[owner.name] = counts.get(owner.name, 0) + change.lines
            paths[owner.name] = owner.path
    needs = {name: set(_DEPEND_RE.findall(_manifest(top, paths[name]))) & set(counts)
             for name in counts}
    ordered: List[str] = []
    while len(ordered) < len(counts):
        ready = sorted(n for n in counts if n not in ordered and needs[n] <= set(ordered) | {n})
        # A dependency cycle cannot be ordered, so the rest keeps its alphabetical order.
        ordered += ready or sorted(n for n in counts if n not in ordered)
    result = [(name, counts[name]) for name in ordered]
    if outside and counts:
        result.append((OUTSIDE, outside))
    return result


# --- words -------------------------------------------------------------------------------------

def _plural(count: int, word: str) -> str:
    return f'{count} {word}' + ('' if count == 1 else 's')


def summary(m: Measurement) -> str:
    """``1840 lines in 37 files across 3 packages (code 980, tests 610, documentation 250)``."""
    names = [name for name, _ in m.by_package() if name != OUTSIDE]
    text = f'{_plural(m.lines, "line")} in {_plural(len(m.files), "file")}'
    if len(names) > 1:
        text += f' across {len(names)} packages'
    kinds = m.by_kind()
    if len(kinds) > 1:
        text += ' (' + ', '.join(f'{kind} {n}' for kind, n in kinds.items()) + ')'
    return text


def split_hint(m: Measurement) -> str:
    """Where a change can be cut, from what was measured."""
    parts = []
    if m.moved:
        parts.append(f'the {_plural(m.moved, "file move")} first, on their own')
    packages = m.by_package()
    if len([name for name, _ in packages if name != OUTSIDE]) > 1:
        parts.append('one pull request per package in the order they build: '
                     + ', then '.join(('the ' if name == OUTSIDE else '') + f'{name} ({count})'
                                      for name, count in packages))
    else:
        parts.append('one step per pull request, each with its tests: a refactoring that keeps '
                     'the behavior first, then each new behavior')
    return '; '.join(parts)


def api_note(m: Measurement) -> Optional[str]:
    """What to say when public headers or interface definitions change."""
    api = m.api_files
    if not api:
        return None
    removed = sum(f.removed for f in api)
    shown = ', '.join(f.path for f in api[:3]) + (', ...' if len(api) > 3 else '')
    text = (f'it changes {_plural(len(api), "public header or interface file")} ({shown})')
    if removed:
        text += f' and removes {_plural(removed, "line")} from them, which can break users'
    return text


def report(m: Measurement, found: Limits) -> Report:
    """The findings of ``check-size``: the level, a split, and what to discuss first."""
    result = Report()
    where = level(m.lines, found)
    size = f'the change is {_plural(m.lines, "line")}'
    fix = (f'propose a split to the human before more is built on it: {split_hint(m)}; the '
           'pr-split skill has the steps')
    if where == 'limit':
        text = f'{size}, over the {found.limit} that {found.source} sets as the limit of a ' \
               'pull request'
        if found.mode == 'deny':
            result.error(GATE, text, fix=fix)
        else:
            result.warning(GATE, text, fix=fix + (
                '; the human confirms a pull request of this size' if found.mode == 'confirm'
                else ''))
    elif where == 'advise':
        result.warning(GATE, f'{size}, over the {found.advise} from which {found.source} '
                             'suggests a split', fix=fix)
    elif found.advise or found.limit:
        result.info(GATE, f'{size}, within what {found.source} takes as reviewable')
    else:
        result.info(GATE, f'{size}; {found.source} sets no limit')
    api = api_note(m)
    if api:
        result.info(GATE, api, fix='a change to an API is agreed before it is reviewed: on the '
                                   'issue, and for a larger one on ROS Discourse; the '
                                   'api-abi-stability skill says what a released distribution '
                                   'allows')
    if m.new_packages:
        result.info(GATE, 'it adds the package ' + ', '.join(m.new_packages),
                    fix='a new package or feature starts with an issue, and in the ROS 2 core '
                        'with a design document; link it in the pull request')
    for note in m.notes + found.notes:
        result.info(GATE, note)
    return result


def pull_request_reason(m: Measurement, found: Limits) -> str:
    """The G9 message at ``gh pr create``; a harness shows only the start of a long reason."""
    text = (f'this pull request is {summary(m)} against {m.base_ref}, over the {found.limit} '
            f'lines that {found.source} sets as the limit; a change this large waits long for '
            f'a review, so split it ({split_hint(m)}; `ros2-gate check-size` has the numbers '
            'and the pr-split skill the steps)')
    api = api_note(m)
    if api:
        text += f'; {api}, and a change to an API is agreed on the issue or on ROS Discourse first'
    return text


def commit_advice(profile: Profile, cwd: Optional[str] = None,
                  all_tracked: bool = False) -> Optional[str]:
    """What to tell the agent when the commit about to be made takes the branch over a number.

    It speaks once per number, at the commit that crosses it, so it needs no state.
    """
    after = measure(profile, cwd, target=TRACKED if all_tracked else INDEX)
    if after is None:
        return None
    found = limits(profile, cwd, after.base)
    where = level(after.lines, found)
    if where == 'ok':
        return None
    before = measure(profile, cwd, target='HEAD')
    if before is None or level(before.lines, found) == where:
        return None
    if where == 'limit':
        crossed = (f'past the {found.limit} lines that {found.source} sets as the limit of a '
                   'pull request')
        if found.mode != 'allow':
            crossed += '; G9 ' + ('blocks' if found.mode == 'deny'
                                  else 'asks the human to confirm') + ' one of this size'
    else:
        crossed = f'past the {found.advise} lines from which {found.source} suggests a split'
    return (f'with this commit the branch is {summary(after)} against {after.base_ref}, '
            f'{crossed}. Tell the human now and propose a split before more is built on it: '
            f'{split_hint(after)}. `ros2-gate check-size` has the numbers and the pr-split '
            'skill the steps.')
