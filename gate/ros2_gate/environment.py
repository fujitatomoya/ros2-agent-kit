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

"""Where the commands of a verification plan can run on this machine (design section 6.4).

``inspect()`` looks at three places: the host, a Python virtual environment in the repository
root, and every running docker or podman container that has the repository or its colcon
workspace mounted. For each it says whether the tools of the plan are there, and for a colcon
workspace that is already built, whether this is the environment that built it.

``compose()`` turns a command of the plan into the command line for one environment, ready to
go after ``ros2-gate run --``.

Nothing here writes. The container engine is asked only when it is local, and each container
that has the repository gets one read-only probe command.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .verification import AMENT, Method, Plan

ENGINES = ('docker', 'podman')
_ENGINE_HOST_VARIABLE = {'docker': 'DOCKER_HOST', 'podman': 'CONTAINER_HOST'}
_LOCAL_ENDPOINTS = ('unix://', 'npipe://', 'fd://')
_PROGRAMS = ('colcon', 'cmake', 'make')
_MODULES = ('sphinx', 'pytest')
_PYTHON_VERSION = 'import sys; print("%d.%d" % sys.version_info[:2])'
_PROBE = r'''
for tool in colcon cmake make; do echo "$tool=$(command -v $tool 2>/dev/null)"; done
echo "python=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
for module in sphinx pytest; do
  echo "$module=$(python3 -c "import $module" 2>/dev/null && echo yes)"
done
echo "ros=$(ls -d /opt/ros/*/setup.bash 2>/dev/null | tr '\n' ' ')"
'''


class System:
    """The machine as the inspection sees it. Tests replace it with canned answers."""

    def __init__(self) -> None:
        self.env: Dict[str, str] = dict(os.environ)

    def which(self, name: str) -> Optional[str]:
        return shutil.which(name)

    def run(self, argv: List[str], timeout: float = 10.0) -> Tuple[int, str]:
        """``(exit code, stdout)``; 127 when the program is missing, 124 on a timeout."""
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                                  check=False, stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            return 127, ''
        except subprocess.TimeoutExpired:
            return 124, ''
        except OSError:
            return 126, ''
        return proc.returncode, proc.stdout

    def python_version(self) -> str:
        code, out = self.run(['python3', '-c', _PYTHON_VERSION])
        return out.strip() if code == 0 else ''

    def can_import(self, module: str, python: str = 'python3') -> bool:
        return self.run([python, '-c', f'import {module}'])[0] == 0

    def ros_installations(self) -> List[str]:
        return sorted(p.parent.name for p in Path('/opt/ros').glob('*/setup.bash'))

    def is_file(self, path: str) -> bool:
        return Path(path).is_file()


@dataclass
class Environment:
    """One place where the commands of a plan may run."""

    name: str                       # host, venv <directory>, or container <name>
    type: str                       # host, venv, or container
    ready: bool = True
    facts: List[str] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    setup: List[str] = field(default_factory=list)    # scripts to source before the command
    engine: Optional[str] = None
    container: Optional[str] = None
    image: Optional[str] = None
    mounts: List[Tuple[str, str, bool]] = field(default_factory=list)  # source, target, writable

    def fail(self, problem: str) -> None:
        self.problems.append(problem)
        self.ready = False

    def inside(self, path: Path) -> Optional[str]:
        """The path of a host directory inside the container, when a mount covers it."""
        return map_path(self.mounts, path)[0]

    def to_dict(self) -> dict:
        d = {'name': self.name, 'type': self.type, 'ready': self.ready, 'facts': self.facts,
             'problems': self.problems, 'setup': self.setup}
        if self.container:
            d.update(engine=self.engine, container=self.container, image=self.image)
        return d


def map_path(mounts: List[Tuple[str, str, bool]], path: Path) -> Tuple[Optional[str], bool]:
    """``(path inside the container, writable)`` through the longest mount that covers it."""
    text = str(path)
    best: Optional[Tuple[str, str, bool]] = None
    for source, target, writable in mounts:
        root = source.rstrip('/') or '/'
        if text == root or text.startswith(root.rstrip('/') + '/'):
            if best is None or len(root) > len(best[0]):
                best = (root, target, writable)
    if best is None:
        return None, False
    rest = text[len(best[0]):].lstrip('/')
    return (best[1].rstrip('/') + '/' + rest if rest else best[1]), best[2]


def _judge_tools(env: Environment, p: Plan, facts: dict, python: str = 'python3') -> None:
    for tool in p.needs:
        if tool in _PROGRAMS:
            if facts.get(tool):
                env.facts.append(f'{tool} at {facts[tool]}')
            else:
                env.fail(f'{tool} is not installed')
        elif tool in _MODULES:
            if facts.get(tool):
                env.facts.append(f'{python} can import {tool}')
            else:
                env.fail(f'{python} cannot import {tool}')


def _judge_ros(env: Environment, p: Plan, facts: dict) -> None:
    """Is a ROS 2 installation there, and for a built workspace, is it the one that built it?"""
    python = facts.get('python') or ''
    if p.workspace_python and python:
        if f'python{python}' in p.workspace_python:
            env.facts.append(f'python {python} matches the built workspace')
        else:
            env.fail(f'python {python} here, but the workspace was built for '
                     f'{", ".join(p.workspace_python)}, so another environment built it')
    sourced = facts.get('sourced') or []
    installs = facts.get('ros') or []
    if p.workspace_built and p.workspace_underlays:
        for prefix in p.workspace_underlays:
            if prefix in sourced:
                env.facts.append(f'{prefix} is sourced')
            elif prefix in (facts.get('underlays') or []):
                env.setup.append(f'{prefix}/setup.bash')
                env.facts.append(f'the workspace builds on {prefix}')
            else:
                env.fail(f'the workspace was built on {prefix}, which is not here')
    elif p.workspace_built:
        env.facts.append('the built workspace holds the dependencies')
    elif sourced:
        env.facts.append(f'ROS 2 is sourced ({sourced[0]})')
    elif installs:
        wanted = facts.get('ros_distro') or ''
        pick = wanted if wanted in installs else ('rolling' if 'rolling' in installs
                                                  else installs[-1])
        env.setup.append(f'/opt/ros/{pick}/setup.bash')
        others = [name for name in installs if name != pick]
        env.facts.append(f'ROS 2 {pick} under /opt/ros'
                         + (f' (also {", ".join(others)})' if others else ''))
    else:
        env.fail('no ROS 2 installation: nothing is sourced and /opt/ros has none')


def _host(p: Plan, system: System) -> Environment:
    env = Environment('host', 'host')
    facts: dict = {tool: system.which(tool) or '' for tool in p.needs if tool in _PROGRAMS}
    facts.update({module: system.can_import(module) for module in p.needs if module in _MODULES})
    _judge_tools(env, p, facts)
    if not p.needs:
        env.facts.append('the commands need no tool that has to be looked for')
    if p.kind == AMENT:
        prefixes = (system.env.get('AMENT_PREFIX_PATH', '') + os.pathsep
                    + system.env.get('COLCON_PREFIX_PATH', '')).split(os.pathsep)
        facts.update(python=system.python_version(), ros=system.ros_installations(),
                     ros_distro=system.env.get('ROS_DISTRO', ''),
                     sourced=[prefix for prefix in prefixes if prefix],
                     underlays=[prefix for prefix in p.workspace_underlays
                                if system.is_file(f'{prefix}/setup.bash')])
        _judge_ros(env, p, facts)
    return env


def _venvs(p: Plan, system: System) -> List[Environment]:
    """Virtual environments in the repository root, when the plan needs a Python module."""
    modules = [tool for tool in p.needs if tool in _MODULES]
    if not modules:
        return []
    active = system.env.get('VIRTUAL_ENV', '')
    found: List[Environment] = []
    try:
        candidates = sorted(d for d in p.top.iterdir() if (d / 'pyvenv.cfg').is_file())
    except OSError:
        return []
    for directory in candidates:
        if active and Path(active) == directory:
            continue   # the host entry already describes it
        python = f'{directory.name}/bin/python3'
        env = Environment(f'venv {directory.name}', 'venv',
                          setup=[f'{directory.name}/bin/activate'])
        facts: dict = {tool: system.which(tool) or '' for tool in p.needs if tool in _PROGRAMS}
        facts.update({module: system.can_import(module, str(directory / 'bin' / 'python3'))
                      for module in modules})
        _judge_tools(env, p, facts, python)
        found.append(env)
    return found


def _is_local(engine: str, system: System) -> bool:
    """The gate makes no network calls, so a container engine on another host is not asked."""
    endpoint = system.env.get(_ENGINE_HOST_VARIABLE[engine], '')
    if not endpoint and engine == 'docker':
        code, out = system.run(['docker', 'context', 'inspect', '--format',
                                '{{.Endpoints.docker.Host}}'])
        endpoint = out.strip() if code == 0 else ''
    return not endpoint or endpoint.startswith(_LOCAL_ENDPOINTS)


def _probe(p: Plan, system: System, engine: str, name: str) -> Optional[dict]:
    script = _PROBE + ''.join(
        f'[ -f {shlex.quote(prefix + "/setup.bash")} ] && echo underlay={shlex.quote(prefix)}\n'
        for prefix in p.workspace_underlays) + 'true\n'
    code, out = system.run([engine, 'exec', name, 'sh', '-c', script])
    if code != 0:
        return None
    facts: dict = {'underlays': []}
    for line in out.split('\n'):
        key, sep, value = line.partition('=')
        if not sep:
            continue
        value = value.strip()
        if key == 'underlay':
            facts['underlays'].append(value)
        elif key == 'ros':
            facts['ros'] = sorted(Path(item).parent.name for item in value.split())
        else:
            facts[key] = value
    return facts


def _container(p: Plan, system: System, engine: str, info: dict) -> Optional[Environment]:
    name = str(info.get('Name', '')).lstrip('/')
    config = info.get('Config') or {}
    mounts = [(m['Source'], m['Destination'], bool(m.get('RW', True)))
              for m in info.get('Mounts') or [] if m.get('Source') and m.get('Destination')]
    env = Environment(f'container {name}', 'container', engine=engine, container=name,
                      image=config.get('Image'), mounts=mounts)
    rundir = p.workspace or p.top
    distro = next((item.split('=', 1)[1] for item in config.get('Env') or []
                   if item.startswith('ROS_DISTRO=')), '')
    inside, writable = map_path(mounts, rundir)
    if inside is None:
        if p.kind == AMENT and distro:
            # A ROS container that could do the work if it had the sources.
            env.fail(f'ROS 2 {distro} image, but {rundir} is not mounted in it')
            return env
        return None
    env.facts.append(f'{rundir} is mounted at {inside}')
    if not writable:
        env.fail('the mount is read-only')
    facts = _probe(p, system, engine, name)
    if facts is None:
        env.fail('a probe command could not run in it')
        return env
    _judge_tools(env, p, facts)
    if p.kind == AMENT:
        facts['ros_distro'] = distro
        _judge_ros(env, p, facts)
    return env


def _containers(p: Plan, system: System) -> Tuple[List[Environment], List[str]]:
    found: List[Environment] = []
    notes: List[str] = []
    for engine in ENGINES:
        if not system.which(engine):
            continue
        if not _is_local(engine, system):
            notes.append(f'{engine} points at another host, so its containers are not inspected')
            continue
        code, out = system.run([engine, 'ps', '--format', '{{.Names}}'])
        if code != 0:
            notes.append(f'`{engine} ps` failed, so its containers are not inspected')
            continue
        names = out.split()
        if not names:
            continue
        code, out = system.run([engine, 'inspect'] + names)
        try:
            infos = json.loads(out) if code == 0 else []
        except json.JSONDecodeError:
            infos = []
        for info in infos if isinstance(infos, list) else []:
            env = _container(p, system, engine, info) if isinstance(info, dict) else None
            if env is not None:
                found.append(env)
    return found, notes


def inspect(p: Plan, system: Optional[System] = None,
            containers: bool = True) -> Tuple[List[Environment], List[str]]:
    """``(environments, notes)``; ready environments first, and among them the host first."""
    system = system or System()
    envs = [_host(p, system)] + _venvs(p, system)
    notes: List[str] = []
    if containers:
        found, notes = _containers(p, system)
        envs += found
    return sorted(envs, key=lambda env: not env.ready), notes


def choose(envs: List[Environment], name: Optional[str] = None) -> Optional[Environment]:
    """The environment called ``name``, or the first ready one."""
    if name:
        wanted = name.strip().lower()
        for env in envs:
            if wanted in (env.name.lower(), env.name.split(' ', 1)[-1].lower()):
                return env
        return None
    return next((env for env in envs if env.ready), None)


def compose(env: Optional[Environment], method: Method, p: Plan) -> List[str]:
    """The command line of ``method`` in ``env``, to run from the repository root."""
    rundir = p.rundir(method)
    inner = method.argv[2] if method.argv[:2] == ['bash', '-c'] and len(method.argv) == 3 \
        else shlex.join(method.argv)
    steps = [f'source {shlex.quote(script)}' for script in (env.setup if env else [])]
    if env is not None and env.type == 'container':
        workdir = env.inside(rundir) or str(rundir)
        prefix = [env.engine or 'docker', 'exec', '-w', workdir, env.container or '']
        return prefix + (['bash', '-c', ' && '.join(steps + [inner])] if steps
                         else list(method.argv))
    if rundir != p.top:
        steps.insert(0, f'cd {shlex.quote(str(rundir))}')
    return ['bash', '-c', ' && '.join(steps + [inner])] if steps else list(method.argv)
