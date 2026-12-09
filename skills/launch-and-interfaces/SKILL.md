---
name: launch-and-interfaces
description: >
  ROS 2 launch files and interface definitions: XML, YAML, and Python launch files with nodes,
  arguments, parameters from YAML, remappings, includes, and composable node containers, where
  launch and config files are installed, and msg, srv, and action definitions with their naming rules,
  CMake generation, and generated header and module names. Use whenever the user writes or edits
  a launch file, a parameters YAML, or a .msg, .srv, or .action file, or asks how to start several
  nodes together or define a custom message.
---

# Launch and interfaces

Verify against the installed distribution: `ros2 interface list | head` and `ros2 launch --help`.

## Launch files

Launch files are XML, YAML, or Python, and the three can include each other.
The format is a matter of preference, so use what the package already uses; reach for Python when the file needs logic that XML and YAML cannot express, since a Python launch file is the most verbose of the three.
The recommended names are `launch/<name>_launch.xml`, `_launch.yaml`, and `_launch.py`; a Python launch file must end in `launch.py` for `ros2 launch` to complete it.

`launch/talker_launch.xml`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<launch>
  <arg name="use_sim_time" default="false" />
  <node pkg="my_package" exec="talker" name="talker" namespace="demo" output="screen">
    <param from="$(find-pkg-share my_package)/config/params.yaml" />
    <param name="use_sim_time" value="$(var use_sim_time)" />
    <remap from="chatter" to="conversation" />
  </node>
</launch>
```

The same in `launch/talker_launch.py`:

```python
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    params = PathJoinSubstitution([FindPackageShare('my_package'), 'config', 'params.yaml'])
    return LaunchDescription([
        DeclareLaunchArgument('use_sim_time', default_value='false'),
        Node(
            package='my_package',
            executable='talker',
            name='talker',
            namespace='demo',
            parameters=[params, {'use_sim_time': LaunchConfiguration('use_sim_time')}],
            remappings=[('chatter', 'conversation')],
            output='screen',
        ),
    ])
```

- Install with `install(DIRECTORY launch config DESTINATION share/${PROJECT_NAME})` in CMake, or `data_files` in `setup.py` for `ament_python`.
- Include another launch file of any format with `<include file="$(find-pkg-share other_package)/launch/other_launch.py" />`, or in Python with `IncludeLaunchDescription(PathJoinSubstitution([...]), launch_arguments={...}.items())`.
  The path is passed directly; wrapping it in `PythonLaunchDescriptionSource` is not needed.
- Composable nodes: `<node_container>` with `<composable_node pkg="..." plugin="ns::Class" name="..." />` children, or `ComposableNodeContainer` with `ComposableNode(package=..., plugin='ns::Class', name=...)`, runs several nodes in one process.
  The container executable and its executor options differ per distribution; see `nodes-and-components`.
- `ros2 launch my_package talker_launch.xml use_sim_time:=true` passes arguments; `--show-args` lists them.
- Lyrical and newer add `string-join` and `path-join` substitutions and the `log_info`, `log_warning`, and `log_error` actions to the XML and YAML front ends; do not use them in a file that must run on an older distribution.

Parameters YAML:

```yaml
/demo/talker:
  ros__parameters:
    start_count: 10
    rate_hz: 2.0
```

The node name key must match the launched name and namespace; `/**` applies to every node.
Types are inferred from the YAML value, so `2` and `2.0` are different parameter types.
On Lyrical and newer a YAML tag fixes the type when the value is ambiguous, for example `rate_hz: !!float 2` or `label: !!str true`.

## Interfaces

Live in a dedicated `<name>_interfaces` package built with `ament_cmake`:

```text
my_interfaces/
├── msg/Status.msg
├── srv/SetMode.srv
└── action/Dock.action
```

```text
# msg/Status.msg
std_msgs/Header header
uint8 MODE_IDLE=0
uint8 MODE_ACTIVE=1
uint8 mode
float64[] values
string name
```

```text
# srv/SetMode.srv
uint8 mode
---
bool success
string message
```

```text
# action/Dock.action
geometry_msgs/PoseStamped target
---
bool docked
---
float32 distance_remaining
```

Rules:

- File names in CamelCase, fields in snake_case, constants in UPPER_CASE, no field named like a type.
- A `header` field of type `std_msgs/Header` comes first when the message is stamped.
- Prefer existing semantic types from `common_interfaces` (`geometry_msgs`, `sensor_msgs`) over `std_msgs` wrappers.
- Changing a released message is an API break for every user; add a new message or field only on `rolling`.

```cmake
find_package(rosidl_default_generators REQUIRED)
find_package(std_msgs REQUIRED)
find_package(geometry_msgs REQUIRED)
rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/Status.msg"
  "srv/SetMode.srv"
  "action/Dock.action"
  DEPENDENCIES std_msgs geometry_msgs)
```

```xml
<buildtool_depend>rosidl_default_generators</buildtool_depend>
<depend>std_msgs</depend>
<exec_depend>rosidl_default_runtime</exec_depend>
<member_of_group>rosidl_interface_packages</member_of_group>
```

Generated names: `my_interfaces/msg/status.hpp` and `my_interfaces::msg::Status` in C++, `from my_interfaces.msg import Status` in Python.
On Lyrical and newer, variable-length primitive array fields such as `uint8[]` are generated in C++ as `rosidl::Buffer<T>` instead of `std::vector<T>`.
It converts to `std::vector<T> &` and existing code keeps compiling, so access the field through the message and do not spell out its type.
`ros2 interface show my_interfaces/msg/Status` confirms the build.
