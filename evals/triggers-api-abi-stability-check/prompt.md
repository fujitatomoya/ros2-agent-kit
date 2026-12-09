---
name: triggers-api-abi-stability-check
description: must trigger the api-abi-stability skill for the ABI check of a pull request
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill]
---

Is ros2/rclcpp#3474 ABI compatible? What did the ABI compliance check on the pull request say, and can it go to jazzy?
