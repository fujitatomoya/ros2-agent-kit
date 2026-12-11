---
name: code-tour
description: >
  Give a guided, read-only tour of a ROS 2 package, repository, or workspace: the packages and
  their dependency order, what each one builds, the nodes with their topics, services, actions,
  and parameters, the launch files, and one path traced end to end, as ordered stops with file
  and line. Use whenever the user is new to a ROS 2 codebase, asks how a package or a core
  repository such as rclcpp, rcl, or rmw is organized, where something is implemented, how the
  code works, or where to start reading before a change.
---

# Code tour

Everything here is read-only.
Describe the checkout in front of you, not what you remember of upstream; core code differs between distributions.

## 1. Name what is being toured

```bash
git remote get-url origin; git branch --show-current; git rev-parse --short HEAD
echo "$ROS_DISTRO"
colcon list --topological-order        # name, path, and build type of every package
colcon graph --dot                     # dependency edges, when the layout is not obvious
```

Ask what the user wants out of the tour: use the package, change it, or debug it.
That decides the depth and the path traced in step 4.

## 2. Read each package in this order

| File | What it tells you |
| --- | --- |
| `package.xml` | Purpose, maintainers, build type, and dependencies split by build, exec, and test |
| `CMakeLists.txt` or `setup.py` | Libraries and executables, registered components, generated interfaces, entry points |
| `include/<pkg>/` | The public API; everything else is private |
| `src/` or `<pkg>/` | The implementation |
| `msg/`, `srv/`, `action/` | The interfaces the package defines |
| `launch/`, `config/`, `params/` | How the nodes are started and configured |
| `test/` | The intended behavior, and the quickest usage examples |
| `README.md`, `docs/`, `QUALITY_DECLARATION.md` | The stated design and the quality level |

## 3. Find the ROS interface in the source

```bash
grep -rnE 'create_(publisher|subscription|service|client|wall_timer|timer)|declare_parameter' src include
grep -rnE 'rclcpp_action::create_(server|client)|ActionServer|ActionClient' .
grep -rnE 'rclcpp_components_register_node|RCLCPP_COMPONENTS_REGISTER_NODE|console_scripts' .
```

List each node with its publishers, subscriptions, services, actions, and parameters, with the name, the type, and the QoS when it is set explicitly.
When the workspace is built and the user wants the live view, use `introspection`; do not start nodes or a robot without asking.

## 4. Trace one path end to end

Pick the path that matches the user's goal, for example a message from the subscription to the callback, a service request to its response, or a parameter from the launch file to its use.
Follow it call by call and stop at the package boundary, naming what is on the other side.
For the core stack the layers are:

| Layer | Repositories | Role |
| --- | --- | --- |
| Client libraries | `rclcpp`, `rclpy` | The language API, executors, and callback handling |
| Client support | `rcl`, `rcl_interfaces`, `rcutils`, `rcpputils` | Shared C implementation of nodes, time, parameters, and logging |
| Middleware interface | `rmw`, `rmw_implementation` | The API every middleware implements, selected at run time |
| Middleware | `rmw_fastrtps`, `rmw_cyclonedds`, `rmw_connextdds`, `rmw_zenoh` | Discovery and transport |
| Interfaces | `rosidl`, `rosidl_typesupport`, `common_interfaces` | Code generation from `.msg`, `.srv`, and `.action` |
| Build and lint | `ament_cmake`, `ament_lint`, `ament_index` | The build system and the linters |

## 5. Output

Give the tour as numbered stops, in reading order.
Each stop has a `path:line` reference, one or two sentences on what happens there, and why it matters for the user's goal.
Open every file you cite, and cite only lines that exist in this checkout.
Say "not found" when something expected is missing; do not fill the gap from memory.

End with:

- where a change of the kind the user has in mind would go, and which tests cover it;
- how to build and test the package (`lint-and-test`);
- what was not covered.

Write the tour to a file only when the user asks for one.
