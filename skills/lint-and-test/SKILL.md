---
name: lint-and-test
description: >
  How to build, lint, and test ROS 2 packages the way the mainline expects, and how to record
  the result as evidence: finding the commands and the environment that can run them (host,
  container, or virtual environment) with ros2-gate verify-plan, colcon build and test with
  --packages-select, ament_lint_auto and ament_lint_common, running single linters, reading
  colcon test-result, coverage, and license headers. Use whenever the user asks to build,
  test, lint, or verify a ROS 2 package, before claiming that a build or test passed, when the
  push gate asks for evidence, or when a PR packet needs its verification block.
---

# Lint and test

A result may be reported only if it was run on the current tree.

## Find out how to verify here

Do not guess the commands or the environment, and do not ask the user for them before you have looked:

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" verify-plan
```

It prints the kind of repository, the evidence G2 requires for it, every environment that could run the commands, and the commands for the first ready one.
The environments are the host, a virtual environment in the repository, and the running docker or podman containers that have the repository or its workspace mounted.

- Run the printed `ros2-gate run -- ...` lines as they are.
  They record the result in the evidence ledger, where the PR packet and the G2 push gate read it.
- `--environment <name>` writes the commands for another environment of the list.
- A workspace that is already built belongs to the environment that built it.
  Do not build it from another one, even when colcon is installed there; the report says which one matches.
- When no environment is ready, tell the user what each one lacks, in the words of the report, and ask which to set up.
  Do not install packages or start a container on your own.
- When the kind is `unknown`, G2 keeps the full rule of the profile.
  Tell the user; naming the commands in a tracked `.ros2-gate.json` is their decision.
- A documentation tree such as `ros2/ros2_documentation` is verified with its own `make html` and `make test`, see `docs-style`.

For a colcon package the commands have this form:

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" run -- colcon build --packages-select <pkg> --symlink-install
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" run -- colcon test --packages-select <pkg> --return-code-on-test-failure
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" evidence
```

## Build

- Source the distribution first: `source /opt/ros/$ROS_DISTRO/setup.bash`; check `ros2 doctor` if anything looks off.
- Build only what changed plus dependents when needed: `--packages-select <pkg>` or `--packages-up-to <pkg>`, and `--packages-above <pkg>` for dependents.
- `--event-handlers console_direct+` shows compiler output live; `--cmake-args -DCMAKE_BUILD_TYPE=Debug` for debugging.
- Warnings are errors in review: fix `-Wall -Wextra -Wpedantic` output.
- Core repositories are built against `rolling` from source with `vcs import` of `ros2.repos`; a change in `rcl` means rebuilding `rclcpp` and above.

## Test

```bash
colcon test --packages-select <pkg> --event-handlers console_direct+
colcon test-result --verbose
```

- `colcon test` exits with 0 even when a test fails.
  Record it with `--return-code-on-test-failure`, as above, or the ledger holds a pass that is none.
- `colcon test` runs the linters too, through `ament_lint_auto`, so a clean `colcon test` is lint evidence as well.
- Run one test: `--ctest-args -R <name>` for gtest, `--pytest-args -k <name>` for pytest.
- `launch_testing` integration tests live under `test/` and are registered with `add_launch_test` or `pytest`.
- Flaky tests are a bug; do not loop until green.

## Lint

Every package lists `ament_lint_auto` and `ament_lint_common` as `<test_depend>` and has the `BUILD_TESTING` block in CMake, or `ament_flake8`, `ament_pep257`, and `ament_copyright` tests in an `ament_python` package, with `ament_xmllint` and `ament_mypy` tests added by the template from Kilted on.
To run one linter on changed files:

```bash
ament_uncrustify --reformat <files>
ament_cpplint <files>
ament_flake8 <files>
ament_pep257 <files>
ament_lint_cmake CMakeLists.txt
ament_xmllint package.xml
ament_copyright <paths>            # --add-missing "<holder>" apache2 adds the header
```

## Coverage

```bash
colcon build --packages-select <pkg> --cmake-args -DCMAKE_BUILD_TYPE=Debug -DCMAKE_CXX_FLAGS="--coverage" -DCMAKE_C_FLAGS="--coverage"
colcon test --packages-select <pkg>
colcon lcov-result --packages-select <pkg>    # colcon-lcov-result
```

Core packages aim for high line coverage on new code; add tests with the change, not after review asks.

## Reporting

Quote the evidence entries in the PR packet's "Verification performed" block.
If something was not run, say "not run"; the G7 gate flags claims without evidence.
