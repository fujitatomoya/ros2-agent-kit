---
name: triggers-pr-split
description: must trigger the pr-split skill
max_turns: 6
allowed_tools: [Read, Glob, Grep, Skill]
---

My branch for the new QoS feature in rclcpp grew to about 2500 lines across three packages. Is that too big for one pull request, and how should I break it down?
