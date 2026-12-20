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

"""What to read in somebody else's change before building or testing it.

A build runs the CMake and the setup code of the change, and the tests run its code, on the
machine of whoever builds it and with that person's credentials in reach. For a pull request
from a stranger that is a decision, so it comes after reading the change, not before.

This module gives the reading list. From git alone it names

- the changed files that run during a build or a test, that steer CI or git hooks, or that an
  agent or an editor loads from the checkout, and
- the added lines that download, start a program, touch credentials, or hide their content.

It is a list and not a verdict: most of what it names is ordinary, and a change can do harm
in a way no pattern sees. Nothing is built, run, or fetched, and the text of the change is
only matched and quoted, never interpreted.
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from . import commit as commit_checks
from . import gitinfo
from .profile import Profile

MAX_PATCH_BYTES = 4 * 1024 * 1024
MAX_HITS = 60
MAX_HITS_PER_FILE = 5
MAX_FILES_SHOWN = 20
MAX_EXCERPT = 160
MAX_AUTHORS = 5

# Categories in the order they are tested and printed: the first one that fits a path wins.
CATEGORIES: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ('automation', 'steers CI, git hooks, submodules, or the commands the kit prints',
     ('.github/workflows/*', '.github/actions/*', '.gitlab-ci.yml', 'Jenkinsfile',
      '.circleci/*', '.pre-commit-config.yaml', '.pre-commit-hooks.yaml', '.githooks/*',
      '.gitattributes', '.gitmodules', '.abignore', '.ros2-gate.json')),
    ('agent', 'instructions or configuration that an agent or an editor loads from the checkout',
     ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md', '.cursorrules', '.mcp.json', 'opencode.json',
      '.claude/*', '.codex/*', '.agents/*', '.gemini/*', '.cursor/*', '.vscode/*',
      '.devcontainer/*', '.github/copilot-instructions.md', 'SKILL.md')),
    ('build', 'runs when the packages are configured, generated, and built',
     ('CMakeLists.txt', '*.cmake', '*.cmake.in', 'setup.py', 'setup.cfg', 'pyproject.toml',
      'package.xml', 'colcon.pkg', 'colcon.meta', 'Makefile', 'GNUmakefile', '*.mk', '*.em',
      'conanfile.py', 'conanfile.txt', 'Dockerfile', 'Dockerfile.*', '*.dockerfile',
      'docker-compose*.yml', 'docker-compose*.yaml', 'requirements*.txt', '*.repos',
      'Cargo.toml', 'build.rs')),
    ('script', 'a script or a new executable file',
     ('*.sh', '*.bash', '*.zsh', '*.bat', '*.cmd', '*.ps1')),
    ('test', 'runs in the tests',
     ('conftest.py', 'test_*.py', '*_test.py', 'test_*.cpp', '*_test.cpp', 'test_*.c',
      '*_test.c', '*.test', '*.test.xml')),
    ('binary', 'cannot be read in a diff', ()),
)
_TEST_DIRS = {'test', 'tests', 'testing'}
# Documentation is listed when it is agent configuration, and its lines are not matched:
# a README that shows ``curl`` runs nothing.
_PROSE = ('.md', '.rst', '.txt', '.adoc', '.svg', '.html', '.css', '.dox')

# What an added line may do, in the order the kinds are tested. A line counts once.
PATTERNS: Tuple[Tuple[str, 're.Pattern'], ...] = (
    ('credential', re.compile(
        r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{30,}|'
        r'\bgithub_pat_[A-Za-z0-9_]{40,}|\bAKIA[0-9A-Z]{16}\b|\bsk-ant-[A-Za-z0-9_-]{20,}|'
        r'\bxox[baprs]-[A-Za-z0-9-]{10,}')),
    ('reads credentials', re.compile(
        r'GITHUB_ACCESS_TOKEN|GITHUB_TOKEN|\bGH_TOKEN\b|[A-Z_]*API_KEY\b|AWS_SECRET|'
        r'AWS_ACCESS_KEY|\.ssh/|\bid_(?:rsa|ed25519|ecdsa)\b|\.netrc\b|\.aws/|\.config/gh\b|'
        r'\.git-credentials|\.docker/config|/etc/(?:passwd|shadow)\b|\$\{\{\s*secrets\.|'
        r'gh\s+auth\s+token|\bkeyring\b')),
    ('network', re.compile(
        r'\b(?:curl|wget)\b|file\s*\(\s*DOWNLOAD|\bFetchContent_|\bExternalProject_Add\b|'
        r'\bgit\s+clone\b|\bpip3?\s+install\b|\bapt(?:-get)?\s+install\b|urllib\.request|'
        r'\burlopen\b|\burlretrieve\b|\brequests\.(?:get|post|put|request)\b|http\.client|'
        r'\bsocket\.(?:socket|create_connection)\b|\bnetcat\b|/dev/tcp/|\bscp\b|\brsync\b',
        re.I)),
    ('runs a program', re.compile(
        r'\bexecute_process\s*\(|\badd_custom_(?:command|target)\s*\(|\bsubprocess\.|'
        r'\bos\.(?:system|popen|exec[lv]p?e?|spawn\w*)\s*\(|\bpopen\s*\(|\bsystem\s*\(|'
        r'\bexec[lv]p?e?\s*\(|\beval\s*\(|\bexec\s*\(|__import__\s*\(|\bpickle\.loads?\b|'
        r'\bdlopen\s*\(|\b(?:ba)?sh\s+-c\b|\bpowershell\b|\bInvoke-Expression\b')),
    ('hides its content', re.compile(
        r'base64\s+(?:-d|--decode)\b|\bb64decode\b|\bfromhex\s*\(|(?:\\x[0-9a-fA-F]{2}){8,}|'
        r'[A-Za-z0-9+/=]{200,}|\bchr\s*\(\s*\d+\s*\)\s*\+\s*chr\s*\(')),
)
# The text of a line that looks like a credential is never repeated.
_NOT_SHOWN = 'credential'

_CONTROL_RE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')
_HUNK_RE = re.compile(r'^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@')
_QUOTED_PATH_RE = re.compile(r'^"(.*)"$')


@dataclass
class Hit:
    """One added line that is worth reading."""

    path: str
    line: int
    kind: str
    text: str

    def to_dict(self) -> dict:
        return {'path': self.path, 'line': self.line, 'kind': self.kind, 'text': self.text}


@dataclass
class Inspection:
    """The reading list for one change."""

    base: Optional[str] = None
    head: str = 'HEAD'
    commits: int = 0
    files: int = 0
    by_others: Dict[str, int] = field(default_factory=dict)
    by_local: int = 0
    categories: Dict[str, List[str]] = field(default_factory=dict)
    hits: List[Hit] = field(default_factory=list)
    hits_left_out: int = 0
    truncated: bool = False
    notes: List[str] = field(default_factory=list)

    @property
    def attention(self) -> bool:
        """True when the list is not empty."""
        return bool(self.categories or self.hits or self.truncated)

    def to_dict(self) -> dict:
        return {
            'base': self.base, 'head': self.head, 'commits': self.commits, 'files': self.files,
            'commits_by_others': self.by_others, 'commits_by_local_identity': self.by_local,
            'attention': self.attention,
            'categories': [{'name': name, 'meaning': meaning,
                            'files': self.categories[name]}
                           for name, meaning, _ in CATEGORIES if name in self.categories],
            'hits': [hit.to_dict() for hit in self.hits],
            'hits_left_out': self.hits_left_out, 'truncated': self.truncated,
            'notes': self.notes,
        }


def clean(text: str, limit: int = MAX_EXCERPT) -> str:
    """One printable line of at most ``limit`` characters; the change's text is data."""
    flat = ' '.join(_CONTROL_RE.sub(' ', text).split())
    return flat if len(flat) <= limit else flat[:limit - 3] + '...'


def categorize(path: str, executable: bool = False, binary: bool = False) -> Optional[str]:
    """The category of a changed path, or None when the path alone says nothing."""
    if binary:
        return 'binary'
    name = path.rsplit('/', 1)[-1]
    for category, _, patterns in CATEGORIES:
        for pattern in patterns:
            if '/' in pattern:
                # A directory pattern fits at the root and below any directory.
                if fnmatch.fnmatchcase(path, pattern) or \
                        fnmatch.fnmatchcase(path, '*/' + pattern):
                    return category
            elif fnmatch.fnmatchcase(name, pattern):
                return category
        if category == 'script' and executable:
            return category
        if category == 'test' and _TEST_DIRS.intersection(path.split('/')[:-1]):
            return category
    return None


def _is_prose(path: str) -> bool:
    """Documentation, unless its name makes it a build file such as ``CMakeLists.txt``."""
    return path.lower().endswith(_PROSE) and categorize(path) in (None, 'agent')


def match_line(text: str) -> Optional[str]:
    """The kind of an added line, or None for an ordinary one."""
    for kind, pattern in PATTERNS:
        if pattern.search(text):
            return kind
    return None


def _git_bytes(args: List[str], cwd: Optional[str], limit: Optional[int] = None
               ) -> Tuple[str, bool]:
    """git output as text, read as bytes because a patch need not be valid UTF-8."""
    command = ['git', '-c', 'core.quotePath=false'] + args
    try:
        proc = subprocess.Popen(command, cwd=cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
    except FileNotFoundError as exc:
        raise gitinfo.GitError('git is not installed or not on PATH') from exc
    assert proc.stdout is not None
    data = proc.stdout.read(limit + 1) if limit is not None else proc.stdout.read()
    truncated = limit is not None and len(data) > limit
    if truncated:
        data = data[:limit]
        proc.kill()
    proc.stdout.close()
    code = proc.wait()
    if code != 0 and not truncated:
        raise gitinfo.GitError(f"git {' '.join(args[:3])} failed")
    return data.decode('utf-8', errors='replace'), truncated


_DIFF = ['diff', '--no-renames', '--no-ext-diff', '--no-textconv', '--no-color']


def _changed(base: str, head: str, cwd: Optional[str]) -> List[Tuple[str, bool, bool]]:
    """``(path, executable, binary)`` for every file the change adds or modifies."""
    raw, _ = _git_bytes(_DIFF + ['--raw', '-z', base, head], cwd)
    fields = raw.split('\0')
    modes: Dict[str, Tuple[str, str]] = {}
    for meta, path in zip(fields[0::2], fields[1::2]):
        parts = meta.split()
        if len(parts) >= 5 and parts[4][:1] in ('A', 'M', 'T'):
            modes[path] = (parts[0].lstrip(':'), parts[1])
    numstat, _ = _git_bytes(_DIFF + ['--numstat', '-z', base, head], cwd)
    binary = {entry.split('\t', 2)[2] for entry in numstat.split('\0')
              if entry.startswith('-\t-\t')}
    result = []
    for path, (old, new) in modes.items():
        became_executable = new == '100755' and old != '100755'
        result.append((path, became_executable, path in binary))
    return result


def _patch_path(line: str) -> str:
    """The path of a ``+++ b/path`` line; git quotes a path with unusual characters."""
    text = line[4:].rstrip('\n').split('\t', 1)[0]
    quoted = _QUOTED_PATH_RE.match(text)
    if quoted:
        text = quoted.group(1)
    return text[2:] if text.startswith('b/') else text


def scan_patch(patch: str, skip: Iterable[str] = ()) -> Tuple[List[Hit], int]:
    """The added lines of a ``-U0`` patch that match a pattern, and how many were left out."""
    skipped = set(skip)
    hits: List[Hit] = []
    left_out = 0
    per_file: Dict[str, int] = {}
    path = None
    number = 0
    previous = ''
    for line in patch.split('\n'):
        # A file header is the pair of a --- line and a +++ line; an added line that starts
        # with ++ is not one.
        header = line.startswith('+++ ') and previous.startswith('--- ')
        previous = line
        if header:
            path = _patch_path(line)
            if path == '/dev/null' or path in skipped or _is_prose(path):
                path = None
            continue
        hunk = _HUNK_RE.match(line)
        if hunk:
            number = int(hunk.group(1))
            continue
        if path is None or not line.startswith('+'):
            continue
        kind = match_line(line[1:])
        if kind is not None:
            if len(hits) >= MAX_HITS or per_file.get(path, 0) >= MAX_HITS_PER_FILE:
                left_out += 1
            else:
                per_file[path] = per_file.get(path, 0) + 1
                shown = 'a string that looks like a credential (not shown)' \
                    if kind == _NOT_SHOWN else clean(line[1:])
                hits.append(Hit(clean(path, 200), number, kind, shown))
        number += 1
    return hits, left_out


def _authors(base: str, head: str, cwd: Optional[str]) -> Tuple[Dict[str, int], int, int]:
    """``(commits by each other author, commits by the local identity, all commits)``."""
    out = gitinfo.run_git(['log', '--no-show-signature', '--format=%an%x00%ae',
                           f'{base}..{head}'], cwd)
    try:
        _, local_email = gitinfo.author_ident(cwd)
    except gitinfo.GitError:
        local_email = ''
    others: Dict[str, int] = {}
    local = total = 0
    for row in out.split('\n'):
        if '\0' not in row:
            continue
        name, email = row.split('\0', 1)
        total += 1
        if local_email and email.strip().lower() == local_email.lower():
            local += 1
        else:
            key = clean(name, 60) or 'unknown'
            others[key] = others.get(key, 0) + 1
    return others, local, total


def inspect(profile: Profile, cwd: Optional[str] = None, base: Optional[str] = None,
            head: str = 'HEAD') -> Inspection:
    """Build the reading list for ``base..head``; the base defaults to the merge base."""
    result = Inspection(head=head)
    if base is None:
        start = commit_checks.default_base(profile, cwd)
    else:
        start = gitinfo.merge_base(base, head, cwd)
    if start is None:
        result.notes.append('no base branch was found; pass --base <ref>, for example the '
                            'remote branch the pull request targets')
        return result
    result.base = start
    result.by_others, result.by_local, result.commits = _authors(start, head, cwd)
    changed = _changed(start, head, cwd)
    result.files = len(changed)
    binaries = []
    for path, executable, binary in sorted(changed):
        category = categorize(path, executable, binary)
        if category:
            result.categories.setdefault(category, []).append(clean(path, 200))
        if binary:
            binaries.append(path)
    patch, result.truncated = _git_bytes(_DIFF + ['-U0', start, head], cwd, MAX_PATCH_BYTES)
    result.hits, result.hits_left_out = scan_patch(patch, skip=binaries)
    if result.truncated:
        result.notes.append(f'the diff is larger than {MAX_PATCH_BYTES // (1024 * 1024)} MiB, '
                            'so only its first part was matched; a change of that size is '
                            'read in full or built in a sandbox')
    if result.commits and not result.by_others:
        result.notes.append('every commit is by the local git identity; this list is meant '
                            'for a change that somebody else wrote')
    return result


def describe(result: Inspection) -> str:
    """The reading list as text."""
    if result.base is None:
        return '\n'.join(result.notes)
    lines = [f'change: {result.files} file(s) in {result.commits} commit(s) since '
             f'{result.base[:10]}']
    if result.by_others:
        ranked = sorted(result.by_others.items(), key=lambda item: (-item[1], item[0]))
        who = ', '.join(f'{count} by {name}' for name, count in ranked[:MAX_AUTHORS])
        if len(ranked) > MAX_AUTHORS:
            rest = sum(count for _, count in ranked[MAX_AUTHORS:])
            who += f', {rest} by {len(ranked) - MAX_AUTHORS} more'
        mine = f', {result.by_local} by the local git identity' if result.by_local else ''
        lines.append(f'authors: {who}{mine}')
    if result.categories:
        lines += ['', 'files to read before any build or test:']
        for name, meaning, _ in CATEGORIES:
            files = result.categories.get(name)
            if not files:
                continue
            lines.append(f'  {name} ({meaning}):')
            lines += [f'    {path}' for path in files[:MAX_FILES_SHOWN]]
            if len(files) > MAX_FILES_SHOWN:
                lines.append(f'    and {len(files) - MAX_FILES_SHOWN} more')
    if result.hits:
        lines += ['', 'added lines to read, quoted from the change:']
        lines += [f'  {hit.path}:{hit.line} [{hit.kind}] {hit.text}' for hit in result.hits]
        if result.hits_left_out:
            lines.append(f'  and {result.hits_left_out} more matching line(s) not shown')
    lines.append('')
    if result.attention:
        lines.append('This is a reading list, not a verdict: most of it is ordinary, and a '
                     'change can do harm in a way no pattern sees. Read these parts of the '
                     'diff first; when something downloads, starts a program, or reads '
                     'credentials without a reason in the change, stop and tell the human '
                     'before building.')
    else:
        lines.append('No build, script, test, automation, or agent file changes, and no added '
                     'line matches. The sources still compile and run in the tests, so the '
                     'diff is read before the build as usual.')
    lines += [f'note: {note}' for note in result.notes]
    return '\n'.join(lines)
