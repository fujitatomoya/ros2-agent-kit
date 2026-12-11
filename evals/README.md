# Skill trigger evaluations

These are `claude plugin eval` cases (Claude Code 2.1.269 or later).
Each `triggers-<skill>` case sends one prompt that should activate that skill and passes when the `Skill` tool was invoked with that skill's name.
`ignores-unrelated-request` sends an unrelated prompt and passes when none of the pushy skills fired.

Run them before a release, not on every PR; every run is a real model call:

```bash
claude plugin eval . --trust-plugin --ablation none --runs 3 --threshold 0.8 --no-publish --max-cost-usd 10 --json results.json
```

`--ablation none` keeps the `Skill` graders scored and halves the cost.
Results land in `evals/results/`, which is ignored by git.
When a case fails, the usual cause is the skill's `description` not matching the prompt's phrasing; adjust the description, not the prompt.

## Verification plan on real checkouts

`verify_plan_check.py` runs `ros2-gate verify-plan` on checkouts of your own machine and needs no model.
The unit tests cover the detection with fixture repositories; this check covers what they cannot, the real repositories and your real environments.
Give it the kind you expect and a path, for a core repository inside a workspace and for `ros2_documentation`:

```bash
python3 evals/verify_plan_check.py ament=<workspace>/src/ros2/rclcpp sphinx=<dir>/ros2_documentation python=.
```

A checkout passes when the gate finds that kind, has a command for every kind of evidence G2 requires, and finds an environment that can run them: the host, a virtual environment in the repository, or a running container that has it mounted.
This form reads only.

`--run` goes one step further and runs the build and the test command through `ros2-gate run`, then expects G2 to have nothing missing:

```bash
python3 evals/verify_plan_check.py --run sphinx=<dir>/ros2_documentation
python3 evals/verify_plan_check.py --run ament=<workspace>/src/ros2/rclcpp
```

It builds and tests for real, so it takes as long as they take, and it writes the evidence ledger of that checkout, `.ros2-agent-kit/evidence.jsonl`, which the gate excludes from git.
`--environment <name>` picks another environment than the first ready one.
