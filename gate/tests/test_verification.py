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

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import helpers
from ros2_gate import evidence, guard, verification

OSRA = helpers.load_profile('osra-ros2')
DCO = helpers.load_profile('generic-dco')
IDS = helpers.identities()

PACKAGE_XML = '''<?xml version="1.0"?>
<package format="3">
  <!-- <name>commented_out</name> -->
  <name>{name}</name>
  <version>0.0.0</version>
  <export>
    <build_type>{build_type}</build_type>
  </export>
</package>
'''

# The targets of the Makefile of ros2/ros2_documentation, without their recipes.
DOCS_MAKEFILE = '''SOURCE     = source
PYTHON := python3
BUILD      = $(PYTHON) -m sphinx

help:
\t@$(BUILD) -M help "$(SOURCE)" "$(OUT)" $(OPTS)

multiversion: Makefile
\tsphinx-multiversion $(OPTS) "$(SOURCE)" build/html

%: Makefile
\t@$(BUILD) -M $@ "$(SOURCE)" "$(OUT)" $(OPTS)

lint:
\t./sphinx-lint-with-ros source

test:
\tdoc8 --ignore D001  --ignore-path $(OUT) -- $(SOURCE)

test-tools:
\t$(PYTHON) -m pytest test/

spellcheck:
\tgit ls-files '*.md' '*.rst' | xargs codespell

linkcheck:
\t$(BUILD) -b linkcheck $(OPTS) $(SOURCE) $(LINKCHECKDIR)

serve:
\tsphinx-autobuild -c . $(SOURCE) $(OUT)/html

.PHONY: help Makefile multiversion test test-tools linkcheck serve lint spellcheck
'''

WORKFLOW = '''name: ci
jobs:
  test:
    steps:
      - name: single line
        run: make test
      - name: a block
        run: |
          pip install -r requirements.txt
          make check-dictionaries || (echo "run: make sort-dictionaries")
          python3 -m pytest \\
            test/
      - name: needs the workflow context
        run: python3 -m pytest --base "${{ github.sha }}"
      - name: only a message
        run: echo "colcon test is not run here"
'''


def write(repo, files):
    for rel, text in files.items():
        path = Path(repo, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def repo_with(files, repo=None):
    """A repository on ``rolling`` with ``files`` committed and ``origin/rolling`` at them."""
    if repo is None:
        repo = helpers.new_repo()
    else:
        Path(repo).mkdir(parents=True)
        helpers.git(repo, 'init', '-q', '-b', 'rolling')
        helpers.git(repo, 'config', 'user.name', helpers.HUMAN[0])
        helpers.git(repo, 'config', 'user.email', helpers.HUMAN[1])
        helpers.git(repo, 'config', 'commit.gpgsign', 'false')
    write(repo, files)
    helpers.git(repo, 'add', '-A')
    helpers.git(repo, 'commit', '-q', '-s', '-m', 'base')
    helpers.git(repo, 'branch', 'origin/rolling')
    return repo


def commands(plan, kind):
    return [m.command for m in plan.methods_for(kind)]


class Ament(unittest.TestCase):

    def setUp(self):
        self.repo = repo_with({
            'pkg_a/package.xml': PACKAGE_XML.format(name='pkg_a', build_type='ament_cmake'),
            'pkg_a/src/a.cpp': 'int a;\n',
            # colcon does not look for packages inside a package.
            'pkg_a/test/fixture/package.xml': PACKAGE_XML.format(name='fixture', build_type='x'),
            'pkg_b/package.xml': PACKAGE_XML.format(name='pkg_b', build_type='ament_python'),
            'pkg_b/pkg_b/node.py': 'x = 1\n',
            'ignored/COLCON_IGNORE': '',
            'ignored/pkg_c/package.xml': PACKAGE_XML.format(name='pkg_c', build_type='cmake'),
            'docs/conf.py': 'extensions = ["sphinx.ext.autodoc"]\n',
        })

    def test_packages_and_commands(self):
        plan = verification.plan(self.repo, OSRA)
        self.assertEqual(plan.kind, verification.AMENT)
        self.assertEqual([(p.name, p.path, p.build_type) for p in plan.packages],
                         [('pkg_a', 'pkg_a', 'ament_cmake'), ('pkg_b', 'pkg_b', 'ament_python')])
        self.assertEqual(plan.changed_packages, [])
        self.assertEqual(commands(plan, 'build'), ['colcon build --packages-select pkg_a pkg_b'])
        self.assertEqual(commands(plan, 'test'),
                         ['colcon test --packages-select pkg_a pkg_b '
                          '--return-code-on-test-failure'])
        self.assertTrue(all(m.in_workspace for m in plan.methods))
        self.assertEqual(plan.needs, ['colcon'])
        self.assertEqual(verification.required_kinds(OSRA, plan), ['build', 'test'])
        # Not built: the repository root is the workspace.
        self.assertEqual((plan.workspace, plan.workspace_built), (Path(self.repo), False))

    def test_changed_packages_select_the_build(self):
        helpers.git(self.repo, 'checkout', '-q', '-b', 'feature')
        write(self.repo, {'pkg_b/pkg_b/node.py': 'x = 2\n'})
        helpers.git(self.repo, 'commit', '-q', '-s', '-am', 'change pkg_b')
        plan = verification.plan(self.repo, OSRA)
        self.assertEqual(plan.changed_packages, ['pkg_b'])
        self.assertEqual(commands(plan, 'build'), ['colcon build --packages-select pkg_b'])
        # An untracked file counts as a change as well.
        write(self.repo, {'pkg_a/src/new.cpp': 'int n;\n', 'README.md': 'no package\n'})
        self.assertEqual(verification.plan(self.repo, OSRA).changed_packages, ['pkg_a', 'pkg_b'])

    def test_built_workspace_around_the_repository(self):
        workspace = Path(tempfile.mkdtemp(prefix='ros2gate-ws-'))
        repo = repo_with({'package.xml': PACKAGE_XML.format(name='solo', build_type='ament_cmake')},
                         repo=str(workspace / 'src' / 'org' / 'solo'))
        plan = verification.plan(repo, OSRA)
        self.assertEqual((plan.workspace, plan.workspace_built), (Path(repo), False))
        self.assertTrue(any('not built yet' in note for note in plan.notes))
        write(workspace, {
            'build/COLCON_IGNORE': '',
            'install/setup.bash': ('COLCON_CURRENT_PREFIX="/opt/ros/jazzy"\n'
                                   'COLCON_CURRENT_PREFIX="$(builtin cd "`dirname x`" && pwd)"\n'),
            'install/solo/lib/python3.12/site-packages/solo/__init__.py': '',
        })
        plan = verification.plan(repo, OSRA)
        self.assertEqual((plan.workspace, plan.workspace_built), (workspace, True))
        self.assertEqual(plan.workspace_python, ['python3.12'])
        self.assertEqual(plan.workspace_underlays, ['/opt/ros/jazzy'])
        self.assertEqual(plan.rundir(plan.methods[0]), workspace)
        self.assertEqual([p.path for p in plan.packages], ['.'])

    def test_home_directory_is_never_a_workspace(self):
        home = Path(tempfile.mkdtemp(prefix='ros2gate-home-'))
        write(home, {'build/COLCON_IGNORE': ''})
        top = home / 'src' / 'repo'
        top.mkdir(parents=True)
        old = os.environ.get('HOME')
        os.environ['HOME'] = str(home)
        try:
            self.assertEqual(verification.find_workspace(top), (top, False))
        finally:
            if old is None:
                del os.environ['HOME']
            else:
                os.environ['HOME'] = old
        self.assertEqual(verification.find_workspace(top), (home, True))


class Documentation(unittest.TestCase):

    def test_documentation_tree_like_ros2_documentation(self):
        repo = repo_with({
            'conf.py': 'import sphinx\nextensions = []\n',
            'Makefile': DOCS_MAKEFILE,
            'requirements.txt': 'sphinx\n',
            'constraints.txt': 'sphinx==8.0\n',
            'setup.py': '# not a package\n',
            'test/test_tools.py': 'import pytest\n',
            'source/index.rst': 'Title\n=====\n',
            # A tutorial ships an example package; it is not a package of this repository.
            'source/Tutorials/resources/demo/package.xml':
                PACKAGE_XML.format(name='demo', build_type='ament_cmake'),
        })
        plan = verification.plan(repo, OSRA)
        self.assertEqual(plan.kind, verification.SPHINX)
        self.assertEqual(plan.packages, [])
        self.assertEqual(plan.needs, ['sphinx', 'make'])
        self.assertEqual(commands(plan, 'build'), ['make html'])
        self.assertEqual(commands(plan, 'test'), ['make test', 'make test-tools'])
        self.assertEqual(commands(plan, 'lint'), ['make lint', 'make spellcheck', 'make linkcheck'])
        self.assertTrue(any('network' in m.note for m in plan.methods_for('lint')))
        self.assertTrue(any('pip install -r requirements.txt -c constraints.txt' in note
                            for note in plan.notes))
        self.assertTrue(any('examples' in note for note in plan.notes))
        self.assertEqual(verification.required_kinds(OSRA, plan), ['build', 'test'])

    def test_a_package_outside_the_sources_makes_it_ament(self):
        repo = repo_with({
            'conf.py': 'extensions = []\n',
            'my_pkg/package.xml': PACKAGE_XML.format(name='my_pkg', build_type='ament_cmake'),
        })
        self.assertEqual(verification.plan(repo, OSRA).kind, verification.AMENT)

    def test_docs_directory_without_a_makefile(self):
        repo = repo_with({'docs/conf.py': 'html_theme = "alabaster"\n', 'docs/index.rst': 'T\n'})
        plan = verification.plan(repo, OSRA)
        self.assertEqual(plan.kind, verification.SPHINX)
        self.assertEqual(commands(plan, 'build'), ['python3 -m sphinx -b html docs build/html'])
        # No test command exists, so only the build is required.
        self.assertEqual(verification.required_kinds(OSRA, plan), ['build'])

    def test_makefile_next_to_the_docs(self):
        repo = repo_with({'docs/conf.py': 'extensions = []\n',
                          'docs/Makefile': 'html:\n\tsphinx-build -b html . _build\n'})
        self.assertEqual(commands(verification.plan(repo, OSRA), 'build'), ['make -C docs html'])

    def test_make_targets(self):
        self.assertEqual(verification.make_targets(DOCS_MAKEFILE),
                         ['help', 'multiversion', '%', 'lint', 'test', 'test-tools',
                          'spellcheck', 'linkcheck', 'serve'])


class CodeWithoutPackages(unittest.TestCase):

    def test_python_with_unittest_has_no_build_step(self):
        repo = repo_with({
            'gate/tests/__init__.py': '',
            'gate/tests/test_a.py': 'import unittest\n',
            'gate/tests/sub/__init__.py': '',
            'gate/tests/sub/test_b.py': 'import unittest\n',
            'tools/tests/test_c.py': 'import unittest\n',
        })
        plan = verification.plan(repo, DCO)
        self.assertEqual(plan.kind, verification.PYTHON)
        self.assertEqual(commands(plan, 'build'), [])
        self.assertEqual(commands(plan, 'test'),
                         ['python3 -m unittest discover -s gate/tests -t gate',
                          'python3 -m unittest discover -s tools/tests'])
        self.assertEqual(plan.needs, [])
        self.assertEqual(verification.required_kinds(DCO, plan), ['test'])

    def test_unittest_roots(self):
        roots = verification.unittest_roots(
            {'pkg/__init__.py', 'pkg/tests/__init__.py'},
            ['pkg/tests/test_a.py', 'pkg/tests/plain/test_b.py', 'test_root.py'])
        # discover from the root walks the packages pkg and pkg/tests, and stops at plain/,
        # which is not a package.
        self.assertEqual(roots, [('.', '.'), ('pkg/tests/plain', 'pkg/tests/plain')])
        self.assertEqual(verification.unittest_roots({'a/tests/__init__.py'},
                                                     ['a/tests/test_a.py', 'b/test_b.py']),
                         [('b', 'b'), ('a/tests', 'a')])

    def test_python_with_pytest(self):
        repo = repo_with({'pyproject.toml': '[tool.pytest.ini_options]\n',
                          'tests/test_a.py': 'def test_a():\n    pass\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual(commands(plan, 'test'), ['python3 -m pytest'])
        self.assertEqual(plan.needs, ['pytest'])

    def test_python_project_without_tests_keeps_the_profile_rule(self):
        repo = repo_with({'setup.py': 'from setuptools import setup\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual(plan.kind, verification.PYTHON)
        self.assertEqual(plan.methods, [])
        self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'])

    def test_cmake(self):
        repo = repo_with({'CMakeLists.txt': 'project(x)\nadd_executable(x x.c)\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual(plan.kind, verification.CMAKE)
        self.assertEqual(commands(plan, 'test'), [])
        self.assertEqual(verification.required_kinds(DCO, plan), ['build'])
        write(repo, {'test/CMakeLists.txt': 'add_test(NAME t COMMAND t)\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual(commands(plan, 'test'), ['ctest --test-dir build --output-on-failure'])
        self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'])

    def test_unknown_keeps_the_profile_rule(self):
        repo = repo_with({'notes.txt': 'x\n', 'build/generated.py': 'ignored output\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual(plan.kind, verification.UNKNOWN)
        self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'])


class Declaration(unittest.TestCase):

    def setUp(self):
        self.repo = repo_with({'notes.txt': 'x\n', 'run_tests.sh': 'exit 0\n'})
        helpers.git(self.repo, 'checkout', '-q', '-b', 'feature')
        self.declaration = Path(self.repo, verification.DECLARATION)

    def declare(self, data, tracked=True):
        self.declaration.write_text(data if isinstance(data, str) else json.dumps(data))
        if tracked:
            helpers.git(self.repo, 'add', verification.DECLARATION)
            helpers.git(self.repo, 'commit', '-q', '-s', '-m', 'declare the verification')

    def test_an_untracked_declaration_is_ignored(self):
        self.declare({'verification': {'build': None, 'test': None}}, tracked=False)
        plan = verification.plan(self.repo, DCO)
        self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'])
        self.assertTrue(any('not tracked' in note for note in plan.notes))
        self.assertEqual(verification.declared_commands(self.repo), {})

    def test_declared_commands_and_kinds_that_do_not_apply(self):
        self.declare({'verification': {'build': None, 'test': ['sh run_tests.sh'],
                                       'lint': 'cd docs && make lint'}})
        plan = verification.plan(self.repo, DCO)
        self.assertEqual(plan.not_applicable, ['build'])
        self.assertEqual([(m.kind, m.argv, m.source) for m in plan.methods],
                         [('test', ['sh', 'run_tests.sh'], 'declared'),
                          ('lint', ['bash', '-c', 'cd docs && make lint'], 'declared')])
        self.assertEqual(verification.required_kinds(DCO, plan), ['test'])

    def test_a_declared_command_is_evidence_for_the_push(self):
        self.declare({'verification': {'build': None, 'test': ['sh run_tests.sh']}})
        blocked = guard.guard('git push', DCO, IDS, cwd=self.repo)
        self.assertEqual(blocked.gate, 'G2')
        self.assertIn('no successful test evidence', blocked.reason)
        self.assertIn('ros2-gate run -- sh run_tests.sh', blocked.reason)
        declared = verification.declared_commands(self.repo)
        self.assertEqual(evidence.run_and_record(['sh', 'run_tests.sh'], self.repo, declared), 0)
        self.assertEqual(evidence.read_entries(self.repo)[-1]['kinds'], ['test'])
        self.assertTrue(guard.guard('git push', DCO, IDS, cwd=self.repo).allowed)

    def test_a_repository_may_declare_that_nothing_applies(self):
        self.declare({'verification': {'build': [], 'test': None}})
        self.assertEqual(verification.required_kinds(DCO, verification.plan(self.repo, DCO)), [])
        self.assertTrue(guard.guard('git push', DCO, IDS, cwd=self.repo).allowed)

    def test_a_declaration_replaces_the_detected_command(self):
        write(self.repo, {'tests/test_a.py': 'import unittest\n'})
        self.declare({'verification': {'test': ['./ci/run.sh']}})
        plan = verification.plan(self.repo, DCO)
        self.assertEqual(plan.kind, verification.PYTHON)
        self.assertEqual(commands(plan, 'test'), ['./ci/run.sh'])

    def test_broken_declarations_are_ignored_with_a_note(self):
        for text in ('{not json', '[]', '{"verification": []}'):
            self.declare(text)
            plan = verification.plan(self.repo, DCO)
            self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'], text)
            self.assertTrue(any('ignored' in note for note in plan.notes), text)


class CiHints(unittest.TestCase):

    def test_run_lines_of_a_workflow(self):
        repo = repo_with({'.github/workflows/ci.yml': WORKFLOW, 'notes.txt': 'x\n'})
        plan = verification.plan(repo, DCO)
        self.assertEqual([(c['command'], c['kinds']) for c in plan.ci], [
            ('make test', ['test']),
            ('make check-dictionaries || (echo "run: make sort-dictionaries")', ['lint']),
            ('python3 -m pytest test/', ['test']),
        ])
        # Hints are for the reader; they never become commands or relax G2.
        self.assertEqual(plan.methods, [])
        self.assertEqual(verification.required_kinds(DCO, plan), ['build', 'test'])


class PushGate(unittest.TestCase):

    def test_a_python_repository_needs_test_evidence_only(self):
        repo = repo_with({'tests/test_ok.py': ('import unittest\n\n\n'
                                               'class T(unittest.TestCase):\n'
                                               '    def test_ok(self):\n'
                                               '        self.assertTrue(True)\n'),
                          '.gitignore': '__pycache__/\n'})
        helpers.git(repo, 'checkout', '-q', '-b', 'feature')
        helpers.commit(repo, 'work', signoff=True)
        blocked = guard.guard('git push -u origin feature', OSRA, IDS, cwd=repo)
        self.assertEqual(blocked.gate, 'G2')
        self.assertIn('no successful test evidence', blocked.reason)
        self.assertNotIn('build', blocked.reason.split(';')[0])
        self.assertIn('ros2-gate verify-plan', blocked.reason)
        self.assertIn('ros2-gate run -- python3 -m unittest discover -s tests', blocked.reason)
        code = evidence.run_and_record(
            [sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], repo)
        self.assertEqual(code, 0)
        self.assertTrue(guard.guard('git push -u origin feature', OSRA, IDS, cwd=repo).allowed)

    def test_an_unknown_repository_is_told_to_declare(self):
        repo = repo_with({'notes.txt': 'x\n'})
        blocked = guard.guard('git push', OSRA, IDS, cwd=repo)
        self.assertIn('no successful build and test evidence', blocked.reason)
        self.assertIn(verification.DECLARATION, blocked.reason)

    def test_reading_the_ledger_does_not_touch_the_repository(self):
        repo = repo_with({'notes.txt': 'x\n'})
        exclude = Path(repo, '.git', 'info', 'exclude')
        before = exclude.read_text() if exclude.exists() else ''
        self.assertEqual(evidence.read_entries(repo), [])
        guard.guard('git push', OSRA, IDS, cwd=repo)
        self.assertEqual(exclude.read_text() if exclude.exists() else '', before)
        self.assertFalse(Path(repo, evidence.LEDGER_DIR).exists())


class Cli(unittest.TestCase):

    def run_gate(self, repo, *args):
        env = dict(os.environ)
        env.pop('ROS2_GATE_PROFILE', None)
        return subprocess.run([sys.executable, str(helpers.GATE_DIR / 'ros2-gate'), '--cwd', repo]
                              + list(args), capture_output=True, text=True, env=env,
                              cwd=tempfile.gettempdir())

    def test_verify_plan(self):
        repo = repo_with({'tests/test_a.py': 'import unittest\n'})
        proc = self.run_gate(repo, '--json', 'verify-plan', '--no-containers')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data['kind'], 'python')
        self.assertEqual(data['profile_requires'], ['build', 'test'])
        self.assertEqual((data['required'], data['missing']), (['test'], ['test']))
        self.assertEqual((data['environment'], data['environment_ready']), ('host', True))
        self.assertEqual(data['commands'][0]['argv'],
                         ['python3', '-m', 'unittest', 'discover', '-s', 'tests'])
        # Run from outside the repository, so the command names it.
        self.assertIn(f'--cwd {repo} run -- python3 -m unittest', data['commands'][0]['run'])
        proc = self.run_gate(repo, 'verify-plan', '--no-containers')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('G2 requires: test', proc.stdout)
        self.assertIn('evidence for the current tree: test missing', proc.stdout)
        proc = self.run_gate(repo, 'verify-plan', '--no-containers', '--environment', 'nowhere')
        self.assertEqual(proc.returncode, 2)
        self.assertIn('found: host', proc.stderr)

    def test_run_records_a_declared_command(self):
        repo = repo_with({'run_tests.sh': 'exit 0\n', verification.DECLARATION: json.dumps(
            {'verification': {'build': None, 'test': ['sh run_tests.sh']}})})
        proc = self.run_gate(repo, 'run', '--', 'sh', 'run_tests.sh')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(evidence.read_entries(repo)[-1]['kinds'], ['test'])


if __name__ == '__main__':
    unittest.main()
