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
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (puts the gate on sys.path)
from ros2_gate import environment
from ros2_gate.verification import AMENT, PYTHON, SPHINX, Method, Plan

WORKSPACE = Path('/home/dev/ws')
TOP = WORKSPACE / 'src' / 'ros2' / 'rclcpp'
SELECT = ['--packages-select', 'rclcpp']


def ament_plan(built=True, python=('python3.14',), underlays=()):
    return Plan(top=TOP, kind=AMENT, needs=['colcon'],
                workspace=WORKSPACE if built else TOP, workspace_built=built,
                workspace_python=list(python) if built else [],
                workspace_underlays=list(underlays) if built else [],
                methods=[Method('build', ['colcon', 'build'] + SELECT, in_workspace=True),
                         Method('test', ['colcon', 'test'] + SELECT, in_workspace=True)])


def container(name, image='img', mounts=(), env=(), probe=None):
    """A running container: its ``inspect`` record and the lines its probe prints."""
    info = {'Name': '/' + name, 'Config': {'Image': image, 'Env': list(env)},
            'Mounts': [{'Type': 'bind', 'Source': s, 'Destination': d, 'RW': rw}
                       for s, d, rw in mounts]}
    return info, probe


class FakeSystem(environment.System):

    def __init__(self, tools=('colcon', 'make', 'cmake', 'docker'), env=None, python='3.12',
                 ros=(), imports=(), files=(), containers=(), endpoint='unix:///run/docker.sock'):
        self.env = dict(env or {})
        self.tools = set(tools)
        self.python = python
        self.ros = list(ros)
        self.imports = set(imports)      # (python, module)
        self.files = set(files)
        self.containers = {info['Name'].lstrip('/'): (info, probe) for info, probe in containers}
        self.endpoint = endpoint
        self.calls = []

    def which(self, name):
        return f'/usr/bin/{name}' if name in self.tools else None

    def run(self, argv, timeout=10.0):
        self.calls.append(argv)
        if argv[:3] == ['docker', 'context', 'inspect']:
            return 0, self.endpoint + '\n'
        if argv[:2] == ['docker', 'ps']:
            return 0, '\n'.join(self.containers) + '\n'
        if argv[:2] == ['docker', 'inspect']:
            return 0, json.dumps([self.containers[name][0] for name in argv[2:]])
        if argv[:2] == ['docker', 'exec']:
            probe = self.containers[argv[2]][1]
            return (0, probe) if probe is not None else (1, '')
        return 127, ''

    def python_version(self):
        return self.python

    def can_import(self, module, python='python3'):
        return (python, module) in self.imports

    def ros_installations(self):
        return self.ros

    def is_file(self, path):
        return path in self.files


MOUNT = [(str(WORKSPACE.parent), '/root', True)]
SOURCE_BUILD = ('colcon=/usr/bin/colcon\ncmake=\nmake=/usr/bin/make\npython=3.14\nsphinx=\n'
                'pytest=\nros=\n')
JAZZY = ('colcon=/usr/bin/colcon\ncmake=\nmake=\npython=3.12\nsphinx=\npytest=yes\n'
         'ros=/opt/ros/jazzy/setup.bash \n')


class BuiltWorkspace(unittest.TestCase):

    def test_the_environment_that_built_the_workspace_is_chosen(self):
        system = FakeSystem(python='3.12', containers=[
            container('jazzy', 'ros:jazzy', MOUNT, ['ROS_DISTRO=jazzy'], JAZZY),
            container('source', 'ubuntu26_ros2', MOUNT, [], SOURCE_BUILD),
            container('elsewhere', 'ros:humble', [('/data', '/data', True)],
                      ['ROS_DISTRO=humble']),
            container('database', 'postgres', [('/data', '/data', True)]),
            container('broken', 'img', MOUNT, [], None),
        ])
        plan = ament_plan()
        envs, notes = environment.inspect(plan, system)
        self.assertEqual(notes, [])
        self.assertEqual([(e.name, e.ready) for e in envs],
                         [('container source', True), ('host', False),
                          ('container jazzy', False), ('container elsewhere', False),
                          ('container broken', False)])
        by_name = {e.name: e for e in envs}
        source = by_name['container source']
        self.assertIn('python 3.14 matches the built workspace', source.facts)
        self.assertIn('/home/dev/ws is mounted at /root/ws', source.facts)
        self.assertTrue(any('built for python3.14' in p for p in by_name['host'].problems))
        self.assertTrue(any('built for python3.14' in p
                            for p in by_name['container jazzy'].problems))
        self.assertTrue(any('not mounted' in p for p in by_name['container elsewhere'].problems))
        self.assertTrue(any('probe' in p for p in by_name['container broken'].problems))
        # Only containers that hold the workspace are probed.
        probed = sorted(c[2] for c in system.calls if c[:2] == ['docker', 'exec'])
        self.assertEqual(probed, ['broken', 'jazzy', 'source'])

        chosen = environment.choose(envs)
        self.assertEqual(chosen.name, 'container source')
        self.assertEqual(
            environment.compose(chosen, plan.methods[0], plan),
            ['docker', 'exec', '-w', '/root/ws', 'source', 'colcon', 'build'] + SELECT)
        self.assertEqual(environment.choose(envs, 'jazzy').name, 'container jazzy')
        self.assertEqual(environment.choose(envs, 'Host').name, 'host')
        self.assertIsNone(environment.choose(envs, 'nowhere'))
        self.assertEqual(chosen.to_dict()['image'], 'ubuntu26_ros2')

    def test_host_built_the_workspace(self):
        plan = ament_plan(python=('python3.12',))
        envs, _ = environment.inspect(plan, FakeSystem(python='3.12', tools=('colcon',)))
        self.assertEqual([(e.name, e.ready, e.setup) for e in envs], [('host', True, [])])
        self.assertIn('the built workspace holds the dependencies', envs[0].facts)
        # colcon runs at the workspace root, which is above the repository.
        self.assertEqual(environment.compose(envs[0], plan.methods[1], plan),
                         ['bash', '-c', 'cd /home/dev/ws && colcon test --packages-select rclcpp'])

    def test_overlay_needs_the_underlay_it_was_built_on(self):
        plan = ament_plan(python=('python3.12',), underlays=('/opt/ros/jazzy',))
        with_underlay = container('jazzy', 'ros:jazzy', MOUNT, ['ROS_DISTRO=jazzy'],
                                  JAZZY + 'underlay=/opt/ros/jazzy\n')
        without = container('bare', 'ubuntu', MOUNT, [], SOURCE_BUILD.replace('3.14', '3.12'))
        system = FakeSystem(python='3.12', files=['/opt/ros/jazzy/setup.bash'],
                            containers=[with_underlay, without])
        envs, _ = environment.inspect(plan, system)
        by_name = {e.name: e for e in envs}
        self.assertEqual(by_name['host'].setup, ['/opt/ros/jazzy/setup.bash'])
        self.assertEqual(
            environment.compose(by_name['host'], plan.methods[0], plan),
            ['bash', '-c', 'cd /home/dev/ws && source /opt/ros/jazzy/setup.bash && '
                           'colcon build --packages-select rclcpp'])
        self.assertEqual(
            environment.compose(by_name['container jazzy'], plan.methods[0], plan),
            ['docker', 'exec', '-w', '/root/ws', 'jazzy', 'bash', '-c',
             'source /opt/ros/jazzy/setup.bash && colcon build --packages-select rclcpp'])
        self.assertFalse(by_name['container bare'].ready)
        self.assertTrue(any('built on /opt/ros/jazzy' in p
                            for p in by_name['container bare'].problems))
        # Already sourced in this shell: nothing to source again.
        sourced = FakeSystem(python='3.12', env={'AMENT_PREFIX_PATH': '/x:/opt/ros/jazzy'})
        host = environment.inspect(plan, sourced, containers=False)[0][0]
        self.assertEqual((host.ready, host.setup), (True, []))


class FreshCheckout(unittest.TestCase):

    def test_installation_under_opt_ros_is_sourced(self):
        plan = ament_plan(built=False)
        system = FakeSystem(ros=['humble', 'jazzy', 'rolling'], tools=('colcon',))
        host = environment.inspect(plan, system)[0][0]
        self.assertTrue(host.ready)
        self.assertEqual(host.setup, ['/opt/ros/rolling/setup.bash'])
        self.assertEqual(environment.compose(host, plan.methods[0], plan),
                         ['bash', '-c', 'source /opt/ros/rolling/setup.bash && '
                                        'colcon build --packages-select rclcpp'])
        system.env['ROS_DISTRO'] = 'jazzy'
        self.assertEqual(environment.inspect(plan, system)[0][0].setup,
                         ['/opt/ros/jazzy/setup.bash'])

    def test_sourced_shell_needs_nothing(self):
        plan = ament_plan(built=False)
        system = FakeSystem(env={'AMENT_PREFIX_PATH': '/opt/ros/rolling'}, tools=('colcon',))
        host = environment.inspect(plan, system)[0][0]
        self.assertEqual((host.ready, host.setup), (True, []))
        self.assertEqual(environment.compose(host, plan.methods[0], plan),
                         ['colcon', 'build'] + SELECT)

    def test_nothing_to_build_with(self):
        plan = ament_plan(built=False)
        host = environment.inspect(plan, FakeSystem(tools=()))[0][0]
        self.assertFalse(host.ready)
        self.assertEqual(len(host.problems), 2)
        self.assertIn('colcon is not installed', host.problems)
        # With no ready environment the caller composes for the host as it is.
        self.assertIsNone(environment.choose([host]))
        self.assertEqual(environment.compose(None, plan.methods[0], plan),
                         ['colcon', 'build'] + SELECT)

    def test_ros_container_with_the_repository(self):
        plan = ament_plan(built=False)
        mount = [(str(TOP), '/ws/src/rclcpp', True)]
        system = FakeSystem(tools=('docker',), containers=[
            container('jazzy', 'ros:jazzy', mount, ['ROS_DISTRO=jazzy'], JAZZY),
            container('readonly', 'ros:jazzy', [(str(TOP), '/src', False)],
                      ['ROS_DISTRO=jazzy'], JAZZY)])
        envs, _ = environment.inspect(plan, system)
        self.assertEqual([(e.name, e.ready) for e in envs],
                         [('container jazzy', True), ('host', False),
                          ('container readonly', False)])
        self.assertEqual(environment.compose(envs[0], plan.methods[0], plan),
                         ['docker', 'exec', '-w', '/ws/src/rclcpp', 'jazzy', 'bash', '-c',
                          'source /opt/ros/jazzy/setup.bash && '
                          'colcon build --packages-select rclcpp'])
        self.assertIn('the mount is read-only', envs[2].problems)


class ContainerEngine(unittest.TestCase):

    def test_remote_engine_is_not_asked(self):
        plan = ament_plan()
        for system in (FakeSystem(env={'DOCKER_HOST': 'tcp://build-host:2376'}),
                       FakeSystem(endpoint='ssh://build-host')):
            envs, notes = environment.inspect(plan, system)
            self.assertEqual([e.name for e in envs], ['host'])
            self.assertEqual(notes, ['docker points at another host, so its containers are not '
                                     'inspected'])
            self.assertFalse(any(c[:2] in (['docker', 'ps'], ['docker', 'exec'])
                                 for c in system.calls))

    def test_no_engine_and_no_containers_flag(self):
        plan = ament_plan()
        system = FakeSystem(tools=('colcon',))
        self.assertEqual(len(environment.inspect(plan, system)[0]), 1)
        self.assertEqual(system.calls, [])
        system = FakeSystem(containers=[container('c', 'img', MOUNT, [], SOURCE_BUILD)])
        self.assertEqual(len(environment.inspect(plan, system, containers=False)[0]), 1)
        self.assertEqual(system.calls, [])

    def test_map_path_takes_the_longest_mount(self):
        mounts = [('/home/dev', '/host', False), ('/home/dev/ws', '/ws', True),
                  ('/', '/all', True)]
        self.assertEqual(environment.map_path(mounts, Path('/home/dev/ws/src/a')),
                         ('/ws/src/a', True))
        self.assertEqual(environment.map_path(mounts, Path('/home/dev/ws')), ('/ws', True))
        self.assertEqual(environment.map_path(mounts, Path('/home/dev/wsx')),
                         ('/host/wsx', False))
        self.assertEqual(environment.map_path(mounts[:2], Path('/srv/x')), (None, False))


class OtherKinds(unittest.TestCase):

    def test_documentation_uses_the_virtual_environment_of_the_repository(self):
        top = Path(tempfile.mkdtemp(prefix='ros2gate-docs-'))
        for name in ('ros2doc', 'empty'):
            (top / name / 'bin').mkdir(parents=True)
            (top / name / 'pyvenv.cfg').write_text('home = /usr/bin\n')
        plan = Plan(top=top, kind=SPHINX, needs=['sphinx', 'make'],
                    methods=[Method('build', ['make', 'html'])])
        system = FakeSystem(tools=('make',),
                            imports=[(str(top / 'ros2doc' / 'bin' / 'python3'), 'sphinx')])
        envs, _ = environment.inspect(plan, system)
        self.assertEqual([(e.name, e.ready) for e in envs],
                         [('venv ros2doc', True), ('host', False), ('venv empty', False)])
        self.assertIn('ros2doc/bin/python3 can import sphinx', envs[0].facts)
        self.assertIn('python3 cannot import sphinx', envs[1].problems)
        self.assertEqual(environment.compose(envs[0], plan.methods[0], plan),
                         ['bash', '-c', 'source ros2doc/bin/activate && make html'])
        # An activated environment is the host's python3, so it is not listed twice.
        active = FakeSystem(tools=('make',), env={'VIRTUAL_ENV': str(top / 'ros2doc')},
                            imports=[('python3', 'sphinx')])
        envs, _ = environment.inspect(plan, active)
        self.assertEqual([(e.name, e.ready) for e in envs],
                         [('host', True), ('venv empty', False)])
        self.assertEqual(environment.compose(envs[0], plan.methods[0], plan), ['make', 'html'])

    def test_a_container_with_the_documentation_tools(self):
        top = Path('/home/dev/docs')
        plan = Plan(top=top, kind=SPHINX, needs=['sphinx', 'make'],
                    methods=[Method('build', ['make', 'html'])])
        probe = 'colcon=\ncmake=\nmake=/usr/bin/make\npython=3.12\nsphinx=yes\npytest=\nros=\n'
        system = FakeSystem(tools=('docker',), containers=[
            container('docs', 'ros2_documentation', [(str(top), '/tmp/doc_repository', True)],
                      [], probe),
            container('ros', 'ros:jazzy', [('/data', '/data', True)], ['ROS_DISTRO=jazzy'])])
        envs, _ = environment.inspect(plan, system)
        # A ROS container without the repository is of no use to a documentation tree.
        self.assertEqual([(e.name, e.ready) for e in envs],
                         [('container docs', True), ('host', False)])
        self.assertEqual(environment.compose(envs[0], plan.methods[0], plan),
                         ['docker', 'exec', '-w', '/tmp/doc_repository', 'docs', 'make', 'html'])

    def test_python_tests_need_nothing_to_be_found(self):
        plan = Plan(top=Path('/home/dev/kit'), kind=PYTHON,
                    methods=[Method('test', ['python3', '-m', 'unittest', 'discover', '-s', 't'])])
        envs, _ = environment.inspect(plan, FakeSystem(tools=()))
        self.assertEqual([(e.name, e.ready) for e in envs], [('host', True)])
        self.assertEqual(environment.compose(envs[0], plan.methods[0], plan),
                         plan.methods[0].argv)

    def test_a_shell_command_is_not_quoted_twice(self):
        plan = ament_plan(built=False)
        method = Method('build', ['bash', '-c', 'cmake -S . -B build && cmake --build build'])
        host = environment.Environment('host', 'host', setup=['/opt/x/setup.bash'])
        self.assertEqual(environment.compose(host, method, plan),
                         ['bash', '-c', 'source /opt/x/setup.bash && cmake -S . -B build && '
                                        'cmake --build build'])


if __name__ == '__main__':
    unittest.main()
