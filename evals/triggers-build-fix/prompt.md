---
name: triggers-build-fix
description: must trigger the build-fix skill
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill]
---

colcon build fails in my ROS 2 workspace with "Could not find a package configuration file provided by sensor_msgs". Find out why and fix the build.
