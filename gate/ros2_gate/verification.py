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

"""How a repository is verified, and which evidence it can produce (design section 6.4).

``plan()`` reads the files of the repository and nothing else. It names the kind of
repository, the colcon packages and workspace, and the commands that produce build, test, and
lint evidence. G2 uses it to require only the evidence a repository can produce, and
``ros2-gate verify-plan`` joins it with ``environment.inspect()`` to print commands that run
on this machine.

Kinds, in the order they are tried:

- ``sphinx``: a Sphinx ``conf.py`` at the root or under ``source/``, such as
  ``ros2/ros2_documentation``, when every ``package.xml`` lies in the documentation sources,
  where it is an example for the reader and not a package of the repository.
- ``ament``: a ``package.xml`` anywhere else, built and tested with colcon.
- ``cmake``: a ``CMakeLists.txt`` at the root without a ``package.xml``.
- ``python``: Python project files or test modules; it has no build step.
- ``sphinx`` again, for a ``conf.py`` under ``docs/`` or ``doc/`` and nothing else.
- ``unknown``: none of these.

A repository can state its own commands in a tracked ``.ros2-gate.json``, which wins over the
detection, see ``load_declaration``.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Tuple

from . import commit as commit_checks
from . import evidence, gitinfo
from .profile import Profile

DECLARATION = '.ros2-gate.json'
EVIDENCE_KINDS = ('build', 'test', 'lint')
AMENT, SPHINX, CMAKE, PYTHON, UNKNOWN = 'ament', 'sphinx', 'cmake', 'python', 'unknown'

_READ_LIMIT = 256 * 1024
_MAX_UNITTEST_ROOTS = 6
_MAX_CI_COMMANDS = 12
_WORKSPACE_MARKERS = ('build/COLCON_IGNORE', 'install/.colcon_install_layout',
                      'install/setup.bash', 'log/COLCON_IGNORE')
_WORKSPACE_DEPTH = 6
_PYTHON_DIRS = ('install/lib/python3*', 'install/local/lib/python3*',
                'install/*/lib/python3*', 'install/*/local/lib/python3*')
_SPHINX_PRIMARY = ('conf.py', 'source/conf.py')
_DOCUMENTATION_DIRS = ('source', 'docs', 'doc')
_CONTAINER_FILE_DEPTH = 3
_SPHINX_SECONDARY = ('docs/conf.py', 'doc/conf.py', 'docs/source/conf.py', 'doc/source/conf.py')
_PYTHON_PROJECT = ('pyproject.toml', 'setup.py', 'setup.cfg', 'tox.ini')
_CONTAINER_FILES = ('.devcontainer/devcontainer.json', 'docker-compose.yml',
                    'docker-compose.yaml', 'compose.yml', 'compose.yaml')

_COMMENT_RE = re.compile(r'<!--.*?-->', re.S)
_NAME_RE = re.compile(r'<name>\s*([\w.-]+)\s*</name>')
_BUILD_TYPE_RE = re.compile(r'<build_type[^>]*>\s*([\w.-]+)\s*</build_type>')
_UNDERLAY_RE = re.compile(r'^COLCON_CURRENT_PREFIX="(/[^"$`]+)"', re.M)
_SPHINX_CONF_RE = re.compile(r'\bsphinx\b|^\s*(?:extensions|html_theme|master_doc|root_doc)\s*=',
                             re.I | re.M)
_MAKE_TARGET_RE = re.compile(
    r'^([A-Za-z0-9%][\w.%-]*(?:[ \t]+[A-Za-z0-9%][\w.%-]*)*)[ \t]*:(?![=:])', re.M)
_CTEST_RE = re.compile(r'\b(?:enable_testing|add_test|gtest_discover_tests|catch_discover_tests|'
                       r'ament_add_gtest)\s*\(|\binclude\s*\(\s*CTest\s*\)', re.I)
_TEST_FILE_RE = re.compile(r'(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$')
_PYTEST_CONFIG_RE = re.compile(r'^\[(?:tool\.pytest[\w.]*|tool:pytest|pytest)\]', re.M)
_PYTEST_IMPORT_RE = re.compile(r'^\s*(?:import|from)\s+pytest\b', re.M)
_SHELL_SYNTAX_RE = re.compile(r'[;&|<>()$`*?~]')
_RUN_RE = re.compile(r'^(\s*(?:-\s+)?)run:\s*(.*)$')
_WORKFLOW_RE = re.compile(r'\.github/workflows/[^/]+\.ya?ml$')
_BLOCK_SCALARS = ('|', '>', '|-', '>-', '|+', '>+')
_SEPARATORS = {'&&', '||', ';', '|', '(', ')', '&', ';;'}


@dataclass
class Package:
    """A colcon package of the repository."""

    name: str
    path: str        # directory relative to the repository root, ``.`` for the root itself
    build_type: str

    def to_dict(self) -> dict:
        return {'name': self.name, 'path': self.path, 'build_type': self.build_type}


@dataclass
class Method:
    """One command that produces one kind of evidence."""

    kind: str
    argv: List[str]
    source: str = 'detected'     # detected, or declared in .ros2-gate.json
    in_workspace: bool = False   # run at the colcon workspace root, not the repository root
    note: str = ''

    @property
    def command(self) -> str:
        return shlex.join(self.argv)


@dataclass
class Plan:
    """What ``plan()`` found out about a repository."""

    top: Path
    kind: str = UNKNOWN
    reason: str = 'no package.xml, Sphinx conf.py, CMakeLists.txt, or Python tests found'
    packages: List[Package] = field(default_factory=list)
    changed_packages: List[str] = field(default_factory=list)
    workspace: Optional[Path] = None
    workspace_built: bool = False
    workspace_python: List[str] = field(default_factory=list)
    workspace_underlays: List[str] = field(default_factory=list)
    needs: List[str] = field(default_factory=list)   # colcon, cmake, make, sphinx, pytest
    methods: List[Method] = field(default_factory=list)
    not_applicable: List[str] = field(default_factory=list)
    ci: List[dict] = field(default_factory=list)
    container_files: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def methods_for(self, kind: str) -> List[Method]:
        return [m for m in self.methods if m.kind == kind]

    def applicable(self) -> List[str]:
        return [k for k in EVIDENCE_KINDS if self.methods_for(k)]

    def rundir(self, method: Method) -> Path:
        return self.workspace if method.in_workspace and self.workspace else self.top


def _read(path: Path) -> str:
    try:
        with path.open(encoding='utf-8', errors='replace') as fh:
            return fh.read(_READ_LIMIT)
    except OSError:
        return ''


def _files(top: Path) -> List[str]:
    """Tracked files and untracked files that git does not ignore, without colcon output."""
    out = gitinfo.run_git(['ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                          str(top))
    return [p for p in out.split('\0') if p and not p.startswith(evidence.EXCLUDED_UNTRACKED)]


def _parent(rel: str) -> str:
    return str(PurePosixPath(rel).parent)


def _join(directory: str, name: str) -> str:
    return name if directory == '.' else f'{directory}/{name}'


# --- ament -------------------------------------------------------------------------------------

def _packages(top: Path, files: List[str]) -> List[Package]:
    """The packages colcon would find: no package inside another, none under an ignore marker."""
    fileset = set(files)
    ignored = {_parent(f) for f in files
               if PurePosixPath(f).name in ('COLCON_IGNORE', 'AMENT_IGNORE')}
    dirs = sorted((PurePosixPath(_parent(f)) for f in files
                   if PurePosixPath(f).name == 'package.xml'),
                  key=lambda d: (len(d.parts), str(d)))
    taken: List[PurePosixPath] = []
    found: List[Package] = []
    for d in dirs:
        chain = [d] + list(d.parents)
        if any(str(a) in ignored for a in chain) or any(a in taken for a in d.parents):
            continue
        text = _COMMENT_RE.sub('', _read(top / str(d) / 'package.xml'))
        name = _NAME_RE.search(text)
        if not name:
            continue
        build_type = _BUILD_TYPE_RE.search(text)
        if build_type:
            kind = build_type.group(1)
        elif _join(str(d), 'CMakeLists.txt') in fileset:
            kind = 'cmake'
        elif _join(str(d), 'setup.py') in fileset:
            kind = 'ament_python'
        else:
            kind = 'unknown'
        taken.append(d)
        found.append(Package(name.group(1), str(d), kind))
    return found


def packages(top: Path) -> List[Package]:
    """The colcon packages of the repository at ``top``."""
    return _packages(top, _files(top))


def _changed_files(top: Path, profile: Optional[Profile]) -> List[str]:
    """Files that differ from the base branch, plus untracked ones."""
    base = commit_checks.default_base(profile, str(top)) if profile is not None else None
    names = set()
    for args in (['diff', '--name-only', '-z', base or 'HEAD'],
                 ['ls-files', '-z', '--others', '--exclude-standard']):
        out = gitinfo.run_git(args, str(top), check=False)
        names.update(p for p in out.split('\0') if p)
    return sorted(names)


def _changed_packages(packages: List[Package], changed: Iterable[str]) -> List[str]:
    by_depth = sorted(packages, key=lambda p: -len(PurePosixPath(p.path).parts))
    names = set()
    for rel in changed:
        for pkg in by_depth:
            if pkg.path == '.' or rel.startswith(pkg.path + '/'):
                names.add(pkg.name)
                break
    return sorted(names)


def find_workspace(top: Path) -> Tuple[Path, bool]:
    """``(workspace root, built)``: the nearest directory with colcon output around ``top``.

    Without colcon output the repository root is the workspace, so a build never starts in a
    directory that only looks like a workspace. The home directory and the file system root
    are never taken, because colcon would crawl them.
    """
    home = Path.home()
    for d in ([top] + list(top.parents))[:_WORKSPACE_DEPTH]:
        if d == home or d.parent == d:
            break
        if any((d / marker).exists() for marker in _WORKSPACE_MARKERS):
            return d, True
    return top, False


def _workspace_python(workspace: Path) -> List[str]:
    """``python3.14`` and the like: the interpreters the installed Python packages target."""
    seen = set()
    for pattern in _PYTHON_DIRS:
        seen.update(p.name for p in workspace.glob(pattern) if p.is_dir())
    return sorted(seen)


def _workspace_underlays(workspace: Path) -> List[str]:
    """The prefixes that were sourced when the workspace was built, from its setup script."""
    return _UNDERLAY_RE.findall(_read(workspace / 'install' / 'setup.bash'))


def _detect_ament(p: Plan, packages: List[Package], profile: Optional[Profile]) -> bool:
    if not packages:
        return False
    p.packages = packages
    p.kind = AMENT
    count = len(p.packages)
    p.reason = f'{count} package.xml file{"s" if count != 1 else ""}'
    p.needs = ['colcon']
    p.changed_packages = _changed_packages(p.packages, _changed_files(p.top, profile))
    p.workspace, p.workspace_built = find_workspace(p.top)
    if p.workspace_built:
        p.workspace_python = _workspace_python(p.workspace)
        p.workspace_underlays = _workspace_underlays(p.workspace)
    else:
        for parent in list(p.top.parents)[:_WORKSPACE_DEPTH]:
            if (parent / 'src') in [p.top] + list(p.top.parents):
                p.notes.append(f'{parent} looks like a colcon workspace that is not built yet; '
                               'the commands below build in the repository root, which needs '
                               'the dependencies from a sourced ROS 2 installation')
                break
    selected = p.changed_packages or [pkg.name for pkg in p.packages]
    select = ['--packages-select'] + selected
    p.methods = [
        Method('build', ['colcon', 'build'] + select, in_workspace=True),
        Method('test', ['colcon', 'test'] + select + ['--return-code-on-test-failure'],
               in_workspace=True,
               note='colcon test exits 0 when a test fails unless --return-code-on-test-failure '
                    'is given; it runs the ament linters too'),
    ]
    return True


# --- sphinx ------------------------------------------------------------------------------------

def _sphinx_conf(top: Path, fileset: set, candidates: Iterable[str]) -> Optional[str]:
    for rel in candidates:
        if rel in fileset and _SPHINX_CONF_RE.search(_read(top / rel)):
            return rel
    return None


def make_targets(text: str) -> List[str]:
    """Explicit targets of a Makefile, in file order; ``%`` stands for a catch-all rule."""
    targets: List[str] = []
    for m in _MAKE_TARGET_RE.finditer(text):
        for name in m.group(1).split():
            if name not in targets:
                targets.append(name)
    return targets


def _detect_sphinx(p: Plan, files: List[str], candidates: Iterable[str]) -> bool:
    fileset = set(files)
    conf = _sphinx_conf(p.top, fileset, candidates)
    if conf is None:
        return False
    p.kind = SPHINX
    p.reason = f'Sphinx configuration {conf}'
    p.needs = ['sphinx']
    conf_dir = _parent(conf)
    makefile = None
    for directory in dict.fromkeys([conf_dir, _parent(conf_dir), '.']):
        candidate = _join(directory, 'Makefile')
        if candidate in fileset and 'sphinx' in _read(p.top / candidate).lower():
            makefile = candidate
            break
    if makefile is None:
        p.methods = [Method('build', ['python3', '-m', 'sphinx', '-b', 'html', conf_dir,
                                      'build/html'])]
    else:
        p.reason += f' with {makefile}'
        p.needs.append('make')
        make = ['make'] + (['-C', _parent(makefile)] if _parent(makefile) != '.' else [])
        targets = make_targets(_read(p.top / makefile))
        if 'html' in targets or '%' in targets:
            p.methods.append(Method('build', make + ['html']))
        for kind in ('test', 'lint'):
            names = [t for t in targets if evidence.make_target_kind(t) == kind]
            for name in sorted(names, key=lambda t: t != kind):
                note = 'reads the links over the network' if name == 'linkcheck' else ''
                p.methods.append(Method(kind, make + [name], note=note))
    for directory in dict.fromkeys(['.', conf_dir, _parent(conf_dir)]):
        requirements = _join(directory, 'requirements.txt')
        if requirements in fileset:
            constraints = _join(directory, 'constraints.txt')
            pip = f'pip install -r {requirements}'
            if constraints in fileset:
                pip += f' -c {constraints}'
            p.notes.append(f'the tools come from `{pip}`, in a virtual environment that git '
                           'ignores')
            break
    return True


# --- cmake and python --------------------------------------------------------------------------

def _detect_cmake(p: Plan, files: List[str]) -> bool:
    if 'CMakeLists.txt' not in files:
        return False
    p.kind = CMAKE
    p.reason = 'CMakeLists.txt at the root and no package.xml'
    p.needs = ['cmake']
    p.methods = [Method('build', ['bash', '-c', 'cmake -S . -B build && cmake --build build'])]
    lists = [f for f in files if PurePosixPath(f).name == 'CMakeLists.txt'][:40]
    if any(_CTEST_RE.search(_read(p.top / f)) for f in lists):
        p.methods.append(Method('test', ['ctest', '--test-dir', 'build', '--output-on-failure']))
    return True


def _uses_pytest(top: Path, fileset: set, tests: List[str]) -> bool:
    if 'pytest.ini' in fileset or any(PurePosixPath(f).name == 'conftest.py' for f in fileset):
        return True
    for config in ('pyproject.toml', 'setup.cfg', 'tox.ini'):
        if config in fileset and _PYTEST_CONFIG_RE.search(_read(top / config)):
            return True
    return any(_PYTEST_IMPORT_RE.search(_read(top / f)) for f in tests[:40])


def unittest_roots(fileset: set, tests: List[str]) -> List[Tuple[str, str]]:
    """``(start directory, top-level directory)`` for each ``unittest discover`` run.

    The top-level directory is the first one above the tests that is not a package, so the test
    modules import the way the project's own command imports them.
    """
    def is_package(directory: str) -> bool:
        return directory != '.' and _join(directory, '__init__.py') in fileset

    starts = sorted({_parent(t) for t in tests}, key=lambda d: (len(PurePosixPath(d).parts), d))
    roots: List[Tuple[str, str]] = []
    for start in starts:
        covered = False
        for other, _ in roots:
            prefix = '' if other == '.' else other + '/'
            if start == other or not start.startswith(prefix):
                continue
            # discover walks into sub-packages only.
            below = PurePosixPath(start[len(prefix):])
            chain = [_join(other, str(PurePosixPath(*below.parts[:i + 1])))
                     for i in range(len(below.parts))]
            if all(is_package(d) for d in chain):
                covered = True
                break
        if covered:
            continue
        top_level = start
        while is_package(top_level):
            top_level = _parent(top_level)
        roots.append((start, top_level))
    return roots


def _detect_python(p: Plan, files: List[str]) -> bool:
    fileset = set(files)
    tests = [f for f in files if _TEST_FILE_RE.search(f)]
    project = [f for f in _PYTHON_PROJECT if f in fileset]
    if not tests and not project:
        return False
    p.kind = PYTHON
    p.reason = (', '.join(project) if project else f'{len(tests)} Python test modules') \
        + '; no build step'
    if not tests:
        p.notes.append('no test modules (test_*.py or *_test.py) found')
    elif _uses_pytest(p.top, fileset, tests):
        p.needs = ['pytest']
        p.methods = [Method('test', ['python3', '-m', 'pytest'])]
    else:
        roots = unittest_roots(fileset, tests)
        if len(roots) > _MAX_UNITTEST_ROOTS:
            p.notes.append(f'{len(roots)} test directories; the first {_MAX_UNITTEST_ROOTS} '
                           'are listed')
        for start, top_level in roots[:_MAX_UNITTEST_ROOTS]:
            argv = ['python3', '-m', 'unittest', 'discover', '-s', start]
            if top_level != start:
                argv += ['-t', top_level]
            p.methods.append(Method('test', argv))
    return True


# --- what the repository says itself -----------------------------------------------------------

def _is_tracked(top: Path, rel: str) -> bool:
    return bool(gitinfo.run_git(['ls-files', '--', rel], str(top), check=False).strip())


def load_declaration(top: Path) -> Tuple[Dict[str, List[str]], List[str], Optional[str]]:
    """Read ``.ros2-gate.json``: ``(commands per kind, kinds that do not apply, a note)``.

    ``{"verification": {"build": null, "test": ["./run_tests.sh"]}}`` says that this repository
    has no build step and that ``./run_tests.sh`` is its test. The file counts only when git
    tracks it, so the declaration is part of the repository and visible in review, and never
    something written on the side to get past G2.
    """
    path = top / DECLARATION
    if not path.is_file():
        return {}, [], None
    if not _is_tracked(top, DECLARATION):
        return {}, [], (f'{DECLARATION} is not tracked by git, so it is ignored; committing it '
                        'is a decision for the human')
    try:
        section = json.loads(_read(path)).get('verification')
    except (json.JSONDecodeError, AttributeError):
        return {}, [], f'{DECLARATION} is not a JSON object, so it is ignored'
    if not isinstance(section, dict):
        return {}, [], f'{DECLARATION} has no "verification" object, so it is ignored'
    commands: Dict[str, List[str]] = {}
    not_applicable: List[str] = []
    for kind in EVIDENCE_KINDS:
        if kind not in section:
            continue
        value = section[kind]
        if isinstance(value, str):
            value = [value]
        listed = [v.strip() for v in value if isinstance(v, str) and v.strip()] \
            if isinstance(value, list) else []
        if listed:
            commands[kind] = listed
        else:
            not_applicable.append(kind)
    return commands, not_applicable, None


def declared_commands(cwd: Optional[str] = None) -> Dict[str, List[str]]:
    """The declared commands per kind, for the classification of a recorded command."""
    if not gitinfo.is_repository(cwd):
        return {}
    return load_declaration(Path(gitinfo.toplevel(cwd)))[0]


def _apply_declaration(p: Plan) -> None:
    commands, not_applicable, note = load_declaration(p.top)
    if note:
        p.notes.append(note)
    replaced = set(commands) | set(not_applicable)
    p.methods = [m for m in p.methods if m.kind not in replaced]
    for kind, listed in commands.items():
        for command in listed:
            argv = ['bash', '-c', command] if _SHELL_SYNTAX_RE.search(command) \
                else shlex.split(command)
            p.methods.append(Method(kind, argv, source='declared'))
    p.methods.sort(key=lambda m: EVIDENCE_KINDS.index(m.kind))
    p.not_applicable = not_applicable


# --- what CI runs ------------------------------------------------------------------------------

def _run_commands(text: str) -> List[str]:
    """The shell lines of every ``run:`` entry of a workflow file, without a YAML parser."""
    lines = text.split('\n')
    commands: List[str] = []
    i = 0
    while i < len(lines):
        m = _RUN_RE.match(lines[i])
        i += 1
        if not m:
            continue
        indent, value = len(m.group(1)), m.group(2).strip()
        if value not in _BLOCK_SCALARS:
            if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'':
                value = value[1:-1]
            if value and not value.startswith('#'):
                commands.append(value)
            continue
        pending = ''
        while i < len(lines):
            line = lines[i]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                break
            i += 1
            pending += line.strip()
            if pending.endswith('\\'):
                pending = pending[:-1].rstrip() + ' '
                continue
            if pending and not pending.startswith('#'):
                commands.append(pending)
            pending = ''
    return commands


def _without_messages(line: str) -> str:
    """Drop ``echo`` and ``printf`` commands, whose text may name a tool that is not run."""
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return line
    kept: List[str] = []
    current: List[str] = []
    for tok in tokens + [';']:
        if tok in _SEPARATORS:
            if current and current[0] not in ('echo', 'printf'):
                kept.append(' '.join(current))
            current = []
        else:
            current.append(tok)
    return ' ; '.join(kept)


def ci_commands(top: Path, files: List[str]) -> List[dict]:
    """Build, test, and lint commands in the GitHub workflow files, as hints for a reader.

    They are never turned into commands of the plan: a workflow may also deploy or publish.
    """
    found: List[dict] = []
    seen = set()
    for rel in sorted(f for f in files if _WORKFLOW_RE.fullmatch(f)):
        for command in _run_commands(_read(top / rel)):
            if '${{' in command or command in seen:
                continue
            kinds = evidence.classify(_without_messages(command))
            if kinds:
                seen.add(command)
                found.append({'file': rel, 'command': command, 'kinds': kinds})
    return found[:_MAX_CI_COMMANDS]


# --- the plan ----------------------------------------------------------------------------------

def plan(cwd: Optional[str] = None, profile: Optional[Profile] = None) -> Plan:
    """Inspect the repository around ``cwd``. Raises ``GitError`` outside a repository."""
    p = Plan(top=Path(gitinfo.toplevel(cwd)))
    files = _files(p.top)
    packages = _packages(p.top, files)
    examples = bool(packages) and all(
        PurePosixPath(pkg.path).parts[:1] in [(d,) for d in _DOCUMENTATION_DIRS]
        for pkg in packages)
    if (not packages or examples) and _detect_sphinx(p, files, _SPHINX_PRIMARY):
        if examples:
            p.notes.append(f'{len(packages)} package.xml files lie in the documentation '
                           'sources; they are examples for the reader, not packages to build')
    else:
        (_detect_ament(p, packages, profile)
         or _detect_cmake(p, files)
         or _detect_python(p, files)
         or _detect_sphinx(p, files, _SPHINX_SECONDARY))
    _apply_declaration(p)
    p.ci = ci_commands(p.top, files)
    p.container_files = [f for f in files
                         if len(PurePosixPath(f).parts) <= _CONTAINER_FILE_DEPTH
                         and (f in _CONTAINER_FILES or PurePosixPath(f).name == 'Dockerfile')]
    return p


def profile_kinds(profile: Profile) -> List[str]:
    """The evidence the profile asks for before a push."""
    return [k for k in ('build', 'test')
            if profile.rule(f'verification.{"tests" if k == "test" else k}') == 'required']


def required_kinds(profile: Profile, p: Plan) -> List[str]:
    """The evidence G2 requires here: what the profile asks for and the repository can produce.

    A kind that the repository declares as not applicable is never required. When no command
    is known at all, the profile decides alone, so an unknown repository is not waved through.
    """
    have = p.applicable()
    understood = bool(p.methods)
    return [k for k in profile_kinds(profile)
            if k not in p.not_applicable and (k in have or not understood)]
