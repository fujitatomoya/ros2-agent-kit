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

"""G10: what a branch changes for a user, and the pages that mention it."""

import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers

from ros2_gate import docs, evidence, guard, profile as profile_mod

OSRA = helpers.load_profile('osra-ros2')
APP = helpers.load_profile('app')
IDS = helpers.identities()

HEADER = '''\
#ifndef PKG__NODE_HPP_
#define PKG__NODE_HPP_

namespace pkg
{

/// A node.
class Talker
{
public:
  void old_name();
  int get_depth() const;
};

}  // namespace pkg

#endif  // PKG__NODE_HPP_
'''


def write(repo: str, rel: str, text: str) -> None:
    path = Path(repo, rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def save(repo: str, message: str = 'work') -> None:
    helpers.git(repo, 'add', '-A')
    helpers.git(repo, 'commit', '-q', '-s', '-m', message)


def code_repo(files: dict, remote: str = 'git@github.com:ros2/rclcpp.git') -> str:
    """A repository with ``files`` on ``rolling`` and a topic branch checked out."""
    repo = helpers.new_repo(remote=remote)
    for rel, text in dict({'README.md': 'A package.\n'}, **files).items():
        write(repo, rel, text)
    save(repo, 'base')
    helpers.git(repo, 'checkout', '-q', '-b', 'feature')
    return repo


def docs_repo(files: dict, remote: str = 'git@github.com:ros2/ros2_documentation.git') -> str:
    repo = helpers.new_repo(remote=remote)
    for rel, text in files.items():
        write(repo, rel, text)
    save(repo, 'pages')
    return repo


def surfaces(found: docs.Impact) -> list:
    return [(s.kind, s.name, s.change) for s in found.surfaces]


def names(found: docs.Impact) -> dict:
    return {n.text: n.change for n in found.names}


class Surfaces(unittest.TestCase):

    def test_a_changed_public_header_and_its_names(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        write(repo, 'pkg/include/pkg/node.hpp',
              HEADER.replace('void old_name();', 'void new_name();'))
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertEqual(surfaces(found),
                         [(docs.HEADER, 'pkg/include/pkg/node.hpp', docs.CHANGED)])
        self.assertEqual(names(found), {'old_name': docs.REMOVED, 'new_name': docs.ADDED})
        self.assertEqual([n.text for n in found.names if n.searched], ['old_name'])
        self.assertEqual(found.summary(), '1 public header')
        self.assertEqual(found.base_label, 'rolling')

    def test_uncommitted_and_untracked_changes_count(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        write(repo, 'pkg/include/pkg/node.hpp', HEADER.replace('int get_depth() const;', ''))
        write(repo, 'pkg/include/pkg/extra.hpp', 'struct Extra {};\n')
        found = docs.impact(repo, OSRA)
        self.assertEqual(surfaces(found),
                         [(docs.HEADER, 'pkg/include/pkg/extra.hpp', docs.ADDED),
                          (docs.HEADER, 'pkg/include/pkg/node.hpp', docs.CHANGED)])
        self.assertEqual(names(found), {'get_depth': docs.REMOVED, 'Extra': docs.ADDED})

    def test_a_comment_in_a_header_is_no_change_for_a_user(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        write(repo, 'pkg/include/pkg/node.hpp', HEADER.replace('/// A node.', '/// The node.'))
        save(repo)
        self.assertEqual(docs.impact(repo, OSRA).surfaces, [])

    def test_private_headers_tests_and_sources_are_not_surfaces(self):
        repo = code_repo({'pkg/src/node.cpp': 'void f() {}\n'})
        write(repo, 'pkg/include/pkg/detail/impl.hpp', 'struct Impl {};\n')
        write(repo, 'pkg/test/test_node.cpp', 'declare_parameter("only_in_a_test", 1);\n')
        write(repo, 'pkg/src/node.cpp', 'void f() { int a = 1; }\n')
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertEqual(found.surfaces, [])
        self.assertEqual(found.names, [])

    def test_a_renamed_header_leaves_under_its_old_path(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        helpers.git(repo, 'mv', 'pkg/include/pkg/node.hpp', 'pkg/include/pkg/talker.hpp')
        save(repo)
        self.assertEqual(surfaces(docs.impact(repo, OSRA)),
                         [(docs.HEADER, 'pkg/include/pkg/node.hpp', docs.REMOVED),
                          (docs.HEADER, 'pkg/include/pkg/talker.hpp', docs.ADDED)])

    def test_an_interface_is_named_by_its_package(self):
        repo = code_repo({'my_msgs/package.xml': '<package><name>my_msgs</name></package>\n',
                          'my_msgs/msg/Status.msg': 'int32 code\n'})
        write(repo, 'my_msgs/msg/Status.msg', 'int32 code\nstring text\n')
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertEqual(surfaces(found),
                         [(docs.INTERFACE, 'my_msgs/msg/Status.msg', docs.CHANGED)])
        self.assertEqual(names(found), {'my_msgs/msg/Status': docs.CHANGED})

    def test_a_command_and_its_options(self):
        verb = ("def add_arguments(self, parser):\n"
                "    parser.add_argument('--once', action='store_true')\n"
                "    parser.add_argument(\n"
                "        '-r', '--rate', type=float)\n")
        repo = code_repo({'ros2topic/ros2topic/verb/echo.py': verb,
                          'ros2topic/ros2topic/verb/__init__.py': ''})
        write(repo, 'ros2topic/ros2topic/verb/echo.py',
              verb.replace("'--once', action='store_true'", "'--count', type=int"))
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertEqual(surfaces(found),
                         [(docs.COMMAND, 'ros2 topic echo', docs.CHANGED),
                          (docs.OPTION, '--count', docs.ADDED),
                          (docs.OPTION, '--once', docs.REMOVED)])
        self.assertEqual(found.summary(), '1 command, 2 command-line options')

    def test_parameters_environment_variables_and_launch_arguments(self):
        source = ('node->declare_parameter("use_fast", true);\n'
                  'node->declare_parameter<int>("depth", 10);\n'
                  'const char * name = "RCUTILS_LOGGING_USE_STDOUT";\n')
        launch = ("from launch.actions import DeclareLaunchArgument\n"
                  "arg = DeclareLaunchArgument('speed', default_value='1')\n")
        repo = code_repo({'pkg/src/node.cpp': source, 'pkg/launch/demo.launch.py': launch})
        write(repo, 'pkg/src/node.cpp', 'node->declare_parameter<int>("depth", 5);\n')
        write(repo, 'pkg/launch/demo.launch.py', launch.replace("'speed'", "'velocity'"))
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertEqual(surfaces(found), [
            (docs.PARAMETER, 'depth', docs.CHANGED),
            (docs.PARAMETER, 'use_fast', docs.REMOVED),
            (docs.ENVIRONMENT, 'RCUTILS_LOGGING_USE_STDOUT', docs.REMOVED),
            (docs.LAUNCH_FILE, 'pkg/launch/demo.launch.py', docs.CHANGED),
            (docs.LAUNCH_ARGUMENT, 'speed', docs.REMOVED),
            (docs.LAUNCH_ARGUMENT, 'velocity', docs.ADDED)])
        self.assertEqual(names(found)['demo.launch.py'], docs.CHANGED)

    def test_public_python_names(self):
        module = ('def get_things():\n    def helper(x):\n        pass\n\n\n'
                  'def _private():\n    pass\n\n\n'
                  'class Reader:\n    def read_all(self, n):\n        pass\n')
        repo = code_repo({'pkg/pkg/api.py': module})
        write(repo, 'pkg/pkg/api.py', module.replace('get_things', 'list_things')
              .replace('_private', '_hidden').replace('helper', 'nested')
              .replace('read_all', 'read_some'))
        save(repo)
        self.assertEqual(surfaces(docs.impact(repo, OSRA)),
                         [(docs.PYTHON_API, 'get_things', docs.REMOVED),
                          (docs.PYTHON_API, 'list_things', docs.ADDED),
                          (docs.PYTHON_API, 'read_all', docs.REMOVED),
                          (docs.PYTHON_API, 'read_some', docs.ADDED)])

    def test_a_new_deprecation(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        write(repo, 'pkg/include/pkg/node.hpp',
              HEADER.replace('  void old_name();',
                             '  [[deprecated("use count")]]\n  void old_name();'))
        save(repo)
        found = docs.impact(repo, OSRA)
        self.assertIn((docs.DEPRECATION, 'pkg/include/pkg/node.hpp:11', docs.ADDED),
                      surfaces(found))
        self.assertEqual(found.summary(), '1 public header, 1 deprecation')

    def test_changed_pages_are_listed_and_drafts_are_not(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER, 'CHANGELOG.rst': 'log\n'})
        write(repo, 'README.md', 'A package with more words.\n')
        write(repo, 'CHANGELOG.rst', 'log\nmore\n')
        write(repo, 'PR_BODY.md', '## Description\n')
        write(repo, 'docs/guide.rst', 'Guide\n=====\n')
        found = docs.impact(repo, OSRA)
        self.assertEqual(found.documents, ['README.md', 'docs/guide.rst'])
        self.assertEqual(found.surfaces, [])


class Base(unittest.TestCase):

    def test_a_backport_is_compared_with_its_distribution(self):
        repo = helpers.new_repo(remote='git@github.com:ros2/rclcpp.git')
        write(repo, 'pkg/include/pkg/node.hpp', HEADER)
        save(repo, 'base')
        helpers.git(repo, 'checkout', '-q', '-b', 'jazzy')
        write(repo, 'pkg/include/pkg/node.hpp', HEADER.replace('int get_depth() const;', ''))
        save(repo, 'jazzy differs from rolling')
        helpers.git(repo, 'checkout', '-q', '-b', 'backport')
        write(repo, 'pkg/include/pkg/node.hpp',
              HEADER.replace('int get_depth() const;', '').replace('void old_name();', ''))
        save(repo, 'the backport')
        found = docs.impact(repo, OSRA)
        self.assertEqual(found.base_label, 'jazzy')
        self.assertEqual(found.base_branch, 'jazzy')
        self.assertEqual(names(found), {'old_name': docs.REMOVED})

    def test_a_given_base(self):
        repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        write(repo, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        save(repo, 'one')
        write(repo, 'pkg/include/pkg/node.hpp',
              HEADER.replace('void old_name();', '').replace('int get_depth() const;', ''))
        save(repo, 'two')
        self.assertEqual(names(docs.impact(repo, OSRA, base='HEAD~1')), {'get_depth': docs.REMOVED})
        with self.assertRaises(ValueError):
            docs.impact(repo, OSRA, base='no-such-branch')


class Search(unittest.TestCase):

    def setUp(self):
        self.repo = code_repo({
            'pkg/include/pkg/node.hpp': HEADER,
            'pkg/src/node.cpp': 'node->declare_parameter("rate", 10);\n',
            'README.md': 'Usage\n\nCall `old_name()` first.\nThe rate is high.\n',
            'pkg/doc/params.rst': 'Parameters\n\n``rate``\n  How often.\n',
            'CHANGELOG.rst': 'Added old_name.\n'})
        write(self.repo, 'pkg/include/pkg/node.hpp',
              HEADER.replace('void old_name();', 'void new_name();'))
        write(self.repo, 'pkg/src/node.cpp', 'node->declare_parameter("period", 10);\n')
        save(self.repo)
        self.found = docs.impact(self.repo, OSRA)
        self.wanted = docs.official(OSRA, self.repo)

    def test_the_rule_of_the_profile(self):
        self.assertEqual(docs.mode(OSRA), 'advise')
        self.assertEqual(self.wanted.repository, 'github.com/ros2/ros2_documentation')
        self.assertEqual(self.wanted.slug, 'ros2/ros2_documentation')
        self.assertEqual(self.wanted.branch, 'rolling')
        self.assertEqual(docs.mode(APP), 'advise')
        self.assertIsNone(docs.official(APP, self.repo))
        self.assertEqual(docs.mode(profile_mod.Profile('old', {'rules': {}})), 'off')

    def test_pages_of_the_repository(self):
        result = docs.search_repository(self.found)
        self.assertEqual(result['common'], {})
        pages = {p['path']: p for p in result['pages']}
        # The changelog records the past, and "the rate is high" is prose, not the parameter.
        self.assertEqual(set(pages), {'README.md', 'pkg/doc/params.rst'})
        self.assertEqual(pages['README.md']['names'], {'old_name': [3]})
        self.assertEqual(pages['pkg/doc/params.rst']['names'], {'rate': [3]})
        self.assertFalse(pages['README.md']['changed'])
        write(self.repo, 'README.md', 'Usage\n\nCall `old_name()` first, or do not.\n')
        again = docs.search_repository(docs.impact(self.repo, OSRA))
        self.assertTrue({p['path']: p for p in again['pages']}['README.md']['changed'])

    def test_a_plain_word_is_a_hit_only_where_a_page_writes_it_as_code(self):
        pattern = docs._matcher(docs.Name('execute', docs.PYTHON_API, docs.CHANGED, 'a.py'))[1]
        for text in ('then call execute() once', 'action.execute', 'goal->execute', '``execute``'):
            self.assertIsNotNone(pattern.search(text), text)
        for text in ('we execute (in this order) two steps', 'execute it', 'executes()'):
            self.assertIsNone(pattern.search(text), text)

    def test_pages_of_the_official_documentation(self):
        checkout = docs_repo({
            'source/Tutorials/Talker.rst': 'Talker\n======\n\nCall ``old_name()`` first.\n',
            'source/Concepts/About.rst': 'Nothing here.\n',
            'source/Releases/Release-Jazzy.rst': 'Jazzy added old_name.\n',
            'source/Releases/Release-Next.rst': '.. _upcoming-release:\n\nNext\n====\n',
            'source/_static/app.js': 'function old_name() {}\n',
            'README.md': 'old_name is not a page of the site\n'})
        # Work in progress in the checkout is not what upstream publishes.
        write(checkout, 'source/Concepts/About.rst', 'Now old_name is here.\n')
        result = docs.search_official(self.found, self.wanted, Path(checkout))
        self.assertEqual(result['ref'], 'rolling')
        self.assertEqual(result['repository'], 'ros2/ros2_documentation')
        self.assertEqual(result['pages'],
                         [{'path': 'source/Tutorials/Talker.rst', 'names': {'old_name': [4]}}])
        self.assertEqual(result['release_notes'], ['source/Releases/Release-Next.rst'])
        self.assertEqual(len(result['commit']), len(helpers.git(
            checkout, 'rev-parse', '--short', 'HEAD').strip()))
        with self.assertRaises(ValueError):
            docs.search_official(self.found, self.wanted, Path(checkout), ref='origin/none')

    def test_a_backport_is_searched_in_the_pages_of_its_distribution(self):
        checkout = docs_repo({'source/Talker.rst': 'Nothing.\n',
                              'source/Releases/Next.rst': '.. _upcoming-release:\n'})
        helpers.git(checkout, 'checkout', '-q', '-b', 'jazzy')
        write(checkout, 'source/Talker.rst', 'Call ``old_name()``.\n')
        save(checkout, 'jazzy pages')
        helpers.git(checkout, 'checkout', '-q', 'rolling')
        self.found.base_branch = 'jazzy'
        result = docs.search_official(self.found, self.wanted, Path(checkout))
        self.assertEqual(result['ref'], 'jazzy')
        self.assertEqual([p['path'] for p in result['pages']], ['source/Talker.rst'])
        # The release notes of the next distribution are no place for a backport.
        self.assertEqual(result['release_notes'], [])
        self.found.base_branch = 'humble'
        with self.assertRaises(ValueError):
            docs.search_official(self.found, self.wanted, Path(checkout))

    def test_a_name_on_many_pages_points_at_none(self):
        pages = {f'source/Page{i}.rst': 'Call ``old_name()``.\n' for i in range(26)}
        result = docs.search_official(self.found, self.wanted, Path(docs_repo(pages)))
        self.assertEqual(result['pages'], [])
        self.assertEqual(result['common'], {'old_name': 26})

    def test_an_interface_is_found_in_every_spelling(self):
        repo = code_repo({'my_msgs/package.xml': '<package><name>my_msgs</name></package>\n',
                          'my_msgs/msg/Status.msg': 'int32 code\n',
                          'README.md': 'my_msgs/msg/Status\nmy_msgs::msg::Status\n'
                                       'from my_msgs.msg import Other, Status\n'
                                       'my_msgs/msg/StatusArray\n'})
        write(repo, 'my_msgs/msg/Status.msg', 'int64 code\n')
        result = docs.search_repository(docs.impact(repo, OSRA))
        self.assertEqual(result['pages'][0]['names'], {'my_msgs/msg/Status': [1, 2, 3]})


class Checkout(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(docs.ENV_CHECKOUT, None)
        self.workspace = tempfile.mkdtemp(prefix='ros2gate-ws-')
        self.repo = str(Path(self.workspace, 'src', 'rclcpp'))
        Path(self.repo).mkdir(parents=True)
        helpers.git(self.repo, 'init', '-q', '-b', 'rolling')
        helpers.git(self.repo, 'remote', 'add', 'origin', 'git@github.com:ros2/rclcpp.git')
        self.wanted = docs.official(OSRA, self.repo)
        self.checkout = docs_repo({'source/index.rst': 'x\n'})

    def test_not_found(self):
        path, why = docs.find_checkout(Path(self.repo), self.wanted)
        self.assertIsNone(path)
        self.assertIn('--docs', why)
        self.assertIn(docs.ENV_CHECKOUT, why)

    def test_given_on_the_command_line_or_in_the_environment(self):
        path, how = docs.find_checkout(Path(self.repo), self.wanted, self.checkout)
        self.assertEqual((path, how), (Path(self.checkout).resolve(), '--docs'))
        os.environ[docs.ENV_CHECKOUT] = self.checkout
        path, how = docs.find_checkout(Path(self.repo), self.wanted)
        self.assertEqual((path, how), (Path(self.checkout).resolve(), '$ROS2_GATE_DOCS'))

    def test_a_fork_is_a_checkout_and_another_repository_is_not(self):
        fork = docs_repo({'source/index.rst': 'x\n'},
                         remote='https://github.com/jane/ros2_documentation.git')
        self.assertEqual(docs.find_checkout(Path(self.repo), self.wanted, fork)[0],
                         Path(fork).resolve())
        other = docs_repo({'source/index.rst': 'x\n'}, remote='git@github.com:ros2/rcl.git')
        for bad in (other, tempfile.mkdtemp(prefix='ros2gate-'), '/no/such/directory'):
            with self.assertRaises(ValueError):
                docs.find_checkout(Path(self.repo), self.wanted, bad)

    def test_found_in_the_workspace(self):
        for place in (Path(self.workspace, 'ros2_documentation'),
                      Path(self.workspace, 'src', 'ros2_documentation')):
            place.mkdir()
            helpers.git(str(place), 'init', '-q', '-b', 'rolling')
            helpers.git(str(place), 'remote', 'add', 'origin',
                        'https://github.com/ros2/ros2_documentation')
            path, how = docs.find_checkout(Path(self.repo), self.wanted)
            self.assertEqual(path, place)
            self.assertIn('next to', how)

    def test_the_documentation_repository_has_no_other_official_one(self):
        self.assertIsNone(docs.official(OSRA, self.checkout))


class Ledger(unittest.TestCase):

    def setUp(self):
        self.repo = code_repo({'pkg/include/pkg/node.hpp': HEADER,
                               'README.md': 'Call `old_name()`.\n'})
        write(self.repo, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        save(self.repo)

    def test_a_search_is_recorded_for_the_tree_it_was_made_on(self):
        found = docs.impact(self.repo, OSRA)
        searched = {'repository': 'ros2/ros2_documentation', 'ref': 'origin/rolling',
                    'commit': 'abc1234', 'pages': [{}, {}]}
        self.assertFalse(docs.is_recorded(self.repo))
        docs.record(found, docs.search_repository(found), searched, ['ros2-gate', 'docs-impact'])
        self.assertTrue(docs.is_recorded(self.repo))
        entry = evidence.read_entries(self.repo)[-1]
        self.assertEqual(entry['kinds'], [docs.KIND])
        self.assertEqual(entry['summary'],
                         '1 page of this repository and 2 pages of ros2/ros2_documentation at '
                         'origin/rolling (abc1234) mention the changed names')
        self.assertIn(entry['summary'], evidence.format_entry(entry))
        # A search does not stand for a build or a test.
        self.assertEqual(set(evidence.successful_kinds(self.repo)), {docs.KIND})
        write(self.repo, 'pkg/include/pkg/node.hpp', HEADER.replace('class Talker', 'class T'))
        self.assertFalse(docs.is_recorded(self.repo))

    def test_complete_means_every_place_the_profile_names(self):
        wanted = docs.official(OSRA, self.repo)
        self.assertFalse(docs.is_complete(wanted, None))
        self.assertTrue(docs.is_complete(wanted, {'pages': []}))
        self.assertTrue(docs.is_complete(None, None))


class Notice(unittest.TestCase):

    def setUp(self):
        self.repo = code_repo({'pkg/include/pkg/node.hpp': HEADER, 'pkg/src/a.cpp': '\n'})

    def change_header(self):
        write(self.repo, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        save(self.repo)

    def test_nothing_to_say_without_a_change_for_a_user(self):
        write(self.repo, 'pkg/src/a.cpp', 'int a;\n')
        save(self.repo)
        self.assertIsNone(docs.notice(OSRA, self.repo))

    def test_a_note_until_the_search_is_recorded(self):
        self.change_header()
        note = docs.notice(OSRA, self.repo)
        self.assertIn('1 public header', note.fact)
        self.assertIn('no documentation search is recorded', note.fact)
        self.assertIn('docs-impact', note.todo)
        self.assertIn('github.com/ros2/ros2_documentation', note.todo)
        self.assertIn('docs-sync', note.todo)
        self.assertTrue(note.text.startswith(note.fact))
        self.assertNotIn('ros2_documentation', docs.notice(APP, self.repo).todo)
        found = docs.impact(self.repo, OSRA)
        docs.record(found, docs.search_repository(found), None, ['ros2-gate', 'docs-impact'])
        self.assertIsNone(docs.notice(OSRA, self.repo))

    def test_a_profile_without_the_rule_and_a_plain_directory_are_silent(self):
        self.change_header()
        data = copy.deepcopy(OSRA.data)
        del data['rules']['documentation']
        self.assertIsNone(docs.notice(profile_mod.Profile('old', data), self.repo))
        self.assertIsNone(docs.notice(OSRA, tempfile.mkdtemp(prefix='ros2gate-')))
        self.assertIsNone(docs.notice(None, self.repo))


class GuardAdvice(unittest.TestCase):

    def setUp(self):
        self.repo = code_repo({'pkg/include/pkg/node.hpp': HEADER})
        helpers.git(self.repo, 'branch', 'origin/rolling', 'rolling')
        write(self.repo, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        save(self.repo)

    def record_checks(self):
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)

    def test_the_note_never_changes_a_decision(self):
        # G2 still blocks the push, and says nothing about the documentation yet.
        blocked = guard.guard('git push', OSRA, IDS, cwd=self.repo)
        self.assertEqual((blocked.decision, blocked.gate), (guard.BLOCK, 'G2'))
        self.assertIsNone(blocked.advice)
        self.record_checks()
        allowed = guard.guard('git push -u origin feature', OSRA, IDS, cwd=self.repo)
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.gate, 'G10')
        self.assertIn('1 public header', allowed.advice)
        self.assertEqual(allowed.to_dict()['advice_gate'], 'G10')
        self.assertTrue(guard.guard('git push --dry-run', OSRA, IDS, cwd=self.repo).advice is None)

    def test_the_human_reads_the_finding_when_asked_to_confirm_the_pull_request(self):
        asked = guard.guard('gh pr create --fill', OSRA, IDS, cwd=self.repo)
        self.assertEqual((asked.decision, asked.gate), (guard.ASK, 'G3'))
        self.assertIn('also, G10 (advisory): this branch changes what users', asked.reason)
        self.assertEqual(asked.advice_gate, 'G10')
        self.assertIn('docs-impact', asked.advice)
        # Other gh commands are not the moment for it.
        self.assertIsNone(guard.guard('gh pr edit 5 --title x', OSRA, IDS, cwd=self.repo).advice)
        self.assertIsNone(guard.guard('gh pr view 5', OSRA, IDS, cwd=self.repo).advice)

    def test_a_command_line_keeps_the_note_of_one_of_its_commands(self):
        self.record_checks()
        both = guard.guard('git push -u origin feature && gh pr create --fill', OSRA, IDS,
                           cwd=self.repo)
        self.assertEqual((both.decision, both.gate, both.advice_gate),
                         (guard.ASK, 'G3', 'G10'))
        allowed = guard.guard('git push && gh pr create --fill', APP, IDS, cwd=self.repo)
        self.assertTrue(allowed.allowed)
        self.assertEqual(allowed.gate, 'G10')

    def test_no_note_once_the_search_is_recorded(self):
        self.record_checks()
        found = docs.impact(self.repo, OSRA)
        docs.record(found, docs.search_repository(found), {'repository': 'r', 'ref': 'x',
                                                           'commit': 'c', 'pages': []},
                    ['ros2-gate', 'docs-impact'])
        allowed = guard.guard('git push', OSRA, IDS, cwd=self.repo)
        self.assertTrue(allowed.allowed)
        self.assertIsNone(allowed.advice)
        self.assertIsNone(allowed.gate)
        asked = guard.guard('gh pr create --fill', OSRA, IDS, cwd=self.repo)
        self.assertNotIn('G10', asked.reason)


class Cli(unittest.TestCase):

    def setUp(self):
        self.repo = code_repo({'pkg/include/pkg/node.hpp': HEADER,
                               'README.md': 'Call `old_name()`.\n'})
        write(self.repo, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        save(self.repo)
        self.checkout = docs_repo({'source/Talker.rst': 'Call ``old_name()``.\n',
                                   'source/Releases/Next.rst': '.. _upcoming-release:\n'})

    def run_gate(self, repo, *args):
        env = dict(os.environ)
        for name in ('ROS2_GATE_PROFILE', docs.ENV_CHECKOUT):
            env.pop(name, None)
        return subprocess.run([sys.executable, str(helpers.GATE_DIR / 'ros2-gate'), '--cwd', repo]
                              + list(args), capture_output=True, text=True, env=env,
                              cwd=tempfile.gettempdir())

    def test_the_report_and_the_ledger(self):
        proc = self.run_gate(self.repo, 'docs-impact', '--docs', self.checkout)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for text in ('public header: pkg/include/pkg/node.hpp (changed)',
                     'names searched, removed: old_name',
                     'README.md: old_name (line 1)',
                     'official documentation, ros2/ros2_documentation at rolling',
                     'source/Talker.rst: old_name (line 1)',
                     'release notes of the next distribution: source/Releases/Next.rst',
                     'recorded in the evidence ledger for the current tree',
                     'next: read each page at the lines given against the diff'):
            self.assertIn(text, proc.stdout)
        shown = self.run_gate(self.repo, 'evidence')
        self.assertIn('ros2-gate docs-impact --docs', shown.stdout)
        self.assertIn('1 page of this repository and 1 page of ros2/ros2_documentation',
                      shown.stdout)
        self.assertIsNone(docs.notice(OSRA, self.repo))

    def test_nothing_is_recorded_while_the_official_documentation_is_not_searched(self):
        proc = self.run_gate(self.repo, '--json', 'docs-impact')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data['official']['searched'])
        self.assertIn('--docs', data['official']['note'])
        self.assertEqual([p['path'] for p in data['in_repository']['pages']], ['README.md'])
        self.assertFalse(data['recorded'])
        self.assertEqual(evidence.read_entries(self.repo), [])
        text = self.run_gate(self.repo, 'docs-impact').stdout
        self.assertIn('not recorded: the official documentation was not searched', text)

    def test_no_record_and_a_profile_without_official_documentation(self):
        proc = self.run_gate(self.repo, '--json', 'docs-impact', '--no-record', '--docs',
                             self.checkout)
        self.assertFalse(json.loads(proc.stdout)['recorded'])
        self.assertEqual(evidence.read_entries(self.repo), [])
        own = code_repo({'pkg/include/pkg/node.hpp': HEADER},
                        remote='git@github.com:jane/my_robot.git')
        write(own, 'pkg/include/pkg/node.hpp', HEADER.replace('void old_name();', ''))
        data = json.loads(self.run_gate(own, '--json', 'docs-impact').stdout)
        self.assertEqual(data['profile'], 'app')
        self.assertIsNone(data['official'])
        self.assertTrue(data['recorded'])
        self.assertIn('next: no page has to be read for a name',
                      self.run_gate(own, 'docs-impact', '--no-record').stdout)

    def test_a_branch_without_a_change_for_a_user(self):
        plain = code_repo({'pkg/src/a.cpp': '\n'})
        write(plain, 'pkg/src/a.cpp', 'int a;\n')
        proc = self.run_gate(plain, 'docs-impact')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn('no user-facing change found on this branch', proc.stdout)
        self.assertEqual(evidence.read_entries(plain), [])

    def test_a_wrong_checkout_is_an_error_of_use(self):
        proc = self.run_gate(self.repo, 'docs-impact', '--docs', '/no/such/directory')
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertIn('not a git checkout of ros2/ros2_documentation', proc.stderr)

    def test_guard_prints_the_note(self):
        proc = self.run_gate(self.repo, 'guard', '--', 'gh', 'pr', 'create', '--fill')
        self.assertIn('ask (G3)', proc.stdout)
        self.assertIn('note (G10, advisory): this branch changes what users', proc.stdout)


if __name__ == '__main__':
    unittest.main()
