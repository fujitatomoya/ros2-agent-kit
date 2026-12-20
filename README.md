<img src="assets/icon.svg" alt="ros2-agent-kit icon" width="96" align="right">

# ros2-agent-kit

`ros2-agent-kit` is a set of agent skills, hooks, and checks dedicated to ROS 2 development.
It targets Claude Code, Codex, and Gemini CLI from one source tree.
It covers three jobs: building ROS 2 applications, contributing issues and pull requests to the ROS 2 mainline, and recurring maintainer work such as launching CI on ci.ros2.org.

Its distinguishing feature is contribution compliance.
It encodes the DCO sign-off, the OSRF generative-tools policy, the upstream PR and issue templates, and the size of a pull request as machine-checkable rules, and enforces them before anything reaches a maintainer.

This is a personal project of a ROS 2 maintainer.
It is not an official ROS project.
The full design, including the roadmap, is in [design/ros2-agent-kit-design.md](design/ros2-agent-kit-design.md).

## How it works for you

You install the plugin, start your agent in a ROS 2 repository, and ask in plain words.
A skill loads when your request matches it, and a gate steps in where a program can check a rule.

![Four steps of a contribution, without and with the kit](presentation/images/before-after.svg)

| You say | Skill that loads | What you get |
| --- | --- | --- |
| "Create a C++ package with a talker node" | `workspace-and-packages` | A conventional package, built and linted |
| "colcon build fails, fix it" | `build-fix` | The first real error and the smallest fix |
| "Fix issue #1234 in rclcpp" | `contribute-preflight` | The issue checked, and a branch from `rolling` |
| "Commit this" | `commit` | Your name, your sign-off, an `Assisted-by` trailer |
| "This branch got big, how do I split it" | `pr-split` | The size by package, a series of small pull requests, and what to discuss first |
| "Prepare the pull request" | `pr-prepare` | The facts filled in, the description left to you |
| "Review my changes" | `code-review` | Findings with file, line, and a failure scenario |
| "Which docs do I have to update for this?" | `docs-sync` | The pages that mention what you changed, here and on docs.ros.org, and the documentation pull request prepared |
| "Run CI for this PR" | `ci-trigger` | A `ros-ci-for-pr` command, run after you confirm |
| "My PR was merged, clean up" | `pr-cleanup` | The merged branches and the build output they left, removed after you confirm |

There is no command to remember, and in Claude Code you can also call a skill by name, such as `/ros2:code-review`.
During a session the gates answer with messages like these:

![Four moments of a session and the message the kit prints at each one](presentation/images/session.svg)

The session is shown for the `osra-ros2` profile in Claude Code; Codex and Gemini CLI block step 4 and give you the command to run.

The overview deck tells the whole story in 20 slides: [open the rendered slides](https://raw.githack.com/fujitatomoya/ros2-agent-kit/main/presentation/overview.html) in a browser.

## Why this exists

- **Common, consistent skills:** one shared set of agent skills helps developers and users make ROS 2 better.
- **Maintained by people who know the core:** scattered skill packs are not well maintained, so these skills are kept by a maintainer of the ROS 2 core.
- **No reinventing the wheel:** nobody has to write the same ROS 2 skills and rules again and again.
- **AI guidelines built in:** the ROS guidelines for AI-assisted contributions are implemented in the skills and plugins.
- **More useful tools:** developers and maintainers get more tools for their everyday ROS 2 work.

## What is in the box

| Part | Content |
| --- | --- |
| Policy | Profiles in `policy/`, selected by the git remote: `osra-ros2` for `github.com/ros2/*`, `generic-dco` for other DCO projects, `app` for your own code |
| Gate engine | `ros2-gate`: the checks behind every hook, git hook, and CI job |
| Skills | Contribution: `contribute-preflight`, `commit`, `pr-prepare`, `docs-sync`, `issue-report`, `review-respond`, `backport`, `api-abi-stability`; code rules: `cpp-style`, `python-style`, `cmake-style`, `docs-style`, `lint-and-test`; application development: `workspace-and-packages`, `nodes-and-components`, `executors-and-qos`, `launch-and-interfaces`, `testing`, `introspection`; developer workflow: `code-review`, `code-tour`, `issue-review`, `build-fix`, `create-pr`, `pr-split`, `pr-cleanup`; maintainer: `ci-trigger`, `ci-status`, `buildfarm-triage`, `maintainer-triage`, `rosdistro-release`, `contribution-report` |
| Hooks | Claude Code and Codex through `hooks/hooks.json`; Gemini CLI through the generated `gemini` branch |
| Tier C | `ci/action.yml` for GitHub Actions and `.pre-commit-hooks.yaml` for pre-commit, so the rules hold for contributors on any tool; the action also measures the size of the pull request |
| Subagents | `contribution-auditor` audits a branch before the PR packet; `style-reviewer` reviews a diff against the style skills; both read-only |
| Tools | `tools/detect_packages.py` maps PR diffs to ROS packages; `tools/abi_status.py` reads the verdict of a pull request's ABI compliance check; `tools/ci_summary.py` summarizes Jenkins jobs on ci.ros2.org and build.ros2.org without their logs; `tools/pr_watch.py` waits for a review, a comment, or the checks of a pull request; `tools/pr_cleanup.py` finds what merged pull requests left in the clone and prints the plan to remove it; `tools/fetch_templates.py` caches an organization's templates; `tools/watch_sources.py` detects changes in the upstream policy documents |

## What the gates do

![Eight steps of a contribution and the gate at each one](presentation/images/workflow-gates.svg)

| Gate | When | Check | Result |
| --- | --- | --- | --- |
| G1 | The agent runs `git commit` | The author is the human contributor, not an agent identity; the DCO sign-off is present; hooks are not bypassed | Block |
| G2 | The agent runs `git push` | Every commit since the merge base passes G1, and the evidence ledger holds a successful run for the current tree of each kind of evidence the repository can produce: a build and the tests for colcon packages | Block |
| G3 | The agent runs `gh pr create`, `gh issue create`, any `gh` comment, review, edit, or merge command, or a mutating `gh api` call | Creating or changing a pull request or an issue runs only after you confirm the exact command; comments and reviews are not allowed for the agent | Confirm, or block for comments and reviews |
| G4 | The agent writes `PR_BODY.md` or `ISSUE_BODY.md` | Every template section is present, the generative-AI disclosure is filled in, no placeholder is left; sections the human writes may stay empty in a draft | Block |
| G5 | Session start | The active profile and ROS distribution are printed, with a warning when that distribution is past its end of life, and the local branches whose work is already merged are named | Inform |
| G6 | The agent edits a C++, Python, CMake, XML, or documentation file | The ament linter for that file type when installed, otherwise 100 columns, tabs, one sentence per line | Advise |
| G7 | The agent ends its turn | A claim such as "all tests pass" without a matching successful entry in the evidence ledger | Advise |
| G8 | The agent creates a branch from, or opens a pull request against, the branch of a ROS 2 distribution that is past its end of life | The `eol` date of that distribution in `policy/distributions.json` has passed; the message gives the date and the active distributions, so the work stops before it starts | Block |
| G9 | The agent runs `gh pr create`, and before that `git commit` | The pull request changes more lines than the profile takes as reviewable, 1000 by default; the commit that takes the branch over 500 or 1000 lines gets a note that tells the agent to propose a split to you | Confirm for the pull request, advise at the commit |
| G10 | The agent writes `PR_BODY.md`, runs `git push`, or runs `gh pr create` | The branch changes what users see, such as a public header, a message definition, a `ros2` command or option, a parameter, or an environment variable, and the evidence ledger holds no documentation search for the current tree | Advise |

G3 follows the OSRF policy: you write the description and the replies, and you stay responsible for what is submitted.
It confirms through the harness's own permission prompt, which today only Claude Code can show from a hook.
In Codex, Gemini CLI, and Claude Code's bypass-permissions mode it blocks the command and gives it to you to run, so nothing is submitted unconfirmed.
For a new pull request the message also carries a link that opens GitHub's form with your title and description filled in, so you can read it in the browser and submit it there; `ros2-gate pr-url` prints the same link on demand.
The table shows the `osra-ros2` profile; under `app` and `generic-dco` the agent may post, and G8 asks you to confirm instead of blocking.
G8 only looks at commands that start work: checking out or comparing an end-of-life branch stays allowed.
G9 asks under every profile, and its reason joins the one of G3 in the same prompt.
G10 never stops a command: it tells the agent to look at the documentation, and its finding is part of the reason you read when G3 asks you to confirm `gh pr create`; see [Documentation that follows the code](#documentation-that-follows-the-code).

## Evidence ledger

An agent may only report a build, lint, or test result that it ran on the current tree.
`ros2-gate run -- <command>` runs the command and records it with the exit code, the commit, and a hash of the working tree in `.ros2-agent-kit/evidence.jsonl`, which the kit excludes from git.
`ros2-gate evidence` prints the entries that match the current tree; the PR packet quotes them and G2 requires them.

```bash
python3 gate/ros2-gate run -- colcon build --packages-select rclcpp
python3 gate/ros2-gate run -- colcon test --packages-select rclcpp --return-code-on-test-failure
python3 gate/ros2-gate evidence
```

`ROS2_GATE_PROFILE=osra-ros2` forces a profile.

### How a repository is verified on this machine

Nobody should have to tell the agent how to build and test, or where.
`ros2-gate verify-plan` finds that out from the repository and from the machine.

| It looks at | It reports |
| --- | --- |
| The files of the repository | The kind: colcon packages (`ament`), a Sphinx documentation tree such as `ros2/ros2_documentation` (`sphinx`), plain CMake (`cmake`), or Python without a build step (`python`); the packages the branch changes; the colcon workspace around the repository |
| The host, a virtual environment in the repository, and each running docker or podman container that has the repository mounted | Which of them has the tools, and for a workspace that is already built, which one built it |
| Both | The `ros2-gate run --` commands that record the evidence, written for the first ready environment |

The output for a core repository in a source workspace that a container built, shortened:

```text
kind: ament (4 package.xml files)
workspace: /home/you/ros2_ws (built for python3.14)
G2 requires: build, test
environments:
  container ros2_dev (docker, image ros2_dev): ready  <- used below
    - /home/you/ros2_ws is mounted at /root/ros2_ws
    - python 3.14 matches the built workspace
  host: not ready
    - problem: python 3.12 here, but the workspace was built for python3.14, so another environment built it
commands, in container ros2_dev:
  build: python3 gate/ros2-gate run -- docker exec -w /root/ros2_ws ros2_dev colcon build --packages-select rclcpp
  test: python3 gate/ros2-gate run -- docker exec -w /root/ros2_ws ros2_dev colcon test --packages-select rclcpp --return-code-on-test-failure
```

G2 requires only the evidence a repository can produce.
That is a build and the tests for colcon packages and for `ros2_documentation`, where they are `make html` and `make test`, and the tests alone for a Python repository, which has no build step.
A repository of a kind the gate does not know keeps the full rule of its profile, until it names its commands in a `.ros2-gate.json` that git tracks:

```json
{"verification": {"build": null, "test": ["./scripts/run_tests.sh"]}}
```

`null` says that a kind does not apply.
The file counts only when it is tracked, so the declaration is reviewed like any other change and is not a way around the gate.
`verify-plan` asks a container engine only when it is local, runs one read-only probe in each container that has the repository, and writes nothing.

## Small pull requests

A pull request of thousands of lines takes more time than a maintainer has, and an agent writes one in an afternoon.
The ROS 2 guide says to [keep patches small](https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing/Making-a-PR.html), and to [discuss larger changes and changes to APIs](https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing.html) before starting.
The kit turns both into something an agent cannot overlook.

| When | What happens |
| --- | --- |
| Before any code | `contribute-preflight` and `pr-split` size up the request: a larger change or an API change goes to the issue and to ROS Discourse first, and a change that will be large is planned as a series |
| At a commit | G9 adds a note to the commit that takes the branch over 500 lines, and again over 1000, so the agent tells you and proposes a split before more is built on it |
| At `gh pr create` | Over 1000 lines G9 asks you to confirm, with the numbers and where to split |
| In CI | `ci/action.yml` puts the same warning on the pull request, whatever tool the contributor used |

`ros2-gate check-size` prints the numbers at any time; an example, shortened:

```text
base: upstream/rolling at ce9fd4adb9; measured: the working tree
changed: 1840 lines (1512 added, 328 removed) in 37 files
  by kind: code 980, tests 610, documentation 250
  by package, in the order they build: rcl_interfaces 120, rclcpp 1180, rclcpp_action 540
limits (profile osra-ros2): a split is suggested from 500 lines, a pull request has a limit of 1000 lines
warning (G9): the change is 1840 lines, over the 1000 that profile osra-ros2 sets as the limit of a pull request
    fix: propose a split to the human before more is built on it: one pull request per package in the order they build: rcl_interfaces (120), then rclcpp (1180), then rclcpp_action (540); the pr-split skill has the steps; the human confirms a pull request of this size
note (G9): it changes 6 public header or interface files (rclcpp/include/rclcpp/node.hpp, ...) and removes 41 lines from them, which can break users
```

Added and removed lines both count, in code, tests, and documentation.
A file that only moved, a binary, a lock file, a vendored directory, and a file that `.gitattributes` marks `linguist-generated` do not count.
The packages are listed in the order they build, read from their `package.xml` files, because that is the order in which a series can be merged.

The numbers are the kit's defaults, not an upstream rule: of the last 300 changes merged into each of `rclcpp`, `rcl`, `rclpy`, and `ros2cli`, about 5 in 100 are over 500 lines and about 1 in 100 over 1000.
A large pull request is sometimes right, for generated code or one mechanical change, so G9 asks and never blocks.
A repository states its own numbers in the `.ros2-gate.json` it tracks, where `null` switches a number off:

```json
{"change_size": {"advise_lines": 800, "limit_lines": 2000}}
```

The gate reads that file from the base branch, so a pull request cannot raise its own limit.
The note at a commit reaches Claude Code and Codex; Gemini CLI has no way to add context from that hook, and gets the confirmation and the skills.

## Receipt on a commit

A commit made through the kit says so in one trailer, which `ros2-gate receipt` prints and the `commit` skill adds:

```text
Assisted-by: Claude:claude-fable-5-2 [Claude Code]
Checked-by: ros2-gate:0.4.1 [osra-ros2]
Signed-off-by: Jane Developer <jane@example.com>
```

It names the version of the gate and the profile whose rules the session enforced.
It is a statement by the contributor and not a signature.
The hooks, the gate, and any key the kit could hold all run on the contributor's machine, so nothing made there can prove to a maintainer how a commit was made.
The proof is the gate running in the CI of the target repository, see [Enforcement without an agent](#enforcement-without-an-agent).
There `check-range` checks every commit, with or without a receipt, and holds a commit to the receipt it carries:

- A receipt that does not have the format fails the check.
- A receipt that names another profile is a warning.
  It shows, for example, a fork without the `upstream` remote, where the kit applied the rules of `generic-dco` or `app`.
- A commit that carries a receipt and fails the check gets a warning that the receipt does not hold.

A receipt is never required, so a contribution made by hand or with another tool passes the same check.
The `app` profile writes none.
The reasoning and the alternatives, such as a signing key and a signed attestation from CI, are in [section 6.7 of the design](design/ros2-agent-kit-design.md).

## Install

Claude Code:

```text
/plugin marketplace add fujitatomoya/ros2-agent-kit
/plugin install ros2@ros2-agent-kit
```

Or in one step on Claude Code 2.1.275 or later:

```text
/plugin install ros2 --marketplace fujitatomoya/ros2-agent-kit
```

Codex:

```bash
codex plugin marketplace add fujitatomoya/ros2-agent-kit
```

Then install `ros2` from the marketplace in the Codex app and review its hooks when asked; Codex runs bundled hooks only after you trust them.

Gemini CLI, from the generated branch:

```bash
gemini extensions install https://github.com/fujitatomoya/ros2-agent-kit --ref gemini
```

Requirements: `git`, and `python3` 3.10 or newer, which every supported ROS 2 distribution provides.
The gate engine has no third-party dependencies and makes no network calls.
Run `python3 gate/ros2-gate doctor` to see what is set up and what is missing.

## Enforcement without an agent

For contributors on any other tool, and for CI:

```yaml
# .github/workflows/ros2-gate.yml in a target repository
- uses: fujitatomoya/ros2-agent-kit/ci@main
  with:
    profile: osra-ros2
```

```yaml
# .pre-commit-config.yaml
- repo: https://github.com/fujitatomoya/ros2-agent-kit
  rev: main
  hooks:
    - id: ros2-gate-commit-msg
    - id: ros2-gate-pre-push
```

Or without pre-commit: `python3 gate/ros2-gate install-hooks` writes `commit-msg` and `pre-push` hooks into the current repository.

The action checks the commits, and measures the pull request with `check-size`: a large one gets a warning annotation, and the job fails only under a profile that denies it.
It writes the report on the commits into the job summary, so the `ros2-gate` check on a pull request shows each finding and how many commits carry a receipt.

## Calling the gate from another tool

The hooks only see `git` and `gh`.
A tool that pushes or opens the pull request for the agent, such as a gateway that holds the credentials outside a sandbox, asks the gate itself before it acts:

```bash
python3 gate/ros2-gate --cwd <checkout> --json check-push                      # before a push: G1 on every commit, G2 evidence
python3 gate/ros2-gate --cwd <checkout> --json check-pr-body - --issue 1234 < body.md   # before a pull request: G4
python3 gate/ros2-gate --cwd <checkout> --json check-target upstream/kilted    # before work on a branch: G8
```

Every `check-` subcommand prints `{"ok": ..., "findings": [...]}` with `--json`, takes the repository with `--cwd` and a profile with `--profile`, and exits with 0 for pass and 1 for fail.
`check-pr-body` and `check-issue-body` read the text from standard input when the file is `-`.

The gate runs `git` in the checkout, and git runs the programs that the configuration of a repository names.
Run the gate where the checkout is trusted, which for a sandboxed agent is inside the sandbox, not on the host against files the agent can write.
The evidence ledger is a record of what was run, written next to the checkout; it is not proof against an agent that sets out to forge it.

## Running the gate by hand

```bash
python3 gate/ros2-gate profile                      # which rules apply here, and why
python3 gate/ros2-gate doctor                       # prerequisites and setup hints
python3 gate/ros2-gate verify-plan                  # how to build and test here: environments and commands
python3 gate/ros2-gate docs-impact                  # what the branch changes for a user, and the pages that mention it
python3 gate/ros2-gate check-commit HEAD            # sign-off, identity, Assisted-by format, receipt
python3 gate/ros2-gate receipt                      # the Checked-by trailer for a commit made in this session
python3 gate/ros2-gate check-range                  # every commit since the merge base with rolling
python3 gate/ros2-gate check-push                   # what G2 will say to a push: the commits and the evidence
python3 gate/ros2-gate check-prebuild --base upstream/rolling   # what to read in somebody else's change before building it
python3 gate/ros2-gate check-pr-body PR_BODY.md --issue 1234
python3 gate/ros2-gate check-issue-body ISSUE_BODY.md --template bug_report
python3 gate/ros2-gate guard -- gh pr create        # allow, block, or ask you to confirm, with the reason
python3 gate/ros2-gate pr-url --title "Fix the timer"   # the link to GitHub's pull request form, filled in
python3 gate/ros2-gate check-target upstream/kilted # is this branch a distribution past its end of life
python3 gate/ros2-gate check-size                   # how large is this change, and where can it be split
python3 gate/ros2-gate distributions                # every distribution, active or end of life
python3 gate/ros2-gate merged-branches              # local branches whose work is already in a base branch
python3 gate/ros2-gate lint-file src/node.cpp       # fast advisory style check
echo "all tests pass" | python3 gate/ros2-gate check-claims   # claims without evidence
```

Exit codes: 0 pass, 1 fail, 2 usage or runtime error, and 3 from `guard` when a command needs your confirmation.

Templates are read from the target repository, never vendored.
When a repository relies on its organization's default templates, cache them once:

```bash
python3 tools/fetch_templates.py ros2
```

## Somebody else's change

A build runs the CMake and the setup code of a change, and the tests run its code, on your machine and with your credentials in reach.
For a pull request from a stranger that comes after reading the change, so `ros2-gate check-prebuild` gives the reading list first, from git alone:

```text
change: 4 file(s) in 1 commit(s) since a843482a49
authors: 1 by Somebody Else

files to read before any build or test:
  automation (steers CI, git hooks, submodules, or the commands the kit prints):
    .github/workflows/ci.yml
  build (runs when the packages are configured, generated, and built):
    demo/CMakeLists.txt
  test (runs in the tests):
    demo/test/test_demo.py

added lines to read, quoted from the change:
  demo/CMakeLists.txt:12 [network] file(DOWNLOAD https://example.org/tool.tgz tool.tgz)
  demo/test/test_demo.py:5 [runs a program] subprocess.run(["sh", "tool/run.sh"])
```

It also names instruction and configuration files that an agent or an editor loads from the checkout, such as a changed `AGENTS.md`, and a string that looks like a committed credential, by file and line and without repeating it.
It is a reading list and not a verdict: most of what it names is ordinary, and a change can do harm in a way no pattern sees.
The `code-review`, `maintainer-triage`, and `issue-review` skills read it before they build anything.

The kit does not isolate the agent or the build.
`verify-plan` finds a container that is already there, and nothing more.
For a sandbox that keeps your write credentials away from the agent, see [`ros_maintainer_agent_harness`](https://github.com/wjwwood/ros_maintainer_agent_harness); [Calling the gate from another tool](#calling-the-gate-from-another-tool) is how such a tool asks the gate.

## CI on ci.ros2.org

The `ci-trigger` skill composes `ros-ci-for-pr` commands with the packages detected from the PR diffs, shows the command, and runs it only after you confirm.
The same confirmation asks whether to post the status badges on the PRs with `-c`, so you answer once and never paste them by hand.
It needs `ros-ci-for-pr` installed, a classic GitHub token in `GITHUB_ACCESS_TOKEN` with the `public_repo`, `gist`, and `read:org` scopes, and build access to ci.ros2.org.
The kit never stores or prints the token.
The detector also works on its own:

```bash
ros-ci-for-pr --packages $(python3 tools/detect_packages.py ros2/demos#806)
python3 tools/detect_packages.py --local     # packages touched by the current branch, no network
```

The console of one of these jobs is megabytes of text, which no model should read.
The `ci-status` and `buildfarm-triage` skills read a summary made by code instead: the result of each job, the failed tests by package with the first line of each error, and for a failed build the first error blocks of the console with their line numbers.

```bash
python3 tools/ci_summary.py https://build.ros2.org/job/Rdev__rclcpp__ubuntu_resolute_amd64/   # the last build of a job
python3 tools/ci_summary.py ros2/rclcpp#3474 --sign-in                      # the jobs of the latest badge comment on the pull request
python3 tools/ci_summary.py https://ci.ros2.org/job/ci_linux/12345/ --sign-in   # one build
python3 tools/ci_summary.py ros2/rclcpp#3474 --sign-in --wait               # poll until no job is building
```

The script only reads.
build.ros2.org answers without a login.
ci.ros2.org answers for its jobs only to a signed-in user, so `--sign-in` sends your GitHub login and token to ci.ros2.org, and to no other host, the way `ros-ci-for-pr` signs in when it launches the jobs.
Without the flag Jenkins never sees a token, and the script says when a server wants a login.
On 2026-12-21 build.ros2.org answered the result, the test counts, and the warning count of a build, and put a check against automated clients in front of the test report and the console.
The script says so in a note and does not try to get around the check; you read those two in the browser, from the link it prints.
Exit codes: 0 every job succeeded, 1 a job failed, is unstable, was aborted, or was not built, 3 a job is still building, 4 the pull request links no CI job, 2 usage or API error.

## ABI check on the pull request

Repositories such as `ros2/rclcpp` run an ABI compliance check on every pull request with [`ros2-abi-action`](https://github.com/fujitatomoya/ros2-abi-action).
The skills read its verdict instead of letting the model judge binary compatibility from the diff, and wait for it when it is still running.
Where a repository has no check, the agent says so and labels what it says about the ABI as an estimate.

```bash
python3 tools/abi_status.py ros2/rclcpp#3474          # state, verdict, policy, one line per library
python3 tools/abi_status.py ros2/rclcpp#3474 --wait   # poll until the check run finishes
python3 tools/abi_status.py ros2/rclcpp#3474 --json   # the same, with the abidiff reports
```

The script only reads GitHub, and it uses `GITHUB_ACCESS_TOKEN`, `GITHUB_TOKEN`, or `gh auth token`.
Exit codes: 0 compatible or additions only, 1 incompatible or error, 3 no verdict yet, 4 no check in that repository, 2 usage or API error.

## Waiting for a review

Once a pull request is open you wait: for a review, a comment, the checks, the merge.
An agent that asks GitHub again and again spends model turns on nothing, so a script does the asking and returns when there is something to read.

```bash
python3 tools/pr_watch.py ros2/rclcpp#3474                    # the state now: each reviewer's verdict, the comments, the checks
python3 tools/pr_watch.py ros2/rclcpp#3474 --wait             # returns on a review, a comment, a new commit, finished or failed checks, the merge
python3 tools/pr_watch.py ros2/rclcpp#3474 --wait --events reviews,checks --ignore your-login
python3 tools/pr_watch.py ros2/rclcpp#3474 --wait --since 2026-12-20T09:00:00Z   # resume from the "as of" line of an earlier run
```

The `pr-prepare`, `create-pr`, and `review-respond` skills start it in the background.
The script only reads GitHub and stores nothing; it polls with the ETag of the previous answer, and GitHub does not count an unchanged answer against the rate limit of your token.
What it quotes from a review or a comment is data for the agent, and the reply stays yours to write.
Exit codes: 0 the state was printed or an event occurred, 3 the time is up with nothing new, 2 usage or API error.

## Documentation that follows the code

A change to an API, a command, a parameter, or a message also has to reach the pages that describe it.
For ROS 2 most of those pages live in another repository, [`ros2/ros2_documentation`](https://github.com/ros2/ros2_documentation), so the change to them is easy to forget, and the code and docs.ros.org drift apart.
The kit looks for those pages, tells you, and helps with the change.

```bash
python3 gate/ros2-gate docs-impact                                  # what the branch changes for a user, and the pages that mention it
python3 gate/ros2-gate docs-impact --docs ~/src/ros2_documentation  # name the checkout of the official documentation
python3 gate/ros2-gate docs-impact --base upstream/jazzy --json     # another base, and the report as data
```

For a branch that changes `ros2 param set` and removes one of its options, the report looks like this, shortened:

```text
compared with: upstream/rolling at 373cf9bc5d, plus uncommitted changes
user-facing changes on this branch:
  command: ros2 param set (changed, ros2param/ros2param/verb/set.py)
  command-line option: --no-daemon (removed, ros2param/ros2param/verb/set.py:41)
names searched, removed: --no-daemon
names searched, changed: ros2 param set
in this repository:
  ros2param/doc/usage.rst: ros2 param set (lines 153, 160, 169)
official documentation, ros2/ros2_documentation at origin/rolling (6c958724 of 2026-12-15, fetched 2026-12-18) in /home/you/src/ros2_documentation:
  source/ROS-Framework/parameters/Working-with-parameters/Using-ros2-param.rst: ros2 param set (lines 39, 43, 82, 92, 100)
  release notes of the next distribution: source/Releases/Release-Makoa-Mata-mata.rst
recorded in the evidence ledger for the current tree
```

`docs-impact` reads the diff of the branch against its base and names what a user can see in it: public headers, interface definitions, `ros2` commands and their options, parameters, environment variables, launch files and their arguments, public Python names, and new deprecations.
It lists the pages that mention a name the branch removed or changed, with line numbers, in the repository itself and in a local checkout of the official documentation, and it names the release notes page of the next distribution.
The checkout is found through `--docs`, the `ROS2_GATE_DOCS` environment variable, or a `ros2_documentation` directory next to the repository or in the workspace.
The gate reads the upstream branch from the git objects of that checkout and never fetches, so the report says when the last fetch was.
A backport is compared with its distribution branch and searched in the pages of that distribution.

| When | What happens |
| --- | --- |
| The agent writes `PR_BODY.md` | G10 tells the agent that the branch changes what users see and that no documentation search is recorded for the current tree |
| At `git push` | The same note, next to the evidence that G2 requires |
| At `gh pr create` | The finding is part of the reason you read when you confirm the command, so you know before the pull request is open |
| Any time | The `docs-sync` skill reads the pages against the diff, tells you what no longer holds, changes the pages, verifies them with the documentation build, and prepares the pull request to `ros2/ros2_documentation` |

A search of every place the profile names is recorded in the evidence ledger for the current tree, and that entry ends the note.
The pull request to the documentation repository follows the same rules as any other: you write its description, and it is opened only after you confirm the exact command.
Under `app` and `generic-dco` there is no official documentation, and the search covers the pages of your own repository.

The search finds names, not meaning.
A new default or another behavior behind an unchanged name does not show in it, and the skill tells the agent to think of that and to say so.
G10 is advice for that reason: a program can say where to look, and whether a page is wrong is for a reader to judge.

## After the merge

A merged pull request leaves its topic branch, sometimes a worktree and a branch on your fork, colcon output, and the PR packet in your clone.
At session start the kit names the local branches whose work is already in their base branch, from the local refs alone.
The `pr-cleanup` skill then asks GitHub which pull requests were merged, shows the plan, and runs it only after you confirm.

```bash
git fetch --all --prune                      # the plan is as fresh as the last fetch
python3 tools/pr_cleanup.py                  # what goes, what stays and why, and the commands in order
python3 tools/pr_cleanup.py --wait           # poll the pull request of the current branch until it is merged or closed
python3 tools/pr_cleanup.py --offline        # decide from the local refs alone
```

The script only reads, locally and on GitHub; it prints commands and runs none.
A branch goes only when no commit can be lost: its pull request is merged and the branch holds nothing that was not part of it, or its work is in a base branch already, whether it was merged with a merge commit, a rebase, or a squash.
An open pull request, one closed without a merge, commits made after the merge, and uncommitted changes keep the branch, and the reason is printed.
The plan covers the switch back to the base branch and its fast-forward, clean worktrees, the branches, the colcon output where colcon's marker files are present, the PR packet, and stale entries of the evidence ledger.
Deleting the branch on your fork is the one step that changes GitHub; it is marked and you can leave it out.

## Skill evaluations

`evals/` holds `claude plugin eval` cases: one prompt per skill that must trigger it, and an unrelated prompt that must not.
They cost model calls, so they run before a release, not in CI; see [evals/README.md](evals/README.md).

## Distribution matrix

`.github/workflows/distro-matrix.yml` runs the gate and tool tests and `evals/app_smoke.sh` inside the `ros:<distro>-ros-base` image of every active distribution listed in `policy/distributions.json`, on every change and weekly.
The smoke check creates packages the way the `workspace-and-packages` skill says, builds them, and runs `colcon test` with the linters, so a skill instruction that stops holding on a distribution fails the build.
Distributions whose image is not yet verified run as experimental and do not fail the workflow.
A distribution is active until its `eol` date in that file has passed, and leaves the matrix on the day after it without a change to the kit.
The entry stays in the file, so that G8 can name the distribution; `python3 gate/ros2-gate distributions` lists each one as active or end of life.

## Keeping pace with upstream

`policy/sources.json` lists every upstream document a rule depends on, with a content hash and a last-verified date.
A weekly workflow re-fetches them and opens an issue when one changed, so a policy change is reflected within 14 days.
A page that a documentation site renders from a repository, such as the docs.ros.org pages, is watched through its source file (`watch_url`), because the rendered page also changes when the site navigation or the version list changes.
After re-verifying, `python3 tools/watch_sources.py --update` stores the new hashes.

## Development

```bash
cd gate && python3 -m unittest discover -s tests -t . -v
cd tools && python3 -m unittest discover -s tests -t . -v
```

After a change to `presentation/overview.md` or its images, render the deck again with [Marp CLI](https://github.com/marp-team/marp-cli) from the repository root, and commit the results:

```bash
npx @marp-team/marp-cli@4.5.1 presentation/overview.md -o presentation/overview.html
npx @marp-team/marp-cli@4.5.1 presentation/overview.md --pdf --allow-local-files -o presentation/overview.pdf
```

Without Node.js, the `marpteam/marp-cli:v4.5.1` container image takes the same arguments after `docker run --rm --init -v "$PWD:/home/marp/app" -e MARP_USER="$(id -u):$(id -g)" marpteam/marp-cli:v4.5.1`.
The README links to the HTML through raw.githack.com, which serves the file on `main` as a web page, and `presentation/overview.pdf` is kept for reference.

The repository applies its own rules: DCO sign-off on every commit, the ROS PR template with the generative-AI field, Apache-2.0 headers, and `ros2-gate check-range` in CI.
See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Apache-2.0, see [LICENSE](LICENSE).
