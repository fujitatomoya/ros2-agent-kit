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

"""G10: does a change to the code call for a change to the documentation (design section 8.10).

A change to what users see, such as a public header, a message definition, a command-line
option, a parameter, or an environment variable, also has to reach the pages that describe it.
Those pages often live in another repository, for ROS 2 in ``ros2/ros2_documentation``, so
the change to them is easy to forget.

``impact()`` reads the diff of the branch against its base and names what a user can see in
it. ``search_repository()`` and ``search_official()`` then find the pages that mention the
changed names: in the repository itself, and in a local checkout of the official
documentation that the profile names. Whether a page is wrong is for a reader to judge; this
module only says where to look, and it finds nothing for a change in behavior that keeps
every name.

``record()`` writes the search to the evidence ledger, and ``notice()`` is the G10 advisory
for a branch with user-facing changes and no such entry for the current tree. Everything
here reads local files and local git objects; fetching the documentation checkout is a step
for the agent or the human.
"""

from __future__ import annotations

import datetime
import os
import re
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import commit as commit_checks
from . import distros, evidence, gitinfo
from .profile import KIT_ROOT, Profile

GATE = 'G10'
KIND = 'documentation'          # the kind of the ledger entry
ENV_CHECKOUT = 'ROS2_GATE_DOCS'
ADDED, REMOVED, CHANGED = 'added', 'removed', 'changed'

HEADER, INTERFACE, COMMAND, OPTION, PARAMETER, ENVIRONMENT, LAUNCH_FILE, LAUNCH_ARGUMENT, \
    PYTHON_API, SYMBOL, DEPRECATION = (
        'public header', 'interface definition', 'command', 'command-line option',
        'parameter', 'environment variable', 'launch file', 'launch argument', 'Python API',
        'symbol', 'deprecation')
# The kinds in the order a report lists them; a symbol belongs to its public header.
SURFACE_KINDS = (HEADER, INTERFACE, COMMAND, OPTION, PARAMETER, ENVIRONMENT, LAUNCH_FILE,
                 LAUNCH_ARGUMENT, PYTHON_API, DEPRECATION)
_PLURAL = {PYTHON_API: 'Python API names'}

_DIFF_LIMIT = 8 * 1024 * 1024
_FILE_LIMIT = 256 * 1024
_LINE_LIMIT = 2000
_MAX_NAMES = 80
_MAX_HITS = 20000
_COMMON_PAGES = 25              # a name on more pages than this points at none of them
_HOOK_TIMEOUT = 8.0
_STALE_FETCH_DAYS = 7
_WORKSPACE_DEPTH = 6

_HUNK_RE = re.compile(r'^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@')
_SKIP_RE = re.compile(r'(?:^|/)(?:tests?|testing|mocks?|benchmarks?|third_party|vendor)/'
                      r'|(?:^|/)(?:test_[^/]*|[^/]*_tests?\.\w+|conftest\.py|setup\.py)$', re.I)
_SOURCE_RE = re.compile(r'\.(?:c|cc|cpp|cxx|h|hh|hpp|hxx|py)$')
_HEADER_RE = re.compile(r'(?:^|/)include/.+\.(?:h|hh|hpp|hxx)$')
_PRIVATE_HEADER_RE = re.compile(r'/(?:detail|impl|internal|private)/')
_INTERFACE_RE = re.compile(r'(?:^|/)(msg|srv|action)/([A-Za-z]\w*)\.(?:msg|srv|action|idl)$')
_VERB_RE = re.compile(r'(?:^|/)ros2(\w+?)/(verb|command)/([A-Za-z]\w*)\.py$')
_LAUNCH_FILE_RE = re.compile(r'(?:^|/)([^/]+[._]launch\.(?:py|xml|ya?ml))$')
_DOC_FILE_RE = re.compile(r'\.(?:md|rst)$', re.I)
# A changelog records the past, and the draft of a pull request or an issue is no page.
_NOT_A_PAGE_RE = re.compile(r'(?:^|/)(?:CHANGELOG\.\w+|LICENSE\.\w+|CODE_OF_CONDUCT\.\w+|'
                            r'[\w-]*_BODY\.md)$|^\.github/', re.I)
# Files of a documentation tree that build the site and describe nothing.
_SITE_ASSET_RE = re.compile(r'(?:^|/)_(?:static|templates)/|\.(?:js|css|html|svg|json)$')
_PACKAGE_NAME_RE = re.compile(r'<name>\s*([\w.-]+)\s*</name>')
_PLAIN_WORD_RE = re.compile(r'[a-z]+')

_STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"')
_DEFINE_RE = re.compile(r'^#\s*define\s+([A-Za-z_]\w*)')
_GUARD_RE = re.compile(r'_(?:H|HH|HPP|HXX)_*$')
_TYPE_RE = re.compile(r'\b(?:class|struct|union|enum(?:\s+(?:class|struct))?)\s+'
                      r'(?:[A-Z][A-Z0-9_]*\s+)*([A-Za-z_]\w*)')
_USING_RE = re.compile(r'\busing\s+([A-Za-z_]\w*)\s*=')
_TYPEDEF_RE = re.compile(r'\btypedef\b.*?\b([A-Za-z_]\w*)\s*;')
_CALL_RE = re.compile(r'(?<![\w.>:])([A-Za-z_]\w*)\s*\(')
_NOT_A_NAME = frozenset((
    'alignas alignof assert auto back begin bool catch char clear concept const_cast '
    'constexpr count data decltype default defined delete deprecated double dynamic_cast '
    'empty emplace_back end erase explicit find float forward front insert lock long main '
    'make_shared make_unique move noexcept operator printf push_back reinterpret_cast '
    'requires reset return short signed size sizeof static_assert static_cast swap switch '
    'template throw to_string typeid typename unlock unsigned void while').split())
# A function or a class of a module, or a method: a `def` one level in that takes self or cls,
# which a function nested in another function does not.
_PY_DEF_RE = re.compile(r'^(?:(?:async\s+)?(?:def|class)\s+([A-Za-z]\w*)'
                        r'| {4}(?:async\s+)?def\s+([A-Za-z]\w*)\s*\(\s*(?:self|cls)\b)')
_PY_NOT_A_NAME = frozenset(('main', 'add_arguments', 'callback', 'timer_callback',
                            'listener_callback', 'setUp', 'tearDown'))
_PARAMETER_RE = re.compile(r'\bdeclare_parameter\s*(?:<[^>()]*>)?\s*\(\s*["\']([\w./-]+)["\']')
_ENVIRONMENT_RE = re.compile(
    r'["\']((?:ROS|RMW|RCL|RCUTILS|RCLCPP|RCLPY|AMENT|COLCON|FASTDDS|FASTRTPS|CYCLONEDDS|ZENOH)'
    r'[A-Z0-9]*(?:_[A-Z0-9]+)+)["\']')
_ADD_ARGUMENT_RE = re.compile(r'add_argument\(\s*((?:["\']-{1,2}[\w-]+["\']\s*,\s*)*'
                              r'["\']--[\w-]+["\'])')
_OPTION_LINE_RE = re.compile(r'^\s*((?:["\']-{1,2}[\w-]+["\']\s*,\s*)+)$')
_OPTION_RE = re.compile(r'--[A-Za-z][\w-]*')
_LAUNCH_ARGUMENT_RE = re.compile(r'DeclareLaunchArgument\(\s*["\'](\w+)["\']')
_LAUNCH_XML_ARGUMENT_RE = re.compile(r'<arg\s+name="(\w+)"')
_DEPRECATION_RE = re.compile(r'\[\[\s*deprecated|\w_DEPRECATED\b|DeprecationWarning|'
                             r'@deprecated\b')


@dataclass
class Official:
    """The documentation repository a profile names in its ``documentation.official`` rule."""

    repository: str                         # github.com/ros2/ros2_documentation
    sources: str = 'source'                 # the directory that holds the pages
    history: Tuple[str, ...] = ()           # pages that record the past and are not updated
    release_label: str = ''                 # marks the release notes of the next distribution
    branch: str = 'rolling'

    @property
    def name(self) -> str:
        return self.repository.rsplit('/', 1)[-1]

    @property
    def slug(self) -> str:
        """``ros2/ros2_documentation``, the way a pull request names the repository."""
        return '/'.join(self.repository.split('/')[-2:])


@dataclass
class Surface:
    """One thing on the branch that a user of the package can see."""

    kind: str
    name: str                # a path for a file, else the name itself
    change: str
    path: str
    line: int = 0            # 0 for a whole file

    def to_dict(self) -> dict:
        return {'kind': self.kind, 'name': self.name, 'change': self.change,
                'path': self.path, 'line': self.line}


@dataclass
class Name:
    """A name the branch changes, to look for in the documentation."""

    text: str
    kind: str
    change: str
    path: str
    line: int = 0

    @property
    def searched(self) -> bool:
        """A name that was only added is on no page yet, so only the others are looked for.

        A hit for an added name would be another use of a name that already existed, such as
        a call in new inline code, and would point at pages that are still right.
        """
        return self.change != ADDED

    def to_dict(self) -> dict:
        return {'text': self.text, 'kind': self.kind, 'change': self.change,
                'path': self.path, 'line': self.line, 'searched': self.searched}


@dataclass
class Impact:
    """What ``impact()`` found on a branch."""

    top: Path
    base: str = 'HEAD'
    base_label: str = 'HEAD'
    base_branch: Optional[str] = None       # the distribution branch the work is based on
    surfaces: List[Surface] = field(default_factory=list)
    names: List[Name] = field(default_factory=list)
    documents: List[str] = field(default_factory=list)   # pages changed on the branch
    notes: List[str] = field(default_factory=list)

    def counts(self) -> List[Tuple[str, int]]:
        return [(kind, n) for kind in SURFACE_KINDS
                for n in [sum(1 for s in self.surfaces if s.kind == kind)] if n]

    def summary(self) -> str:
        """``2 public headers, 1 parameter``."""
        return ', '.join(f'{n} {kind if n == 1 else _PLURAL.get(kind, kind + "s")}'
                         for kind, n in self.counts())


@dataclass
class Notice:
    """The G10 advisory: what was found, and what to do about it."""

    fact: str          # one clause, also shown to the human who confirms a pull request
    todo: str          # the next steps, for the agent

    @property
    def text(self) -> str:
        return f'{self.fact}. {self.todo}'


@dataclass
class _FileChange:
    path: str = ''
    status: str = 'M'        # A, M, D, R
    old_path: str = ''       # the path before a rename
    added: List[Tuple[int, str]] = field(default_factory=list)
    removed: List[Tuple[int, str]] = field(default_factory=list)


def _git(args: Sequence[str], cwd: Optional[str], timeout: Optional[float] = None,
         ok: Tuple[int, ...] = (0,)) -> str:
    try:
        proc = subprocess.run(['git', '-c', 'core.quotepath=off'] + list(args), cwd=cwd,
                              capture_output=True, text=True, errors='replace',
                              timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise gitinfo.GitError('git is not installed or not on PATH') from exc
    except subprocess.TimeoutExpired as exc:
        raise gitinfo.GitError(f'git {args[0]} took longer than {timeout} seconds') from exc
    if proc.returncode not in ok:
        raise gitinfo.GitError(f'git {args[0]} failed: {proc.stderr.strip()}')
    return proc.stdout


# --- the rule of the profile ---------------------------------------------------------------------

def mode(profile: Optional[Profile]) -> str:
    """``advise`` or ``off``. A profile without the rule is off, so older profiles keep working."""
    value = profile.rule('documentation.impact') if profile is not None else None
    return 'advise' if value == 'advise' else 'off'


def official(profile: Optional[Profile], cwd: Optional[str] = None) -> Optional[Official]:
    """The official documentation repository of the profile, or None.

    None as well inside that repository itself, where the pages are the change.
    """
    rule = profile.rule('documentation.official') if profile is not None else None
    if not isinstance(rule, dict) or not isinstance(rule.get('repository'), str):
        return None
    repository = rule['repository'].strip().strip('/').lower()
    if not repository:
        return None
    if gitinfo.is_repository(cwd):
        try:
            urls = [gitinfo.normalize_remote(url).lower() for _, url in gitinfo.remotes(cwd)]
        except gitinfo.GitError:
            urls = []
        if repository in urls:
            return None
    history = rule.get('history')
    return Official(
        repository=repository,
        sources=str(rule.get('sources') or 'source').strip('/'),
        history=tuple(str(h).strip('/') for h in history) if isinstance(history, list) else (),
        release_label=str(rule.get('upcoming_release_label') or ''),
        branch=str(rule.get('branch') or profile.rule('branching.target') or 'rolling'))


# --- the base of the branch ----------------------------------------------------------------------

def pick_base(profile: Optional[Profile], cwd: Optional[str] = None,
              given: Optional[str] = None,
              timeout: Optional[float] = None) -> Tuple[str, str, Optional[str]]:
    """``(commit to compare with, how to call it, distribution branch or None)``.

    Without ``given`` it is the nearest of the target branch and the distribution branches,
    so a backport is compared with its distribution and not with ``rolling``.
    """
    known = distros.load()
    remotes = [name for name, _ in gitinfo.remotes(cwd)]

    def distribution(ref: str) -> Optional[str]:
        name = distros.branch_name(ref, remotes) or ''
        return name if distros.find(name, known) else None

    if given:
        if not gitinfo.ref_exists(given, cwd):
            raise ValueError(f'--base {given}: no such ref in this repository')
        return gitinfo.merge_base(given, 'HEAD', cwd) or given, given, distribution(given)
    target = profile.rule('branching.target') if profile is not None else None
    names = ([target] if target else []) + [d.name for d in known if d.name != target]
    refs = set(_git(['for-each-ref', '--format=%(refname:short)', 'refs/remotes', 'refs/heads'],
                    cwd, timeout).split())
    best: Optional[Tuple[int, str, str]] = None
    for name in names:
        ref = next((r for r in [f'{remote}/{name}' for remote in remotes] + [name]
                    if r in refs), None)
        if ref is None:
            continue
        base = gitinfo.merge_base(ref, 'HEAD', cwd)
        if not base:
            continue
        ahead = _git(['rev-list', '--count', f'{base}..HEAD'], cwd, timeout).strip()
        if ahead.isdigit() and (best is None or int(ahead) < best[0]):
            best = (int(ahead), base, ref)
    if best is not None:
        return best[1], best[2], distribution(best[2])
    base = commit_checks.default_base(profile, cwd) if profile is not None else None
    if base:
        return base, 'the default branch', None
    return 'HEAD', 'HEAD (no base branch found, so only uncommitted changes are read)', None


# --- reading the diff ----------------------------------------------------------------------------

def _path_of_header(rest: str) -> str:
    """The path of ``x b/x``, the rest of a ``diff --git a/`` line, when both sides are one file."""
    middle = (len(rest) - 3) // 2
    if middle > 0 and rest[middle:middle + 3] == ' b/' and rest[:middle] == rest[middle + 3:]:
        return rest[:middle]
    return ''


def _parse_diff(text: str) -> List[_FileChange]:
    changes: List[_FileChange] = []
    current: Optional[_FileChange] = None
    in_hunk = False
    old = new = 0
    for line in text.split('\n'):
        if line.startswith('diff --git a/'):
            current = _FileChange(path=_path_of_header(line[len('diff --git a/'):]))
            changes.append(current)
            in_hunk = False
            continue
        if current is None:
            continue
        hunk = _HUNK_RE.match(line)
        if hunk:
            old, new, in_hunk = int(hunk.group(1)), int(hunk.group(2)), True
        elif not in_hunk:
            if line.startswith('new file mode'):
                current.status = 'A'
            elif line.startswith('deleted file mode'):
                current.status = 'D'
            elif line.startswith('rename from '):
                current.old_path = line[len('rename from '):]
            elif line.startswith('rename to '):
                current.path, current.status = line[len('rename to '):], 'R'
            elif line.startswith('+++ b/'):
                current.path = line[len('+++ b/'):]
            elif line.startswith('--- a/') and not current.path:
                current.path = line[len('--- a/'):]
        elif line.startswith('+'):
            if len(line) <= _LINE_LIMIT:
                current.added.append((new, line[1:]))
            new += 1
        elif line.startswith('-'):
            if len(line) <= _LINE_LIMIT:
                current.removed.append((old, line[1:]))
            old += 1
    return [c for c in changes if c.path]


def _untracked(top: Path, timeout: Optional[float]) -> List[_FileChange]:
    """New files that git does not track yet, read as added lines."""
    out = _git(['ls-files', '-z', '--others', '--exclude-standard'], str(top), timeout)
    changes = []
    for rel in sorted(p for p in out.split('\0') if p):
        if rel.startswith(evidence.EXCLUDED_UNTRACKED):
            continue
        change = _FileChange(path=rel, status='A')
        if _SOURCE_RE.search(rel) or _LAUNCH_FILE_RE.search(rel):
            try:
                with (top / rel).open(encoding='utf-8', errors='replace') as fh:
                    lines = fh.read(_FILE_LIMIT).split('\n')
            except OSError:
                lines = []
            change.added = [(i, text) for i, text in enumerate(lines, 1)
                            if len(text) <= _LINE_LIMIT]
        changes.append(change)
    return changes


# --- what a user can see in a change -------------------------------------------------------------

def _status(change: _FileChange) -> str:
    return {'A': ADDED, 'D': REMOVED}.get(change.status, CHANGED)


def _package_of(top: Path, rel: str) -> str:
    """The package a file belongs to: the nearest ``package.xml`` above it, else its directory."""
    for parent in PurePosixPath(rel).parents:
        manifest = top / str(parent) / 'package.xml'
        if manifest.is_file():
            try:
                with manifest.open(encoding='utf-8', errors='replace') as fh:
                    found = _PACKAGE_NAME_RE.search(fh.read(_FILE_LIMIT))
            except OSError:
                found = None
            if found:
                return found.group(1)
    parts = PurePosixPath(rel).parts
    return parts[-3] if len(parts) >= 3 else ''


def _is_code(text: str) -> bool:
    """A line of a header that is neither blank, nor a comment, nor an include."""
    code = text.strip()
    return bool(code) and not code.startswith(('//', '/*', '*', '#include', '#pragma'))


def _header_names(text: str) -> List[str]:
    """The names a line of a C or C++ header declares, as far as one line shows them."""
    if not _is_code(text):
        return []
    code = _STRING_RE.sub('""', text.split('//', 1)[0]).strip()
    define = _DEFINE_RE.match(code)
    if define:
        found = [] if _GUARD_RE.search(define.group(1)) else [define.group(1)]
    elif code.startswith('#'):
        found = []
    else:
        found = [m.group(1) for regex in (_TYPE_RE, _USING_RE, _TYPEDEF_RE)
                 for m in regex.finditer(code)]
        found += [m.group(1) for m in _CALL_RE.finditer(code)
                  if not m.group(1).isupper() and m.group(1) not in _NOT_A_NAME]
    # A leading underscore is reserved for the implementation and is nobody's API.
    return [n for n in dict.fromkeys(found) if len(n) >= 4 and not n.startswith('_')]


def _python_names(text: str) -> List[str]:
    found = _PY_DEF_RE.match(text)
    if not found:
        return []
    name = found.group(1) or found.group(2)
    return [name] if len(name) >= 4 and not name.startswith('_') \
        and name not in _PY_NOT_A_NAME else []


def _is_python_module(rel: str) -> bool:
    """A module others import: no launch file, nothing private, nothing at the root."""
    parts = PurePosixPath(rel).parts
    return (rel.endswith('.py') and len(parts) > 1 and not _LAUNCH_FILE_RE.search(rel)
            and not any(p.startswith('_') and p != '__init__.py' for p in parts))


def _line_names(rel: str, text: str) -> List[Tuple[str, str]]:
    """``(kind, name)`` for what one changed line of a source file shows to a user."""
    found = [(PARAMETER, m.group(1)) for m in _PARAMETER_RE.finditer(text)]
    found += [(ENVIRONMENT, m.group(1)) for m in _ENVIRONMENT_RE.finditer(text)]
    found += [(LAUNCH_ARGUMENT, m.group(1)) for m in _LAUNCH_ARGUMENT_RE.finditer(text)]
    if rel.endswith('.py'):
        for regex in (_ADD_ARGUMENT_RE, _OPTION_LINE_RE):
            for m in regex.finditer(text):
                found += [(OPTION, option) for option in _OPTION_RE.findall(m.group(1))]
    return found


def _split_renames(changes: Iterable[_FileChange]) -> Iterable[_FileChange]:
    """A renamed file as two: the old path, which the pages still name, and the new one."""
    for change in changes:
        if change.old_path and change.old_path != change.path:
            yield _FileChange(path=change.old_path, status='D')
            change.status = 'A'
        yield change


def _collect(top: Path, changes: Iterable[_FileChange]) -> Tuple[List[Surface], List[Name],
                                                                 List[str]]:
    surfaces: List[Surface] = []
    documents: List[str] = []
    files: List[Name] = []
    # (kind, name) -> [seen on an added line, seen on a removed line, path, line]
    seen: Dict[Tuple[str, str], list] = {}

    def sight(kind: str, name: str, sign: str, path: str, line: int) -> None:
        entry = seen.setdefault((kind, name), [False, False, path, line])
        entry[0 if sign == '+' else 1] = True

    for change in _split_renames(changes):
        rel = change.path
        if _DOC_FILE_RE.search(rel):
            if not _NOT_A_PAGE_RE.search(rel):
                documents.append(rel)
            continue
        if _SKIP_RE.search(rel):
            continue
        lines = [('+', n, t) for n, t in change.added] + [('-', n, t) for n, t in change.removed]
        state = _status(change)
        interface = _INTERFACE_RE.search(rel)
        launch = _LAUNCH_FILE_RE.search(rel)
        if interface:
            surfaces.append(Surface(INTERFACE, rel, state, rel))
            package = _package_of(top, rel)
            if package:
                files.append(Name(f'{package}/{interface.group(1)}/{interface.group(2)}',
                                  INTERFACE, state, rel))
            continue
        if launch:
            surfaces.append(Surface(LAUNCH_FILE, rel, state, rel))
            files.append(Name(launch.group(1), LAUNCH_FILE, state, rel))
            for sign, number, text in lines:
                for m in list(_LAUNCH_ARGUMENT_RE.finditer(text)) \
                        + list(_LAUNCH_XML_ARGUMENT_RE.finditer(text)):
                    sight(LAUNCH_ARGUMENT, m.group(1), sign, rel, number)
            continue
        if not _SOURCE_RE.search(rel):
            continue
        verb = _VERB_RE.search(rel)
        # ros2topic/verb/echo.py is `ros2 topic echo`, and ros2topic/command/topic.py is
        # `ros2 topic`; other modules in those directories are not commands.
        command = None
        if verb and verb.group(2) == 'verb':
            command = f'ros2 {verb.group(1)} {verb.group(3)}'
        elif verb and verb.group(3) == verb.group(1):
            command = f'ros2 {verb.group(1)}'
        if command:
            surfaces.append(Surface(COMMAND, command, state, rel))
            files.append(Name(command, COMMAND, state, rel))
        header = bool(_HEADER_RE.search(rel)) and not _PRIVATE_HEADER_RE.search(rel)
        if header and (state != CHANGED or any(_is_code(t) for _, _, t in lines)):
            surfaces.append(Surface(HEADER, rel, state, rel))
        module = _is_python_module(rel) and not verb
        for sign, number, text in lines:
            for kind, name in _line_names(rel, text):
                sight(kind, name, sign, rel, number)
            if header:
                for name in _header_names(text):
                    sight(SYMBOL, name, sign, rel, number)
            elif module:
                for name in _python_names(text):
                    sight(PYTHON_API, name, sign, rel, number)
            if sign == '+' and _DEPRECATION_RE.search(text):
                surfaces.append(Surface(DEPRECATION, f'{rel}:{number}', ADDED, rel, number))

    names = list({(n.kind, n.text): n for n in files}.values())
    for (kind, text), (added, removed, path, line) in seen.items():
        state = CHANGED if added and removed else (ADDED if added else REMOVED)
        names.append(Name(text, kind, state, path, line))
        if kind != SYMBOL:
            surfaces.append(Surface(kind, text, state, path, line))
    order = {REMOVED: 0, CHANGED: 1, ADDED: 2}
    names.sort(key=lambda n: (order[n.change], n.kind == SYMBOL, n.text))
    surfaces.sort(key=lambda s: (SURFACE_KINDS.index(s.kind), s.path, s.line, s.name))
    return surfaces, names, sorted(set(documents))


def impact(cwd: Optional[str] = None, profile: Optional[Profile] = None,
           base: Optional[str] = None, timeout: Optional[float] = None) -> Impact:
    """What the branch around ``cwd`` changes for a user; ``GitError`` outside a repository."""
    top = Path(gitinfo.toplevel(cwd))
    sha, label, branch = pick_base(profile, str(top), base, timeout)
    found = Impact(top=top, base=sha, base_label=label, base_branch=branch)
    text = _git(['diff', '--no-color', '--no-ext-diff', '-U0', '-M', '--src-prefix=a/',
                 '--dst-prefix=b/', sha], str(top), timeout)
    if len(text) > _DIFF_LIMIT:
        found.notes.append(f'the diff against {label} is larger than '
                           f'{_DIFF_LIMIT // (1024 * 1024)} MB, so only its start was read; '
                           'pass --base for a nearer base')
        text = text[:_DIFF_LIMIT]
    changes = _parse_diff(text) + _untracked(top, timeout)
    found.surfaces, names, found.documents = _collect(top, changes)
    wanted = [n for n in names if n.searched]
    if len(wanted) > _MAX_NAMES:
        found.notes.append(f'{len(wanted)} names were removed or changed; the first '
                           f'{_MAX_NAMES} are searched, removed ones first')
        names = wanted[:_MAX_NAMES] + [n for n in names if not n.searched]
    found.names = names
    return found


# --- searching the pages -------------------------------------------------------------------------

def _matcher(name: Name) -> Tuple[List[str], 're.Pattern']:
    """``(fixed strings for git grep, the pattern that confirms a line)``."""
    text = name.text
    if name.kind == INTERFACE and text.count('/') == 2:
        plain = text.split('/')
        package, kind, typename = (re.escape(part) for part in plain)
        return ([text, '::'.join(plain), f'{plain[0]}.{plain[1]} import'],
                re.compile(rf'(?<![\w/]){re.escape(text)}(?![\w/])'
                           rf'|(?<![\w:]){package}::{kind}::{typename}(?!\w)'
                           rf'|\b{package}\.{kind}\s+import\b.*\b{typename}\b'))
    if name.kind == OPTION:
        return [text], re.compile(r'(?<![\w-])' + re.escape(text) + r'(?![\w-])')
    if name.kind == COMMAND:
        return [text], re.compile(re.escape(text) + r'(?![\w-])')
    if name.kind == LAUNCH_FILE:
        return [text], re.compile(r'(?<![\w.-])' + re.escape(text) + r'(?![\w-])')
    if _PLAIN_WORD_RE.fullmatch(text):
        # `describe`, `output`, `rate`: a word of plain English is only a hit where the page
        # uses it as code, or every sentence with that word would be listed.
        if name.kind in (PARAMETER, LAUNCH_ARGUMENT):
            return [text], re.compile(rf'``{text}``|(?<!\w){text}:=|["\']{text}["\']')
        return [text], re.compile(rf'(?<!\w){text}\(|(?:\.|::|->){text}(?!\w)|``{text}``')
    return [text], re.compile(r'(?<!\w)' + re.escape(text) + r'(?!\w)')


def _grep(top: str, needles: List[str], ref: Optional[str], pathspecs: List[str],
          timeout: Optional[float]) -> List[Tuple[str, int, str]]:
    """``(path, line number, text)`` for every line that holds one of the fixed strings."""
    if not needles:
        return []
    args = ['grep', '-n', '-I', '-F', '--full-name', '--no-color']
    if ref is None:
        args.append('--untracked')
    for needle in needles:
        args += ['-e', needle]
    args += ([ref] if ref else []) + ['--'] + pathspecs
    out = _git(args, top, timeout, ok=(0, 1))
    prefix = f'{ref}:' if ref else ''
    lines = []
    for line in out.split('\n')[:_MAX_HITS]:
        if not line.startswith(prefix):
            continue
        parts = line[len(prefix):].split(':', 2)
        if len(parts) == 3 and parts[1].isdigit():
            lines.append((parts[0], int(parts[1]), parts[2]))
    return lines


def _pages(names: List[Name], lines: List[Tuple[str, int, str]]
           ) -> Tuple[List[dict], Dict[str, int]]:
    """Group the lines by page; a name that is on too many pages is counted, not listed."""
    patterns = [(n.text, _matcher(n)[1]) for n in names if n.searched]
    found: Dict[str, Dict[str, List[int]]] = {}
    for path, number, text in lines:
        for name, pattern in patterns:
            if pattern.search(text):
                found.setdefault(path, {}).setdefault(name, []).append(number)
    spread: Dict[str, int] = {}
    for hits in found.values():
        for name in hits:
            spread[name] = spread.get(name, 0) + 1
    common = {name: count for name, count in spread.items() if count > _COMMON_PAGES}
    pages = []
    for path, hits in found.items():
        kept = {name: numbers for name, numbers in hits.items() if name not in common}
        if kept:
            pages.append({'path': path, 'names': kept})
    pages.sort(key=lambda p: (-len(p['names']), p['path']))
    return pages, dict(sorted(common.items()))


def _needles(names: List[Name]) -> List[str]:
    return list(dict.fromkeys(needle for n in names if n.searched
                              for needle in _matcher(n)[0]))


def search_repository(found: Impact, timeout: Optional[float] = None) -> dict:
    """The pages of the repository itself that mention a changed name."""
    lines = [(path, number, text) for path, number, text
             in _grep(str(found.top), _needles(found.names), None, ['*.md', '*.rst'], timeout)
             if not _NOT_A_PAGE_RE.search(path)
             and not path.startswith(evidence.EXCLUDED_UNTRACKED)]
    pages, common = _pages(found.names, lines)
    for page in pages:
        page['changed'] = page['path'] in found.documents
    return {'pages': pages, 'common': common}


def _is_checkout_of(path: Path, wanted: Official) -> bool:
    """A git repository with a remote of that name: the repository itself or a fork of it."""
    if not path.is_dir() or not gitinfo.is_repository(str(path)):
        return False
    try:
        urls = [gitinfo.normalize_remote(url).lower() for _, url in gitinfo.remotes(str(path))]
    except gitinfo.GitError:
        return False
    return any(url.rsplit('/', 1)[-1] == wanted.name for url in urls)


def find_checkout(top: Path, wanted: Official, given: Optional[str] = None
                  ) -> Tuple[Optional[Path], str]:
    """``(checkout, how it was found)``, or ``(None, why not)``.

    Looked for in this order: the path that was given, ``$ROS2_GATE_DOCS``, and a directory
    with the name of the repository next to this repository, next to a directory above it, or
    in a ``src`` directory above it. Nothing above the home directory is searched.
    """
    for source, value in (('--docs', given),
                          (f'${ENV_CHECKOUT}', os.environ.get(ENV_CHECKOUT))):
        if not value:
            continue
        path = Path(value).expanduser().resolve()
        if not _is_checkout_of(path, wanted):
            raise ValueError(f'{source} {value}: not a git checkout of {wanted.slug} or of a '
                             'fork of it')
        return Path(gitinfo.toplevel(str(path))), source
    home = Path.home()
    for parent in list(top.parents)[:_WORKSPACE_DEPTH]:
        if parent == home.parent or parent.parent == parent:
            break
        for candidate in (parent / wanted.name, parent / 'src' / wanted.name):
            if candidate != top and _is_checkout_of(candidate, wanted):
                return candidate, 'found next to this repository'
        if parent == home:
            break
    return None, (f'no checkout of {wanted.slug} found: pass --docs <directory>, or set '
                  f'{ENV_CHECKOUT}')


def _checkout_ref(checkout: Path, wanted: Official, branch: str) -> Optional[str]:
    """The ref of ``branch`` that is nearest to upstream: a remote branch, then a local one."""
    cwd = str(checkout)
    remotes = gitinfo.remotes(cwd)
    remotes.sort(key=lambda r: gitinfo.normalize_remote(r[1]).lower() != wanted.repository)
    for ref in [f'{name}/{branch}' for name, _ in remotes] + [branch]:
        if gitinfo.ref_exists(ref, cwd):
            return ref
    return None


def _last_fetch(checkout: Path) -> Optional[datetime.date]:
    try:
        path = Path(_git(['rev-parse', '--git-path', 'FETCH_HEAD'], str(checkout)).strip())
        if not path.is_absolute():
            path = checkout / path
        return datetime.date.fromtimestamp(path.stat().st_mtime)
    except (gitinfo.GitError, OSError, ValueError, OverflowError):
        return None


def search_official(found: Impact, wanted: Official, checkout: Path,
                    ref: Optional[str] = None, timeout: Optional[float] = None) -> dict:
    """The pages of the official documentation that mention a changed name.

    Reads the git objects of ``ref`` in the checkout, so a topic branch or uncommitted work
    there does not matter. Raises ``ValueError`` when the branch is not in the checkout.
    """
    cwd = str(checkout)
    branch = found.base_branch or wanted.branch
    if ref is None:
        ref = _checkout_ref(checkout, wanted, branch)
        if ref is None:
            raise ValueError(f'{checkout} has no branch {branch}; fetch it, or pass --docs-ref')
    elif not gitinfo.ref_exists(ref, cwd):
        raise ValueError(f'--docs-ref {ref}: no such ref in {checkout}')
    commit, _, date = _git(['log', '-1', '--format=%h %cs', ref], cwd, timeout).strip() \
        .partition(' ')
    lines = _grep(cwd, _needles(found.names), ref, [wanted.sources], timeout)
    history = tuple(h + '/' for h in wanted.history)
    pages, common = _pages(found.names, [line for line in lines
                                         if not line[0].startswith(history)
                                         and not _SITE_ASSET_RE.search(line[0])])
    result = {'repository': wanted.slug, 'checkout': cwd, 'ref': ref, 'commit': commit,
              'date': date, 'pages': pages, 'common': common, 'release_notes': [],
              'notes': []}
    remotes = [name for name, _ in gitinfo.remotes(cwd)]
    if wanted.release_label and distros.branch_name(ref, remotes) == wanted.branch:
        out = _git(['grep', '-l', '-F', '--full-name', '-e', wanted.release_label, ref, '--',
                    wanted.sources], cwd, timeout, ok=(0, 1))
        result['release_notes'] = sorted(line[len(ref) + 1:] for line in out.split('\n')
                                         if line.startswith(f'{ref}:'))
    fetched = _last_fetch(checkout)
    if fetched is not None:
        result['fetched'] = fetched.isoformat()
        age = (distros.today() - fetched).days
        if age > _STALE_FETCH_DAYS:
            result['notes'].append(f'the checkout was last fetched {age} days ago; run '
                                   f'`git -C {shlex.quote(cwd)} fetch` and search again')
    return result


# --- the ledger and the advisory -----------------------------------------------------------------

def is_complete(wanted: Optional[Official], searched: Optional[dict]) -> bool:
    """True when every place the profile names was searched."""
    return wanted is None or searched is not None


def summary(repository: dict, searched: Optional[dict]) -> str:
    """One line for the ledger: where the changed names are mentioned."""
    def pages(count: int) -> str:
        return f'{count} page{"" if count == 1 else "s"}'

    text = f"{pages(len(repository['pages']))} of this repository"
    if searched is not None:
        text += (f" and {pages(len(searched['pages']))} of {searched['repository']} at "
                 f"{searched['ref']} ({searched['commit']})")
    return text + ' mention the changed names'


def record(found: Impact, repository: dict, searched: Optional[dict],
           argv: Sequence[str]) -> None:
    """Write the search to the evidence ledger, for the tree it was made on."""
    cwd = str(found.top)
    tree = evidence.tree_hash(cwd)
    evidence.append(cwd, {
        'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'command': ' '.join(argv),
        'argv': list(argv),
        'exit_code': 0,
        'head': gitinfo.run_git(['rev-parse', '--verify', '--quiet', 'HEAD'], cwd,
                                check=False).strip() or None,
        'tree_before': tree,
        'tree': tree,
        'cwd': '.',
        'kinds': [KIND],
        'summary': summary(repository, searched),
    })


def is_recorded(cwd: Optional[str] = None) -> bool:
    """True when the ledger holds a documentation search for the current tree."""
    return KIND in evidence.successful_kinds(cwd)


def notice(profile: Optional[Profile], cwd: Optional[str] = None,
           timeout: Optional[float] = _HOOK_TIMEOUT) -> Optional[Notice]:
    """The G10 advisory, or None when there is nothing to say. Never raises.

    It is for a branch that changes what users see while the ledger holds no documentation
    search for the current tree. It stops nothing: whether a page is wrong is a judgment.
    """
    try:
        if mode(profile) != 'advise' or not gitinfo.is_repository(cwd):
            return None
        found = impact(cwd, profile, timeout=timeout)
        if not found.surfaces or is_recorded(cwd):
            return None
        wanted = official(profile, cwd)
    except (gitinfo.GitError, OSError, ValueError):
        return None
    gate = shlex.join(['python3', str(KIT_ROOT / 'gate' / 'ros2-gate')])
    where = 'in this repository'
    if wanted is not None:
        where += (f' and in {wanted.repository}, the official documentation (pass '
                  '`--docs <checkout>` when it is not found)')
    return Notice(
        fact=(f'this branch changes what users of the package see ({found.summary()}), and '
              'no documentation search is recorded for the current tree'),
        todo=(f'Run `{gate} docs-impact`: it lists the pages that mention the changed names, '
              f'{where}. Tell the human which pages it names and what on them no longer '
              'holds; the docs-sync skill covers the change to the documentation and its '
              'pull request'))
