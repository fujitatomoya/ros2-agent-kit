#!/usr/bin/env python3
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

"""Check ``ros2-gate verify-plan`` on real checkouts of this machine (design section 12).

Each argument is ``<kind>=<path>``: the kind the gate should find, and a checkout to look at.

    python3 evals/verify_plan_check.py ament=<ws>/src/ros2/rclcpp sphinx=<dir>/ros2_documentation
    python3 evals/verify_plan_check.py --run sphinx=<dir>/ros2_documentation

Without ``--run`` nothing is written: a checkout passes when the gate finds the expected kind,
has a command for every kind of evidence G2 requires, and finds an environment that can run
them.

With ``--run`` the first command of every required kind is run through ``ros2-gate run``. That
builds and tests for real, takes as long as the build takes, and writes the evidence ledger
of the checkout. The checkout passes when every command succeeds and G2 has nothing missing
afterwards.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

GATE = Path(__file__).resolve().parent.parent / 'gate' / 'ros2-gate'


def verify_plan(path, environment=None):
    argv = [sys.executable, str(GATE), '--cwd', path, '--json', 'verify-plan']
    if environment:
        argv += ['--environment', environment]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f'verify-plan exited with {proc.returncode}')
    return json.loads(proc.stdout)


def check(expected, path, run, environment):
    """Print what was found and return the list of failures."""
    data = verify_plan(path, environment)
    failures = []
    print(f"== {path}")
    print(f"   kind: {data['kind']} ({data['reason']})")
    if data['kind'] != expected:
        failures.append(f"kind is {data['kind']}, expected {expected}")
    print(f"   G2 requires: {', '.join(data['required']) or 'nothing'}")
    first = {}
    for command in data['commands']:
        first.setdefault(command['kind'], command)
    for kind in data['required']:
        if kind in first:
            print(f"   {kind}: {first[kind]['run']}")
        else:
            failures.append(f'no {kind} command')
    state = 'ready' if data['environment_ready'] else 'not ready'
    print(f"   environment: {data['environment']} ({state})")
    if not data['environment_ready']:
        for env in data['environments']:
            for problem in env['problems']:
                print(f"     {env['name']}: {problem}")
        failures.append('no environment is ready')
    if run and not failures:
        for kind in data['required']:
            # The commands are written for the repository root, which path may lie below.
            argv = [sys.executable, str(GATE), '--cwd', data['repository'], 'run', '--']
            argv += first[kind]['argv']
            print(f'   running the {kind} command ...', flush=True)
            code = subprocess.run(argv, check=False).returncode
            if code != 0:
                failures.append(f'the {kind} command exited with {code}')
                break
        else:
            missing = verify_plan(path, environment)['missing']
            if missing:
                failures.append(f"G2 still misses {', '.join(missing)} evidence")
    for failure in failures:
        print(f'   FAIL: {failure}')
    if not failures:
        print('   PASS')
    return failures


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('targets', nargs='+', metavar='KIND=PATH',
                        help='ament, sphinx, cmake, or python, and a checkout of that kind')
    parser.add_argument('--run', action='store_true',
                        help='run the build and test commands and expect G2 to be satisfied')
    parser.add_argument('--environment', metavar='NAME',
                        help='use this environment instead of the first ready one')
    args = parser.parse_args()
    failed = 0
    for target in args.targets:
        expected, sep, path = target.partition('=')
        if not sep or not Path(path).expanduser().is_dir():
            parser.error(f'"{target}" is not <kind>=<path of a directory>')
        try:
            failed += bool(check(expected, str(Path(path).expanduser().resolve()), args.run,
                                 args.environment))
        except (RuntimeError, json.JSONDecodeError) as exc:
            print(f'== {path}\n   FAIL: {exc}')
            failed += 1
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
