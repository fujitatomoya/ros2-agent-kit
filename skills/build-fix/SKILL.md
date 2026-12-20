---
name: build-fix
description: >
  Diagnose and fix a failing colcon build in a ROS 2 workspace: find the first real error in
  the colcon log, tell a CMake configure failure from a compile, link, rosidl, or ament_python
  failure, apply the smallest fix in package.xml, CMakeLists.txt, setup.py, or the source, and
  rebuild as recorded evidence. Use whenever colcon build fails, the user pastes a build,
  CMake, find_package, undefined reference, or linker error from a ROS 2 package, or asks why
  a package does not build or cannot be found.
---

# Build fix

Check the environment before reading the error, because half of all build failures are a wrong or mixed environment:

```bash
echo "$ROS_DISTRO"; printenv AMENT_PREFIX_PATH | tr ':' '\n'
```

One distribution only may appear there.
Build in a shell that sourced the underlay (`/opt/ros/<distro>/setup.bash`) and not this workspace's own `install/setup.bash`.

## 1. Reproduce on one package

```bash
colcon build --packages-select <pkg> --event-handlers console_direct+
colcon build --packages-up-to <pkg>          # when a dependency in the workspace is not built yet
less log/latest_build/<pkg>/stdout_stderr.log
```

Fix the first error in the log, not the last; later errors are usually its consequences.
A package that the colcon summary lists under `had stderr output` printed warnings; the one to fix is listed under `failed`.

## 2. Classify by stage

| Stage | Typical message | Usual cause |
| --- | --- | --- |
| Configure | `Could not find a package configuration file provided by "foo"` | The dependency is not installed, not declared, or not built yet |
| Compile | `fatal error: foo/bar.hpp: No such file or directory` | `find_package` or the target link is missing, or the header moved in this distribution |
| Link | `undefined reference to ...` | The target is not linked, a source file is not in the target, or a symbol is not exported |
| Interfaces | `rosidl` errors, a generated header is missing | Naming rules, missing generator dependencies, or a missing typesupport link |
| Python | The module or the executable is not found after a clean build | `setup.py` entries, the `resource/<pkg>` marker, or `setup.cfg` |
| Resource | `c++: fatal error: Killed signal terminated program cc1plus` | Out of memory, not a code error |

## 3. Fix the cause

Configure:

- Declare the dependency in `package.xml` and call `find_package(foo REQUIRED)`; both are needed.
- Install what is declared: `rosdep install --from-paths src --ignore-src -y`.
  This installs system packages, so show it and let the human run or confirm it.
- A dependency that lives in the workspace must be built first; use `--packages-up-to`.

Compile and link:

- Link the exported target: `target_link_libraries(<target> PUBLIC foo::foo)`, or `${foo_TARGETS}` for an interface package.
  `ament_target_dependencies` is deprecated on recent distributions and still common on Humble; follow the package, see `cmake-style`.
- Message headers are snake case with `.hpp`: `my_msgs/msg/my_message.hpp` for `MyMessage.msg`.
- When a header or an API is missing, read the installed header under `/opt/ros/$ROS_DISTRO/include/` before guessing; the API may differ in this distribution.
- A component library needs `rclcpp_components_register_node` and the `RCLCPP_COMPONENTS_REGISTER_NODE` macro in the source.

Interfaces:

- File names are CamelCase, field names are snake case, and constants are upper case.
- `package.xml` needs `rosidl_default_generators` as `<buildtool_depend>`, `rosidl_default_runtime` as `<exec_depend>`, and `<member_of_group>rosidl_interface_packages</member_of_group>`.
- A target that uses interfaces generated in the same package links the result of `rosidl_get_typesupport_target`.

Python:

- `setup.py` installs `package.xml` and the `resource/<pkg>` marker through `data_files`, and every executable is a `console_scripts` entry point.
- Launch and configuration files reach `install/` only when `data_files` lists them.
- A setuptools deprecation warning on stderr is not the failure; keep looking.

Stale state, after a rename, a branch switch, or a change between `--symlink-install` and a plain install:

```bash
colcon build --packages-select <pkg> --cmake-clean-cache
```

If that is not enough, remove `build/<pkg>` and `install/<pkg>` for that package only.
Ask before removing the whole `build/`, `install/`, and `log/` of a workspace.

Out of memory: `colcon build --executor sequential --parallel-workers 1`, with `MAKEFLAGS=-j1` when one package alone runs out.

## 4. Rules

- Make the smallest change that fixes the cause, and do not refactor on the way.
- Do not silence the compiler: no removed `-Wall -Wextra -Wpedantic`, no blanket `-Wno-*`, no `COLCON_IGNORE`, and no disabled test to get a green build.
- Do not edit files under `/opt/ros` or `install/`; fix the source package.
- In a mainline repository the failure may be a real upstream bug; say so and use `issue-report` when it reproduces on a clean `rolling`.

## 5. Verify and report

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" run -- colcon build --packages-select <pkg>
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" run -- colcon build --packages-above <pkg>
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" run -- colcon test --packages-select <pkg>
```

Dependents break when a public header or an exported target changed, which is why `--packages-above` is rebuilt.
Report the error, its cause in one sentence, the change with file and line, and the evidence entries.
If the build still fails, say so and show the new first error; never report a build that was not run.
See `lint-and-test` for the test and linter step, and `workspace-and-packages` for the package layout.
