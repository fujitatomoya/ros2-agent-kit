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

"""The evidence ledger (design section 6.4).

``ros2-gate run -- <cmd>`` records the command, its exit code, the time, HEAD,
and a hash of the working tree in ``.ros2-agent-kit/evidence.jsonl`` at the
repository root. ``ros2-gate evidence`` prints only the entries whose tree hash
matches the current tree, so a claim can be checked against what was run.

The tree hash covers HEAD, the diff of tracked files against HEAD, and the
contents of untracked files, except the usual colcon output directories and the
ledger directory itself, so a build does not invalidate its own evidence.

An entry is build, test, or lint evidence by its command line: colcon, CMake,
make with its targets, Sphinx, pytest, unittest, and the ament linters are
known, and a repository adds its own commands in ``.ros2-gate.json`` (see
``verification.load_declaration``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import gitinfo

LEDGER_DIR = '.ros2-agent-kit'
LEDGER_FILE = 'evidence.jsonl'
EXCLUDED_UNTRACKED = ('build/', 'install/', 'log/', LEDGER_DIR + '/')

_PYTHON = r'\bpython3?(?:\.\d+)?\s+-m\s+'
KINDS: Dict[str, re.Pattern] = {
    'build': re.compile(r'\bcolcon\s+build\b|\bcmake\s+--build\b|\bninja\b|\bcatkin\b|'
                        r'\brosdoc2\s+build\b'),
    'test': re.compile(r'\bcolcon\s+test\b|\bctest\b|\bpytest\b|\blaunch_test\b|\bgtest\b|'
                       + _PYTHON + r'unittest\b|(?:^|[\s;&|(])(?:tox|nox)(?=\s|$)'),
    'lint': re.compile(r'\bament_(?:uncrustify|cpplint|flake8|pep257|lint_cmake|copyright|xmllint|'
                       r'lint_auto|mypy|clang_format|clang_tidy|cppcheck)\b|\bpre-commit\b|'
                       r'\bdoc8\b|\bcodespell\b|\bsphinx-lint\b|\bflake8\b|\bruff\s+check\b'),
}
_ORDER = ('build', 'test', 'lint')
_SPHINX_RE = re.compile(r'\bsphinx-build\b|' + _PYTHON + r'sphinx\b')
_SPHINX_LINKCHECK_RE = re.compile(r'-[bM]\s*linkcheck\b')
_MAKE_RE = re.compile(r'(?:^|[\s;&|(/])make(?=\s|$)((?:[ \t]+[^\s;&|()]+)*)')
_MAKE_VALUE_FLAGS = ('-C', '-f', '-I', '-o', '-W', '--directory', '--file')
_MAKE_NO_EVIDENCE = ('clean', 'distclean', 'help', 'serve', 'uninstall')


def make_target_kind(target: str) -> Optional[str]:
    """The evidence a ``make`` target gives, by its name; a target that is not known builds."""
    t = target.lower()
    if t in ('test', 'tests', 'check') or t.startswith(('test-', 'test_')) \
            or t.endswith(('-test', '_test', '-tests', '_tests')):
        return 'test'
    if t in ('lint', 'spellcheck', 'linkcheck', 'codespell') \
            or t.startswith(('lint-', 'lint_', 'check-', 'check_')) \
            or t.endswith(('-lint', '_lint', '-check', '_check')):
        return 'lint'
    if t in _MAKE_NO_EVIDENCE:
        return None
    return 'build'


def _make_kinds(command: str) -> set:
    kinds = set()
    for m in _MAKE_RE.finditer(command):
        args = m.group(1).split()
        targets = []
        i = 0
        while i < len(args):
            arg = args[i]
            if arg in _MAKE_VALUE_FLAGS or (arg == '-j' and args[i + 1:i + 2]
                                            and args[i + 1].isdigit()):
                i += 2
                continue
            if not arg.startswith('-') and '=' not in arg:
                targets.append(arg)
            i += 1
        kinds.update(filter(None, map(make_target_kind, targets or ['all'])))
    return kinds


def _flat(text: str) -> str:
    """A command line the way ``run_and_record`` stores it: the words joined by one space."""
    try:
        return ' '.join(shlex.split(text))
    except ValueError:
        return ' '.join(text.split())


def classify(command: str, declared: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Which kinds of evidence a command provides. ``colcon test`` also covers lint.

    ``declared`` holds the commands a repository names per kind in ``.ros2-gate.json``; a
    recorded command that contains one of them provides that kind.
    """
    kinds = {k for k, pat in KINDS.items() if pat.search(command)}
    kinds |= _make_kinds(command)
    if _SPHINX_RE.search(command):
        kinds.add('lint' if _SPHINX_LINKCHECK_RE.search(command) else 'build')
    if re.search(r'\bcolcon\s+test\b', command):
        kinds.add('lint')
    recorded = ' '.join(command.split())
    for kind, commands in (declared or {}).items():
        if kind in _ORDER and any(_flat(c) and _flat(c) in recorded for c in commands):
            kinds.add(kind)
    return [k for k in _ORDER if k in kinds]


def ensure_excluded(top: Path) -> None:
    """Add the ledger directory to ``.git/info/exclude`` once."""
    try:
        exclude = Path(gitinfo.run_git(['rev-parse', '--git-path', 'info/exclude'], str(top)).strip())
        if not exclude.is_absolute():
            exclude = top / exclude
        exclude.parent.mkdir(parents=True, exist_ok=True)
        line = LEDGER_DIR + '/'
        existing = exclude.read_text(encoding='utf-8') if exclude.exists() else ''
        if line not in existing.split('\n'):
            with exclude.open('a', encoding='utf-8') as fh:
                if existing and not existing.endswith('\n'):
                    fh.write('\n')
                fh.write(line + '\n')
    except (gitinfo.GitError, OSError):
        pass


def ledger_path(cwd: Optional[str] = None, create: bool = False) -> Path:
    """The ledger file. Only ``create`` touches the repository, by excluding the ledger."""
    top = Path(gitinfo.toplevel(cwd))
    if create:
        ensure_excluded(top)
    return top / LEDGER_DIR / LEDGER_FILE


def tree_hash(cwd: Optional[str] = None) -> str:
    top = Path(gitinfo.toplevel(cwd))
    h = hashlib.sha256()
    head = gitinfo.run_git(['rev-parse', '--verify', '--quiet', 'HEAD'], str(top), check=False).strip()
    h.update((head or 'no-head').encode())
    if head:
        diff = subprocess.run(['git', 'diff', 'HEAD', '--binary', '--no-color'], cwd=str(top),
                              capture_output=True, check=False).stdout
        h.update(diff)
    untracked = gitinfo.run_git(['ls-files', '--others', '--exclude-standard', '-z'], str(top))
    for rel in sorted(p for p in untracked.split('\0') if p):
        if rel.startswith(EXCLUDED_UNTRACKED):
            continue
        h.update(rel.encode())
        try:
            h.update(hashlib.sha256((top / rel).read_bytes()).digest())
        except OSError:
            h.update(b'unreadable')
    return h.hexdigest()


def read_entries(cwd: Optional[str] = None) -> List[dict]:
    path = ledger_path(cwd)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding='utf-8').split('\n'):
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def matching_entries(cwd: Optional[str] = None, tree: Optional[str] = None) -> List[dict]:
    tree = tree or tree_hash(cwd)
    return [e for e in read_entries(cwd) if e.get('tree') == tree]


def successful_kinds(cwd: Optional[str] = None, tree: Optional[str] = None) -> Dict[str, dict]:
    """Kind -> the latest successful entry for the current tree."""
    found: Dict[str, dict] = {}
    for e in matching_entries(cwd, tree):
        if e.get('exit_code') == 0:
            for kind in e.get('kinds', []):
                found[kind] = e
    return found


def prune(cwd: Optional[str] = None) -> Tuple[int, int]:
    """Drop the entries that can never match again; returns ``(kept, dropped)``.

    The tree hash of an entry covers its commit, so an entry counts only while that commit is
    checked out. Once the commit is the tip of no local branch, as after a merged branch is
    deleted, the entry is history that nothing reads.
    """
    path = ledger_path(cwd)
    if not path.exists():
        return 0, 0
    top = str(path.parent.parent)
    live = set(gitinfo.run_git(['for-each-ref', '--format=%(objectname)', 'refs/heads'],
                               top).split())
    head = gitinfo.run_git(['rev-parse', '--verify', '--quiet', 'HEAD'], top, check=False)
    live.add(head.strip() or None)
    kept: List[str] = []
    dropped = 0
    for line in path.read_text(encoding='utf-8').split('\n'):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            entry = None
        if isinstance(entry, dict) and entry.get('head') in live:
            kept.append(line.strip())
        else:
            dropped += 1
    if dropped:
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_text(''.join(k + '\n' for k in kept), encoding='utf-8')
        os.replace(tmp, path)
    return len(kept), dropped


def run_and_record(argv: List[str], cwd: Optional[str] = None,
                   declared: Optional[Dict[str, List[str]]] = None) -> int:
    """Run ``argv`` with inherited stdio, record the outcome, return its exit code.

    ``declared`` is passed on to ``classify``.
    """
    top = gitinfo.toplevel(cwd)
    command = ' '.join(argv)
    tree_before = tree_hash(cwd)
    started = time.time()
    try:
        proc = subprocess.run(argv, cwd=cwd or top, check=False)
        code = proc.returncode
    except FileNotFoundError:
        code = 127
    duration = round(time.time() - started, 1)
    entry = {
        'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        'command': command,
        'argv': argv,
        'exit_code': code,
        'duration_s': duration,
        'head': gitinfo.run_git(['rev-parse', '--verify', '--quiet', 'HEAD'], top, check=False).strip() or None,
        'tree_before': tree_before,
        'tree': tree_hash(cwd),
        'cwd': os.path.relpath(os.path.abspath(cwd or top), top),
        'kinds': classify(command, declared),
    }
    append(cwd, entry)
    return code


def append(cwd: Optional[str], entry: dict) -> None:
    """Add one entry to the ledger of the repository around ``cwd``."""
    path = ledger_path(cwd, create=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(entry) + '\n')


def format_entry(e: dict, current: bool = True) -> str:
    head = (e.get('head') or '')[:10]
    mark = '' if current else ' (stale tree)'
    summary = f": {e['summary']}" if e.get('summary') else ''
    return (f"{e.get('timestamp', '?')}  exit {e.get('exit_code')}  HEAD {head}  "
            f"{e.get('command', '')}{summary}{mark}")
