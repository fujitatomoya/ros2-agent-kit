# ros2-agent-kit: design document

| | |
| --- | --- |
| Status | Draft v1.0, M0 to M5 implemented |
| Date | 2026-11-23 |
| Owner | Tomoya Fujita |
| Repository | <https://github.com/fujitatomoya/ros2-agent-kit> |
| Plugin name | `ros2`, so commands read `/ros2:pr-prepare` |
| License | Apache-2.0 |
| AI disclosure | Assisted-by: Claude:claude-fable-5-2 |

This document follows the ROS documentation style: one sentence per line, ATX headings, and a syntax on every code block.

## 1. Summary

`ros2-agent-kit` is a set of agent skills, hooks, and checks dedicated to ROS 2 development.
It targets Claude Code, Codex, and Gemini CLI from one source tree.
It covers three jobs: building ROS 2 applications, contributing issues and pull requests to the ROS 2 mainline, and recurring maintainer work such as launching CI on ci.ros2.org.

Its distinguishing feature is contribution compliance.
It encodes the ROS code style, the DCO sign-off, the OSRF generative-tools policy, and the upstream issue and PR templates as machine-checkable rules, and it enforces them before anything reaches a maintainer.

It is a personal project of a ROS 2 maintainer, and every rule in it cites the upstream document it comes from.

## 2. Motivation

### 2.1 The problem upstream

The ROS PMC published guidelines for AI-assisted contributions on 2026-06-29 because of an uptick in LLM-authored pull requests.
The OSRF amended its generative-tools policy on 2026-11-05.
Maintainers now close unverified LLM output without review, and repeat offenders can be blocked.

Most contributors who trip these rules are not acting in bad faith.
Their agent simply does not know the rules, and general-purpose kits teach the opposite behavior.
For example, a typical `/pr` command drafts the PR description, which the OSRF policy forbids.

An agent also makes a large change cheap to write, and it stays as expensive to review as before.
A pull request of thousands of lines takes more time than a maintainer can give it, and a redesign or an API change that nobody agreed to is rejected after the work is done.
Section 8.9 describes what the kit does about both.

### 2.2 The problem with existing ROS 2 skill packs

Several public packs exist, and they are useful for writing ROS 2 code.

| Project | Form | Gap |
| --- | --- | --- |
| `dbwls99706/ros2-engineering-skills` | Claude plugin with hooks, knowledge-only elsewhere | No contribution compliance |
| `harunkurtdev/ros2-claude-code-template` | Copy-in `.claude/` template | Claude only, no hooks, no compliance |
| `Leehyunbin0131/claude-ros2-skills` | Claude plugin, Jazzy only | No contribution compliance |
| `arpitg1304/robotics-agent-skills` | Loose `SKILL.md` files | No enforcement |

As far as we can tell, none of them is owned by maintainers of the code they describe.
That creates two risks: the content drifts from mainline, and the project stops when its author moves on.

### 2.3 Why a ROS-specific kit and not ECC

ECC is a good general harness, and this kit should compose with it, not replace it.
ROS 2 needs things a general kit cannot know: `ament_lint` as the style oracle, rolling-first branching, ABI rules, the upstream templates, and a policy that restricts what an agent may write.

### 2.4 Maintainer toil

Maintainers have their own repetitive work that no existing pack covers.
One example is launching CI on ci.ros2.org for a pull request.
The official `ros-ci-for-pr` tool needs an explicit package list, and for a PR in a repository with many packages, such as `ros2/demos#806`, that list is assembled by reading the diff and mapping each file to its `package.xml` by hand.
The invocations also vary in target distribution, bundled PRs, build and test sets, and extra arguments, so a fixed form such as a `workflow_dispatch` button does not fit.
An agent can derive the package list deterministically, compose the command, and ask the maintainer to confirm it.
The kit therefore includes maintainer workflows as a third job, built on the same principles as the contribution workflow.

## 3. Goals and non-goals

### 3.1 Goals

1. An agent using the kit produces contributions that pass the ROS rules on the first submission.
2. The rules are enforced by checks, not only described in prose.
3. One source tree serves Claude Code, Codex, and Gemini CLI.
4. Enforcement still works for contributors on any other tool, through git hooks and CI.
5. Every rule is traceable to an upstream source and is re-verified when that source changes.
6. Every skill is owned by the project owner, who maintains the related upstream code.
   Other owners may be added in a later phase.
7. Recurring maintainer workflows, starting with CI on ci.ros2.org, run through natural language using the official tool and the maintainer's own credentials.

### 3.2 Non-goals

1. Controlling robots at runtime through an agent.
2. Covering Nav2, MoveIt 2, ros2_control, or Autoware in the first version.
   Those belong to their own maintainers, see section 11.3.
3. Submitting pull requests or issues without the human's confirmation, and writing or posting review replies on the human's behalf.
4. Duplicating general skills that have no ROS 2 content, such as a TDD method or a language-level code review.
   The developer workflow skills of section 7.1 carry a general name and exist only where ROS 2 or the policy profile changes the procedure.
5. Replacing human review or the DCO attestation.
6. Forking or replacing upstream maintainer tools such as `ros-ci-for-pr`; improvements go upstream.
7. Storing or managing credentials; tokens and ci.ros2.org access stay in the user's environment.
8. Triggering CI from GitHub comments, which needs workflows in the upstream repositories.
9. Proving to a maintainer what ran on a contributor's machine.
   The receipt of section 6.7 is a statement, and the CI of the target repository is the proof.
10. Isolating the agent: a sandbox, a broker that keeps the write credentials away from it, an approval queue, or an audit trail of its actions.
    That is infrastructure of its own, and the kit stays the rules that such a tool can call, see section 10.1.

## 4. Design principles

**P1. Upstream is the source of truth.**
The kit reads the target repository's own `AGENTS.md`, `CONTRIBUTING.md`, and templates at run time.
Precedence is: target repository files, then the organization default `AGENTS.md` and policy profile, then kit defaults.

**P2. Linters are the oracle, skills are hints.**
Skills hold only the rules an agent gets wrong, plus a pointer to the guide.
`ament_lint` and the tests decide what is correct.

**P3. Checks over prose.**
If a rule can be checked by a program, it is a gate.
Skills explain how to pass the gate.

**P4. The human owns the words.**
The agent may write code, tests, and documentation.
The agent does not write PR descriptions, issue text, or discussion replies for upstream.
It may run the command that submits a pull request or an issue once the human has confirmed it, and it never posts a reply.

**P5. No claim without evidence.**
The agent may only report a build, lint, or test result that was actually run on the current tree.

**P6. Small and owned.**
The core stays small enough for one maintainer to keep current with mainline.
A skill that cannot be kept current is removed.

**P7. One core, thin adapters.**
All logic lives in harness-neutral files.
Per-harness files only translate formats.

**P8. Wrap, do not fork.**
Maintainer skills orchestrate the official tool as installed.
They read its `--help` at run time instead of hardcoding flags, and improvements are sent upstream so the kit stays correct without lock-step releases.

## 5. Users and use cases

| Persona | Typical task | What the kit does |
| --- | --- | --- |
| Application developer | Create a package, node, launch file, tests | Scaffolds to ROS conventions, runs linters and tests |
| Developer on any ROS 2 project | Learn a codebase, fix a broken build, review a change, look into an issue, open a pull request | Developer workflow skills that follow the active profile and stay read-only where the words belong to the human |
| First-time contributor | Fix a bug in `rclcpp` | Preflight on the issue and the size of the change, style, sign-off, PR packet |
| Regular contributor | Feature plus backport | Rolling-first flow, ABI checks, backport title format, a ready-to-run CI command to hand to a maintainer |
| Maintainer | Triage, review, CI | Read-only assistance for triage; CI jobs on ci.ros2.org with detected packages and confirmation; the maintainer writes all replies |
| Any contributor on another tool | Any of the above | Git hooks and the CI action still apply |

## 6. Architecture

### 6.1 Three enforcement tiers

Skills are advisory, and agent hooks differ per harness and can be disabled.
The design therefore has three tiers that share one check engine.

| Tier | Mechanism | Harness-dependent | Can the contributor bypass it |
| --- | --- | --- | --- |
| A. Knowledge | Skills, plus `AGENTS.md` and `GEMINI.md` context | No | Yes |
| B. Agent gates | Harness hooks calling `ros2-gate` | Yes | Yes, by disabling hooks |
| C. Repository gates | `pre-commit` git hooks and a GitHub Action calling `ros2-gate` | No | Local git hooks yes, the CI action no |

```mermaid
flowchart LR
  P[Preflight] --> I[Implement]
  I --> V[Verify: build, lint, test]
  V --> C[Commit with sign-off]
  C --> K[PR packet]
  K --> H[Human writes and confirms the submission]
  H --> R[Review]
  G[ros2-gate] -.-> V
  G -.-> C
  G -.-> K
  G -.-> H
```

### 6.2 The gate engine: `ros2-gate`

`ros2-gate` is a single command-line tool written in Python with the standard library only.
It supports Python 3.10 and newer, because Ubuntu 22.04 and Humble ship 3.10.
ROS 2 environments always have `python3`, so it needs no installation step inside the plugin: `python3 gate/ros2-gate <subcommand>`.
It makes no network calls and never modifies files unless a subcommand says so.
Helpers that need the GitHub API, such as package detection, live in `tools/` and stay out of the gate engine, see section 6.6.

| Subcommand | Purpose |
| --- | --- |
| `profile` | Detect the policy profile from the git remote and print the active rules |
| `check-commit` | Validate sign-off, author identity, `Assisted-by` trailer format, and the receipt when the commit carries one |
| `check-range` | Validate every commit between the merge base and `HEAD` |
| `receipt` | Print the `Checked-by` trailer for a commit made in this session, or nothing where the profile asks for none, see section 6.7 |
| `check-push` | Answer G2 without a `git push`: every commit since the merge base, and the evidence for the current tree, see section 10.1 |
| `check-prebuild` | List what to read in somebody else's change before it is built or tested, see section 8.11 |
| `check-pr-body` | Validate a PR body file against the target repository's template |
| `check-issue-body` | Validate an issue body file against the chosen issue template |
| `run -- <cmd>` | Run a build, lint, or test command and record the result in the evidence ledger |
| `evidence` | Print the evidence that matches the current tree; `--prune` drops the entries that can never match again |
| `verify-plan` | Say how the repository is verified on this machine: its kind, the evidence G2 requires, the environments that can run the commands, and the commands, see section 6.4 |
| `docs-impact` | Name what the branch changes for a user and the pages that mention it, in the repository and in a local checkout of the official documentation, and record the search in the ledger (G10, section 8.10) |
| `check-claims` | Find verification claims in a message that have no matching evidence (G7) |
| `lint-file` | Fast, advisory style check on edited files (G6) |
| `check-target` | Say whether a branch belongs to a distribution that is past its end of life (G8) |
| `check-size` | Measure the change of a branch against its base, by kind of file and by package, and say where it can be split (G9, section 8.9) |
| `distributions` | List the distributions of `policy/distributions.json` as active or end of life |
| `merged-branches` | List the local branches whose work is already in a base branch, from the local refs alone (G5, section 8.8) |
| `guard` | Decide whether a shell command is allowed, blocked, or needs the human's confirmation under the active profile |
| `pr-url` | Print the link that opens GitHub's pull request form for the current branch with the title and the body filled in, see section 8.2 |
| `doctor` | Report the prerequisites of the kit in this environment: identity, profile, templates, tools, token |
| `install-hooks` | Write `commit-msg` and `pre-push` git hooks that call the gate, for contributors without pre-commit |

Hooks, git hooks, and CI all call these same subcommands.
A rule therefore has one implementation and one set of unit tests.
Exit codes are uniform: 0 for pass or allow, 1 for fail or block, 2 for a usage or runtime error.
`guard` also returns 3 for a command that the human must confirm first.
`check-pr-body` and `check-issue-body` read the text from standard input when the file is `-`, so a caller needs no file.
All subcommands exist since M2, except `check-push`, `check-prebuild`, and `pr-url`, which came with section 10.1.

### 6.3 Policy as data

Rules live in profile files, not in skill prose.
A profile is selected by the git remote of the working repository, with the `upstream` remote checked before `origin` so that a fork with the usual `upstream` remote gets the upstream profile.
Profiles are JSON, not YAML, because the gate engine is standard-library Python and Python 3.10 has no YAML or TOML parser.

```json
{
  "id": "osra-ros2",
  "applies_to": {"remotes": ["github.com/ros2/*"]},
  "sources": ["osrf-genai-policy", "ros-pmc-ai-guidelines", "ros2-developer-guide"],
  "rules": {
    "dco": {"required": true, "signoff_must_match_author": true, "forbid_agent_identity": true},
    "ai_disclosure": {
      "pull_request": "required",
      "issue": "required",
      "commit_trailer": "recommended",
      "trailer_format": "Assisted-by: {agent}:{model} [{tools}]"
    },
    "receipt": {"commit_trailer": "recommended"},
    "authorship": {
      "pr_description": "human",
      "issue_body": "human",
      "discussion_replies": "human",
      "agent_submission": "confirm",
      "agent_discussion": "deny"
    },
    "hooks": {"allow_bypass": false},
    "branching": {
      "target": "rolling",
      "backport_title": "[{Distro}] {original title}",
      "eol_target": "deny"
    },
    "change_size": {"pull_request": "confirm", "advise_lines": 500, "limit_lines": 1000},
    "verification": {"build": "required", "tests": "required", "lint": "ament_lint_common"},
    "documentation": {
      "impact": "advise",
      "official": {
        "repository": "github.com/ros2/ros2_documentation",
        "sources": "source",
        "history": ["source/Releases"],
        "upcoming_release_label": ".. _upcoming-release:"
      }
    }
  }
}
```

`agent_submission` and `agent_discussion` each take `allow`, `confirm`, or `deny`.
A submission creates or changes a pull request or an issue, a discussion is a comment or a review, and `confirm` means the human approves the exact command first.
A profile written before this split, with the single `agent_may_post` flag, is read as `allow` or `deny` for both, and an unknown value is read as `deny`.
`branching.eol_target` takes the same three values for a branch or a pull request that targets a distribution past its end of life, see G8 in section 7.2.
A profile without that rule is read as `allow`, and an unknown value as `deny`.
`change_size.pull_request` takes the same three values for a pull request that changes more than `limit_lines`, and reads a missing rule and an unknown value the same way; `advise_lines` is the size from which a split is suggested, see G9 in section 7.2 and section 8.9.
`receipt.commit_trailer` is `recommended` or `off`, and it says whether the kit writes the receipt of section 6.7 on a commit.
A profile without that rule and an unknown value are read as `off`, and no value requires a receipt.
`documentation.impact` is `advise` for the G10 note of section 8.10, and a profile without the rule has no such gate.
`documentation.official` names the repository that holds the official pages, the directory of its sources, the pages that record the past and are not updated, and the label that marks the release notes of the next distribution.
`app` and `generic-dco` set it to `null`, so that only the pages of the repository itself are searched.

Sources are referenced by id and described once in `policy/sources.json`, which carries the URL, the last-verified date, and the content hash for the watch job of section 11.2.
The list of agent identities that may never author or sign off a commit lives in `policy/agent-identities.json`, shared by all profiles.
The ROS 2 distributions and their end-of-life dates live in `policy/distributions.json`, shared by all profiles as well.
A distribution is active until its `eol` date has passed, and an entry past it stays in the file, because G8 needs the name.

Initial profiles:

| Profile | Scope | Notes |
| --- | --- | --- |
| `osra-ros2` | The `ros2` organization only | Full enforcement |
| `app` | The user's own project | Style, lint, and tests on; authorship rules off; DCO optional |
| `generic-dco` | Any DCO project without a dedicated profile | Sign-off and disclosure only |

Other OSRA organizations such as `ament`, Gazebo, and Open-RMF are left for a later phase.
Non-OSRA projects such as Autoware have their own policies and need their own profiles.

### 6.4 Evidence ledger

The proposed upstream `AGENTS.md` says an agent must never claim verification that was not run.
The ledger makes that checkable.

`ros2-gate run -- colcon test --packages-select rclcpp` records the command, exit code, timestamp, `HEAD`, and a hash of the working tree.
The ledger is `.ros2-agent-kit/evidence.jsonl` at the repository root, which the gate adds to `.git/info/exclude`.
The tree hash covers `HEAD`, the diff of tracked files, and the contents of untracked files other than `build/`, `install/`, `log/`, and the ledger directory, so a build does not invalidate its own evidence.
`ros2-gate evidence` prints only entries whose tree hash matches the current tree.
Each entry is classified as build, test, or lint evidence from its command line; a `colcon test` run also counts as lint evidence because `ament_lint_auto` runs inside it.
The classifier knows colcon, CMake, `make` by its targets, Sphinx, pytest, `unittest`, and the linters, including when the command runs through `docker exec` or `bash -c`.
An entry can also be a search and not a run: `docs-impact` records where the changed names are mentioned as an entry of the kind `documentation`, with a one-line summary, see section 8.10.
That kind counts for G10 only, never as a build or a test.
The PR packet lists those entries as facts, and the agent may not state any other verification.
G7 enforces the last point on the agent's final message: a sentence such as "all tests pass" without a successful test entry for the current tree produces an advisory.
The tree hash covers the commit, so an entry can only match while its commit is checked out.
`ros2-gate evidence --prune` drops the entries whose commit is no longer the tip of a local branch, which is part of the cleanup of section 8.8.

#### The verification plan

An agent that has to be told how to build and test a repository, and in which container, stops and asks, or hands the push back to the human.
`ros2-gate verify-plan` answers both questions from what is there, so the human does not have to.

The first half reads the files of the repository and nothing else.
It names the kind of repository and the commands that produce each kind of evidence.

| Kind | Detected from | Build | Test |
| --- | --- | --- | --- |
| `ament` | A `package.xml` outside the documentation sources, found the way colcon finds packages: none inside another package, none under `COLCON_IGNORE` | `colcon build --packages-select` with the packages the branch changes, or all of them | `colcon test` with the same selection and `--return-code-on-test-failure` |
| `sphinx` | A Sphinx `conf.py` at the root or under `source/`, as in `ros2/ros2_documentation`; a `package.xml` under the sources is an example for the reader | `make html` when the Makefile has it, else `python3 -m sphinx` | The `test` targets of the Makefile, and its `lint`, `spellcheck`, and `linkcheck` targets as lint |
| `cmake` | A `CMakeLists.txt` at the root and no `package.xml` | `cmake --build` | `ctest`, when a test is registered |
| `python` | Python project files or test modules | None | pytest when the project configures it, else `unittest discover` for each test directory |
| `unknown` | None of these | None | None |

For an `ament` repository the plan also finds the colcon workspace: the nearest directory above the repository that holds colcon output, never the home directory, and the repository root when nothing is built.
From a built workspace it reads the Python version its packages were installed for and the underlays its `setup.bash` chains to.
`colcon test` exits with 0 when a test fails, so the plan always adds `--return-code-on-test-failure`; an entry recorded without it proves that the tests ran, not that they passed.

The second half inspects the machine and lives in its own module, because only `verify-plan` needs it.
It looks at the host, at a virtual environment in the repository root, and at every running docker or podman container that has the repository or its workspace mounted.
An environment is ready when it has the tools of the plan, and for a built workspace when it is the one that built it: the same Python version, and the underlays present.
That rule is what picks the right container among several that mount the same workspace, for example a Rolling source build next to a Jazzy image.
The commands are printed for the first ready environment as complete `ros2-gate run --` lines, with the `docker exec`, the working directory, and the `source` steps in place, and `--environment` picks another one.
The inspection asks a container engine only when its endpoint is local, runs one read-only probe in each container that has the repository, and writes nothing.

G2 requires the evidence the profile asks for and the repository can produce, see section 7.2.
The workflow files of the repository are scanned for `run:` lines that build, test, or lint, and those are printed as hints only.
They never become commands of the plan, because a workflow may also deploy or publish.

A repository states its own commands in `.ros2-gate.json` at its root, which wins over the detection:

```json
{"verification": {"build": null, "test": ["./scripts/run_tests.sh"], "lint": ["make lint"]}}
```

A kind maps to the commands that provide it, and `null` or an empty list says that the kind does not apply.
A recorded command that contains a declared command counts as that kind of evidence.
The file is read only when git tracks it, so the declaration is reviewed with the repository and cannot be written on the side to pass the gate.
The same file carries the size numbers of a repository in a `change_size` object, which is read from the base commit, see section 8.9.

### 6.5 Templates are read, not vendored

The kit does not ship copies of upstream templates.
It reads `.github/PULL_REQUEST_TEMPLATE.md` and `.github/ISSUE_TEMPLATE/` from the target repository, and falls back to the organization defaults in `ros2/.github`.
Most `ros2` repositories rely on the organization defaults, and the gate has no network access, so `tools/fetch_templates.py` caches them under `$XDG_CACHE_HOME/ros2-agent-kit/templates/<org>/` and the gate reads that cache.
Issue templates in the `ros2` organization are GitHub issue forms, and the gate reads the subset of that YAML it needs with a line scanner rather than a YAML parser.
This removes one whole class of drift.

### 6.6 Network helpers in `tools/`

Some maintainer workflows need the GitHub API, for example to list the files changed by a pull request that is not checked out locally.
Those helpers live in `tools/`, are stdlib-only Python like the gate engine, and are read-only against GitHub.
They are the only code in the kit that touches the network, and every call uses the user's ambient token.
Keeping them out of `ros2-gate` preserves the guarantee that hooks and CI gates never make network calls.

The first helper is `fetch_templates.py`, which caches an organization's default PR and issue templates for section 6.5.
The second is `detect_packages.py`, described in section 8.6.
It has a local mode that reads `git diff` against the merge base and walks the working tree for `package.xml`, so contribution skills can use it without any network access.
The third is `abi_status.py`, which reads the verdict of a pull request's ABI compliance check and is described in section 8.7.
The fourth is `pr_cleanup.py`, which asks GitHub whether the pull requests of the local branches were merged and prints the cleanup plan of section 8.8.
It imports the gate's offline detection, so the dependency points from `tools/` to the gate and never back.
The fifth is `ci_summary.py`, which reads Jenkins jobs on ci.ros2.org and build.ros2.org and is described in section 8.6.
It is the one helper that talks to another host than GitHub, read-only, and it signs in to ci.ros2.org only when the human asks for it.
The sixth is `pr_watch.py`, which waits for activity on a pull request and is described in section 8.12.

### 6.7 The receipt on a commit

A maintainer wants to see, before the review starts, that a contribution was made through the kit and by its procedure.
The first idea is a signature on the commit, and here a signature proves nothing.
A signature counts when the signer holds a key that the other side cannot use.
Every part of the kit runs on the contributor's machine: the hooks, the gate, and any key the kit would hold.
Whoever can switch the hooks off can also sign.

| Mechanism | What it shows a maintainer |
| --- | --- |
| A key shipped with the kit | Nothing; the kit is public, so the key is public |
| A key made for each installation | That one machine signed, and the machine is the contributor's; no maintainer has a list of keys to compare with |
| A digest of the gate results in the commit | Nothing more than a plain trailer; anyone who reads the gate can compute it |
| The contributor's own commit signature with GPG, SSH, or gitsign | Who made the commit, not how |
| A trailer on the commit | That the contributor says so |
| The gate, run by the CI of the target repository | That the rules hold for these commits, on a machine the contributor does not control |

Only the last row is proof, and the kit has it already as tier C.
So the kit does not sign.
It writes a receipt, which is a statement, and the check on the pull request is what a maintainer trusts.

**The statement.**
`ros2-gate receipt` prints one trailer, and the `commit` skill adds it to every commit the agent makes:

```text
Fix lifetime of subscription callback group

Assisted-by: Claude:claude-fable-5-2 [Claude Code]
Checked-by: ros2-gate:0.4.1 [osra-ros2]
Signed-off-by: Jane Developer <jane@example.com>
```

It says that `ros2-gate` of this version checked the commit under this profile, in the session that made it: G1 on the `git commit` command, and `check-commit` on the result.
The gate composes the line, so the agent copies the version and the profile and does not recall them.
The trailer stands in a commit that the human signs off, next to the DCO sign-off and the `Assisted-by` trailer, and it works like them: it costs nothing to write, and a false one is the contributor's own false statement.

**The check.**
`check-commit` and `check-range` read the receipt and hold the commit to it, in the `commit-msg` git hook, before a push, and in CI.

| Finding | Level | Meaning |
| --- | --- | --- |
| The receipt does not have the format | Error | It was typed by hand |
| The receipt names another profile than the one the check runs under | Warning | The session enforced other rules, see below |
| The commit carries a receipt of this profile and fails G1 | Warning, next to the error | The trailer was added without the gates running, or the rules changed since that version |

The second finding is the one that only a receipt can give.
A fork without the `upstream` remote does not match `github.com/ros2/*`, so the kit applies `generic-dco` or `app` there, and those profiles let the agent write the description and post it.
The commits of such a session pass G1 all the same, and nothing else in them shows which rules the session followed.
`check-range` ends with the number of commits that carry a receipt, and the CI action writes the whole report into the job summary, so the `ros2-gate` check on the pull request is the place where a maintainer reads it.
A `Checked-by` trailer that names a person or another tool is left alone.

**What it does not say.**
The receipt is written at the commit, so it is silent on what comes later: the evidence at the push (G2), the confirmation of the submission (G3), and the body of the pull request (G4).
Those have no outside proof either.
The CI of the repository builds and tests for itself, and the description is judged by the maintainer who reads it.

**Never required.**
`receipt.commit_trailer` in the profile is `recommended` or `off`, and there is no `required`.
A required receipt would lock out the contributors who work by hand or with another tool, against goal 4, and it would stop nobody else, because the line can be typed.
A commit without a receipt that passes the check in CI is as good as one with it.
`osra-ros2` and `generic-dco` recommend the receipt, and `app` turns it off, because the user's own project has no maintainer to tell.
A receipt is no reason to review less.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| git notes for the receipt | They are not pushed by default, and GitHub does not show them |
| The kit named in the `[tools]` field of `Assisted-by` | It ties the receipt to the disclosure, leaves no place for the profile, and cannot be turned off on its own |
| A marker in the pull request body | The body is the human's text, and the check on the pull request already speaks for the whole range |
| A hook that adds the trailer to the command or to the message | Gates never rewrite a command or a file silently; the agent adds the line, and the gate checks it |
| A signed attestation of the gate report, made by the CI workflow with Sigstore | It is the one real signature, by the identity of the workflow. A pull request from a fork runs with a read-only token that cannot store an attestation, so it needs a second, privileged workflow, and the check run already puts the same fact on the pull request. It is left until somebody needs the verdict outside GitHub. |
| A profile rule that requires signed commits | It answers who made the commit, which the DCO sign-off and its match with the author already cover; it can become a rule of its own |

## 7. Components

### 7.1 Skills

Skills use the open `SKILL.md` format, one directory per skill, with long material in `references/` loaded on demand.
All three harnesses discover `skills/<name>/SKILL.md` at the package root.

**Contribution to mainline**

| Skill | What it does | Milestone |
| --- | --- | --- |
| `contribute-preflight` | Identify repository and profile, confirm the issue is still valid and the approach is agreed, size up the change and say when a discussion or a split comes first, branch from `rolling` | M1 |
| `commit` | Meaningful commits, sign-off, `Assisted-by` trailer, the receipt of section 6.7, separate commit for file moves | M1 |
| `pr-prepare` | Build the PR packet, see section 8.2 | M1 |
| `docs-sync` | Find the pages a branch makes wrong or incomplete, in the repository and in `ros2/ros2_documentation`, tell the human, change them, verify with the documentation build, and prepare the documentation pull request, see section 8.10 | M5 |
| `issue-report` | Choose the tracker, search duplicates, gather environment facts, see section 8.3 | M1 |
| `review-respond` | Explain review comments and implement code changes; wait for the next round with `tools/pr_watch.py`; never drafts replies | M2 |
| `backport` | Rolling-first rule, backport title format, candidates and result read from the ABI check, optional hand-off to `ci-trigger` | M2 |
| `api-abi-stability` | Reads the ABI check of a pull request, see section 8.7; the rules the check cannot see: public API, tick-tock deprecation, no deprecations after a distribution release | M2 |

**Maintainer workflows**

| Skill | What it does | Milestone |
| --- | --- | --- |
| `ci-trigger` | Launch ci.ros2.org jobs for one or more PRs with `ros-ci-for-pr`, packages detected from the diffs, command confirmed before it runs, see section 8.6 | M1 |
| `maintainer-triage` | Read-only help for triage and review; output is context for the maintainer's own words | M4 |
| `ci-status` | Report the state of jobs launched for a PR from the summary of `tools/ci_summary.py`, and wait for jobs that are still building | M4 |
| `buildfarm-triage` | Summarize build.ros2.org and ci.ros2.org failures for a package from the summary of `tools/ci_summary.py`, and classify them | M4 |
| `rosdistro-release` | Walk through a bloom release and the `ros/rosdistro` index and release PRs with their checklists | M4 |
| `contribution-report` | Wrap `ros-github-contribution-report` from the same upstream package as `ros-ci-for-pr` | M4 |

Maintainer skills are plain `SKILL.md` directories plus helper scripts, so they work on all three harnesses without adapters.
Their descriptions name the phrasings maintainers actually use, such as "buildfarm", "ci.ros2.org", and "Jenkins", and the trigger tests in section 12 cover those phrasings.

**Code rules**

| Skill | What it does | Milestone |
| --- | --- | --- |
| `cpp-style` | ROS deviations from the Google style: 100 columns, `.hpp` and `.cpp`, `char * c`, braces, C++ standard per distribution | M2 |
| `python-style` | PEP 8 with 100 columns, single quotes, one import per line | M2 |
| `cmake-style` | Lowercase commands, `snake_case`, two-space indent | M2 |
| `docs-style` | One sentence per line, ATX headings, RST heading hierarchy | M2 |
| `lint-and-test` | `ament_lint_auto` and `ament_lint_common`, `colcon test`, coverage expectations, license headers | M2 |

**Application development**

| Skill | What it does | Milestone |
| --- | --- | --- |
| `workspace-and-packages` | Package layout, `package.xml`, `ament_cmake` and `ament_python`, naming rules | M3 |
| `nodes-and-components` | Composable nodes, parameters, lifecycle | M3 |
| `executors-and-qos` | Executors, callback groups, QoS compatibility | M3 |
| `launch-and-interfaces` | Launch files, `msg`, `srv`, and `action` definitions | M3 |
| `testing` | `gtest`, `pytest`, `launch_testing`, unit versus integration versus system tests | M3 |
| `introspection` | `ros2 doctor`, graph and topic inspection before changing code | M3 |

Application skills instruct the agent to check the installed distribution before relying on memory.
This means reading `$ROS_DISTRO`, installed headers, and `ros2` command output.
Each application skill opens with the command that performs that check, and marks the APIs that differ across active distributions, such as the executor set, the discovery environment variables, and the deprecation of `ament_target_dependencies`.

**Developer workflow**

| Skill | What it does | Milestone |
| --- | --- | --- |
| `code-review` | Read-only correctness review of a diff, a branch, or a PR: lifetime, threading, QoS, parameters, `rcl` errors, time, API and ABI, tests; findings with file, line, and a failure scenario | M5 |
| `code-tour` | Read-only tour of a package, repository, or workspace: packages in dependency order, the ROS interface of each node, one path traced end to end, the layers of the core stack | M5 |
| `issue-review` | Read-only analysis of one issue: facts, supported distribution, duplicates and merged fixes, a reproduction recorded as evidence, the code involved, a verdict | M5 |
| `build-fix` | Find the first real error of a failing `colcon build`, classify it by stage, apply the smallest fix, and rebuild the package and its dependents as evidence | M5 |
| `create-pr` | Pull request for a repository outside the `osra-ros2` profile: branch and evidence checks, the repository's template in a local file, push and create after confirmation; hands over to `pr-prepare` under `osra-ros2` | M5 |
| `pr-split` | Keep a change reviewable: the numbers of `ros2-gate check-size`, what has to be discussed before the code and where, a large change planned as a series of pull requests in package dependency order, and a branch that grew too large split without losing a line, see section 8.9 | M5 |
| `pr-cleanup` | After the merge: the plan of `tools/pr_cleanup.py` for the branch, its worktree, the branch on the fork, the build output, the packet, and stale evidence, run after one confirmation, see section 8.8 | M5 |

These are the everyday tasks that every developer asks an agent for, and a general kit answers them without the ROS 2 rules.
Each one holds only the ROS 2 part of the task and points to the code-rule and application skills for the detail, so no rule is written twice.
They keep the authorship boundary of section 8.1: `code-review` and `issue-review` produce findings for the human and never post, and `create-pr` drafts a description only where the profile sets `pr_description` to `any`.
They differ from their neighbors by scope: `maintainer-triage` gives a table across a backlog and a process checklist, `issue-report` files a new issue, `lint-and-test` says how to build and test, and `pr-prepare` serves the mainline.
`pr-cleanup` closes the loop that `create-pr` and `pr-prepare` open, and it serves every profile, because nothing in it is posted.
`pr-split` serves every profile too: it plans and cuts, and the pull requests themselves go through `pr-prepare` or `create-pr`.

### 7.2 Gates

| ID | Trigger | Check | Default |
| --- | --- | --- | --- |
| G1 | `git commit` | Sign-off present and equal to the commit author; author is not an agent identity; `--no-verify` is rejected; `Assisted-by` format when the trailer is present; the receipt of section 6.7 when the commit carries one | Block |
| G2 | `git push` | `check-range` passes; the evidence that the repository can produce exists for the current tree | Block |
| G3 | `gh pr create`, `gh issue create`, any `gh` comment, review, edit, close, or merge command, and any mutating `gh api` call | A submission, meaning a command that creates or changes a pull request or an issue, runs only after the human confirms it; a comment or a review is not allowed for the agent | Confirm for a submission, block for a comment or a review |
| G4 | `PR_BODY.md` or `ISSUE_BODY.md` written | Template sections present; description and disclosure filled; no placeholder left; `Fixes #` present when an issue exists | Block |
| G5 | Session start | Print the active profile and distribution in a few lines, with a warning when `ROS_DISTRO` is past its end of life; name the local branches whose work is already in a base branch, see section 8.8 | Inform |
| G6 | Source file edited | The ament linter for the file type when installed, else 100 columns, tabs, one sentence per line | Advise |
| G7 | End of turn | Verification claims in the final message without matching evidence | Advise |
| G8 | `git switch -c`, `git checkout -b`, `git worktree add -b`, or `git branch` creating a branch, and `gh pr create` or `gh pr edit` with a base | The start point or the base is the branch of a distribution whose `eol` date in `policy/distributions.json` has passed | Block under `osra-ros2`, confirm under `app` and `generic-dco` |
| G9 | `gh pr create`, and `git commit` | The pull request changes more lines than `change_size.limit_lines`; the commit takes the branch over `advise_lines` or `limit_lines` | Confirm for the pull request, advise at the commit |
| G10 | `PR_BODY.md` written, `git push`, and `gh pr create` | The branch changes what users see, and the ledger holds no documentation search for the current tree, see section 8.10 | Advise |

G2 skips the range check when no base branch can be determined and allows `--dry-run` and branch deletions.
It requires the kinds of evidence that the profile asks for and that the verification plan of section 6.4 has a command for.
A colcon package and `ros2_documentation` need a build and a test, and a Python repository needs its tests only, because a build that does not exist cannot be recorded honestly.
A kind that the repository declares as not applicable is not required, and a repository without any known command keeps the full rule of the profile, so an unknown repository is never waved through.
The message of a block names `ros2-gate verify-plan` first and then the commands of this repository, because a harness shows only the start of a long reason.
G2 reads the files of the repository only; it never asks a container engine, so it stays as fast as the other gates.
G6 and G7 return `additionalContext` to the agent and never block; G7 stays quiet when the harness reports that a stop hook is already active, to avoid loops.

G10 is advice as well, and it speaks at the three moments a pull request takes shape.
When the packet is written it is `additionalContext` after G4 has passed.
At a push that G2 allows it is `additionalContext` without a permission decision, so the permission flow of the harness stays as it is.
At `gh pr create` its finding is added to the reason of G3, which the human reads in the confirmation prompt, and the whole note goes to the agent as context; where G3 blocks, the note is part of the message.
It never turns an allowed command into a question, because whether a page is wrong is a judgment and a gate that asks about every header change would be confirmed without reading.
Gemini CLI documents no way to add context before a tool runs, so there the note comes with the packet and inside a reason that denies.

G8 exists to save the work.
A pull request against an end-of-life distribution is closed upstream, so the gate stops at the first command that shows the target, which is the creation of the branch, and again at the pull request for a branch that was created another way.
It is a gate and not only a skill instruction, because a hook sees every command, costs no model tokens, and cannot be skipped.
It reads the branch name only: `kilted`, `<remote>/kilted`, and the full ref forms count, a topic branch such as `backport/kilted/fix` does not, and a new branch without a start point is judged by the current branch.
Checking out or comparing an end-of-life branch stays allowed, because reading it is how a change in behavior is traced.
The decision depends on the date alone, so a distribution leaves the active set on the day after its `eol` date without a change to the kit.
`check-target` answers the same question on demand, for a skill that learns the target from the prompt before any git command runs.
Under `app` and `generic-dco` the gate asks for confirmation instead of blocking, with the fallback of G3 where no prompt can be shown, because a team may still maintain such a branch in its own repository.

G9 keeps a pull request reviewable, see section 8.9 for what is counted and why.
At `gh pr create` it measures the commits of the branch against the base the command names, or the base of the profile, and asks for confirmation over the limit, with the fallback of G3 where no prompt can be shown.
When G3 or G8 ask as well, one prompt carries all the reasons.
It never blocks under the shipped profiles, because a large pull request is sometimes right and upstream sets no number; a profile can set `deny`.
At `git commit` it compares the branch before and after the commit, and adds a note when the commit is the one that crosses a number.
The note is context for the agent on a command that is allowed, so it changes no permission decision, and it needs no stored state, because the crossing is computed from the commits and the index.
Uncommitted work is not part of a pull request and is not counted at `gh pr create`.

G3 asks for confirmation through the harness's own permission prompt, so the human sees the exact command and the reason before it runs.
By confirming, the human states that they wrote the description, understand every change, and verified it.
Only Claude Code can show that prompt from a hook today, through the `ask` permission decision.
Codex parses `ask` and then runs the command, and Gemini CLI does not document it, so in those harnesses, and in Claude Code's bypass-permissions and do-not-ask modes, G3 blocks a submission and gives the human the command to run.
A command line that mixes a submission with a comment is blocked, because a block wins over a confirmation.
A blocked `gh pr create` is not a dead end: the message carries the link of section 8.2, which opens the same pull request in GitHub's form for the human to submit.
The OSRF policy is the reason for the split: it forbids an agent writing the description and taking part in a discussion, and it does not say who runs the submit command.

Gates match only `git` and `gh` commands and the kit's own files.
They must stay fast and narrow so that they coexist with other plugins' hooks, for example ECC's GateGuard.
The guard splits compound command lines and inspects every simple command, including the argument of `bash -c`, so a blocked command cannot hide behind `&&`.
Before a commit exists, the guard can only check what the command line reveals: the identity git will use, the `-s` flag, or a message that already carries a sign-off.
The committed result is checked again by `check-commit` in the `commit-msg` git hook and by `check-range` in CI.

### 7.3 Commands

Skills can be invoked directly in Claude Code and Codex, so they need no separate command files there.
Gemini CLI gets thin TOML wrappers in `gemini/commands/`, each of which tells the agent to read and apply the named skill.
The command surface is kept small: `preflight`, `pr-prepare`, `issue-report`, `ci-trigger`, and `doctor`.
Skills refer to the kit's files through `${CLAUDE_PLUGIN_ROOT:-.}`, which Claude Code and Codex set, with a fallback to the kit's checkout for other harnesses.

### 7.4 Subagents

Subagent formats differ across harnesses, and Gemini's are a preview feature.
Subagents are therefore optional and arrived last.
Two exist in `agents/`: a read-only `contribution-auditor` that runs the gate, the evidence check, and the lint on a branch before the PR packet, and a read-only `style-reviewer` that applies the style skills to a diff.
Both are Markdown files with `name`, `description`, and `tools` front matter, limited to read-only tools plus `Bash` for the gate commands, and both are told never to run a write command.

## 8. Upstream contribution workflow

### 8.1 Authorship boundary

| Artifact | Agent may | Agent may not |
| --- | --- | --- |
| Source code, tests, documentation | Write, with the human understanding every line | Introduce APIs, keys, or dependencies it has not verified exist |
| Commit message | Draft the technical summary and trailers | Sign off under any identity other than the human's |
| PR description | Fill factual fields and the disclosure field | Write the summary or rationale |
| Issue body | Insert verbatim command output | Write the description, reproduction, or expected and actual behavior |
| Submitting a pull request or an issue | Run the command after the human confirms it | Submit without confirmation |
| Replies on GitHub, Discourse, Zulip | Help the human understand the comment | Draft or post the reply, even with confirmation |
| Review findings and issue analysis | Report them to the human with file, line, and evidence | Post them as a review or a comment, or write the comment text |
| A larger change, or a change to an API | Say that it needs an agreement first, name where, and give the human the facts and the open questions | Implement first and ask afterwards, or write the issue, the Discourse post, or the design document |
| A change that grows large | Measure it, tell the human the numbers, propose a series, and cut the branch once the human agrees | Open a pull request over the limit without the human's confirmation, or drop tests or hide lines to get under it |
| CI jobs on ci.ros2.org | Detect packages, compose the command with the badge comment, run it after one confirmation that covers both | Launch without confirmation, post the badge comment without it, or add words of its own to the comment |
| Documentation that a code change makes wrong | Find the pages, tell the human, change them, and prepare the pull request to the documentation repository | Write the description of that pull request, open it without confirmation, or say that the documentation needs no change without a search on the current tree |
| Cleanup after a merge | Run the commands `pr_cleanup.py` printed, after one confirmation | Remove a branch the plan keeps, add or change a command, or delete the branch on the fork without the human choosing that step |

### 8.2 PR packet

`pr-prepare` produces a local file first, and the pull request follows only after the human confirms.
The file is `PR_BODY.md` under `.ros2-agent-kit/` in the repository, a directory the kit adds to `.git/info/exclude`, and G4 recognizes it by name wherever it is written.
It contains:

1. The target repository's template with its headings intact.
2. `Fixes #<n>` filled in from the preflight step.
3. The "Did you use Generative AI?" field filled in with tool, model, and which parts were generated.
4. A "Verification performed" block taken from the evidence ledger.
5. Empty Description and user-facing-change sections, each with questions that prompt the human.
6. A checklist: target branch is `rolling`, one feature per PR, small enough to review, documentation updated, "Allow edits by maintainers" selected.

When the branch changes what users see, the verification block also names the pull request to the documentation repository, or quotes the ledger entry of the documentation search when no page had to change, see section 8.10.

The human writes the description and confirms the submission.
G3 holds the submit command until the human confirms it, and G4 checks the finished body.
While the packet is a draft, the hook runs G4 in draft mode: the sections the human writes may still be empty and are reported as warnings, so the gate does not push the agent into writing them.
The disclosure section is required even in a draft, and `check-pr-body` without `--draft` requires everything.

#### The link to the pull request form

Only Claude Code can show a confirmation prompt from a hook, so in Codex and Gemini CLI G3 blocks `gh pr create` and the human gets a command to copy into a terminal.
GitHub has a better hand-over: a compare link with `quick_pull=1`, `title`, and `body` opens the pull request form with everything filled in.
The human reads the diff, the title, and the description on the page where they will live, and presses "Create pull request".
That is a confirmation by the human's own hand, which fits P4 better than any prompt.

`ros2_gate.weburl` composes the link from what git knows, with no network call.
The repository is the remote the profile matched, the base is the target of the profile or the default branch of that remote, and the head is the branch the current one is pushed to, written as `owner:branch` from a fork.
The title comes from the command, and the body from the file the command names or from the packet.
A link longer than 8000 characters is refused by GitHub, so a long description stays in its file and the output says that the human pastes it.
G3 attaches the link to a held `gh pr create`, and the adapters print it wherever they block; where Claude Code shows its prompt, the human confirms the command and no link is needed.
`ros2-gate pr-url` prints it on demand.
The link shows a diff only after the branch is pushed, so G2 has already run when it is used.

### 8.3 Issue report

`issue-report` first decides where the issue belongs, then searches the `ros2` and `ament` organizations for duplicates.
It collects the environment fields of the bug report template mechanically: operating system, ROS version or commit, RMW implementation, client library, and `ros2 doctor --report` output.
The human writes the title, the reproduction steps, and the expected and actual behavior.
The issue is filed only after the human confirms the command.
The "Generated by Generative AI" field is filled in whenever an agent helped prepare the issue.

### 8.4 Sign-off and disclosure

The DCO sign-off is a personal attestation, and its email must match the commit author.
Cloud agents often commit under an agent identity, which fails the DCO check.
The kit therefore handles sign-off as follows.

1. The agent commits only when `user.name` and `user.email` are the human's.
2. The agent uses `git commit -s` only after the human has confirmed the diff in the session.
3. This `human-confirmed` mode is the default.
   A stricter `human-only` mode is available, where the agent prepares the message and the human commits.
4. G1 rejects any commit whose author or sign-off is a known agent identity.

For disclosure, the OSRF policy makes PR disclosure mandatory and commit trailers optional.
The kit adds the trailer by default because the policy calls it the most robust method.

```text
Fix lifetime of subscription callback group

Signed-off-by: Jane Developer <jane@example.com>
Assisted-by: Claude:claude-fable-5-2
```

`Assisted-by` is the preferred form, and the kit uses it whenever it writes a trailer itself.
A harness-default `Co-Authored-By: <model>` trailer is also accepted.
The gate neither rejects nor rewrites it.
Below the disclosure the kit adds its receipt, `Checked-by: ros2-gate:{version} [{profile}]`, which section 6.7 describes.

### 8.5 Mainline process rules encoded in skills

- Discuss on the issue before implementing, and do not open PRs for stale issues.
- Discuss a larger change or a change to an API on ROS Discourse before starting, see section 8.9.
- Branch from and target `rolling`; backport only after the change is merged there.
- Title a backport `[Distro] <original PR name>` and link the source PR.
- One feature per PR; small patches; no incidental changes.
- Do not squash during review; new commits are fine.
- Put file moves in a separate commit.
- New features and infrastructure changes need a design document.
- Changes to the RMW API require updating the tier 1 RMW implementations.
- A change to what users see is documented: the pages of the repository in the same pull request, and docs.ros.org through a pull request to `ros2/ros2_documentation`, see section 8.10.
- Respond to review within about one week.

### 8.6 CI on ci.ros2.org

Core maintainers launch Jenkins jobs on ci.ros2.org for pull requests with `ros-ci-for-pr` from `ros-tooling/ros-github-scripts`.
The tool works well, but it needs an explicit `--packages` list, and every invocation differs in target distribution, bundled PRs, build set versus test set, extra colcon arguments, and whether to post status badges.
The `ci-trigger` skill removes that friction without replacing the tool.

The skill works in four phases.

1. Parse the request into PRs, target distribution, package selection, test-only subset, and extra arguments.
   It accepts URLs, `org/repo#N`, and shorthand, and asks one question only when something is ambiguous.
   When the PR targets a distribution branch, that distribution is used and stated.
2. Detect the affected packages with `tools/detect_packages.py` when the user did not list them, and show the list grouped by PR so the user can trim it.
3. Compose the `ros-ci-for-pr` command, show it, and wait for one confirmation that covers the launch and the badge comment.
4. Run it and report the gist URL, the Jenkins job links, the PRs that were commented on, and any failure with its likely cause.

Package detection is deterministic code, not model inference, following P3.
The script fetches each PR's changed files, lists the PR head tree, finds every `package.xml`, maps each file to its deepest enclosing package directory, and reads the package name from that `package.xml`.
Directory names are not trusted, because they can differ from the package name.
Files with no enclosing package are reported and skipped, and a truncated tree listing produces a warning instead of a silently short list.
The output is a union across PRs, one name per line, so it is also usable on its own:

```bash
ros-ci-for-pr --packages $(python3 tools/detect_packages.py ros2/demos#806)
```

Only flags verified against upstream are written into the skill: `--target`, `--pulls`, `--packages`, `--build`, `--comment`, `--branch`, and `--colcon-build-args`.
For anything else the skill reads `ros-ci-for-pr --help` at run time, following P8.
An unsupported target distribution is surfaced as the upstream error with guidance to update the installed tool; the kit does not install from forks.

Launching CI is a privileged action.
It consumes a shared build farm, and `-c` posts a public badge comment on each PR.
The skill therefore always shows the exact command and waits for an explicit go-ahead.
A standing "just run it" is honored within one session and never carried across sessions.

The badge comment is decided in that same confirmation.
The skill proposes `-c` whenever the command starts a build, and the user answers once: run and comment, run without the comment, or do not run.
The tool can only post while it runs, so a launch without `-c` leaves the maintainer to copy the badges from the terminal into the PR by hand, which is the friction this skill exists to remove.
The answer holds for the session like the go-ahead does, and `-c` stays visible in every command shown.
The comment is the tool's own output, posted by the tool with the user's token; the agent adds nothing to it.
When the jobs already ran without `-c`, the skill does not launch them again.
It writes the printed block unchanged to a file and posts it with `gh pr comment` after confirmation, which G3 allows or blocks by the profile's `agent_discussion` rule like any other comment.

Credentials are never stored or echoed.
The skill uses the ambient `GITHUB_ACCESS_TOKEN`, falls back to `gh auth token` for package detection only, and lets `ros-ci-for-pr` handle Jenkins authentication.
The README documents the minimum classic token scopes, `public_repo`, `gist`, and `read:org`, and notes that fine-grained tokens do not work for job creation.

#### Reading a job without its log

The `ci-status` and `buildfarm-triage` skills used to tell the model to fetch `consoleText` with `curl` and to search it with `grep`.
The console of such a job is megabytes of text: a model that reads it fills its context with noise, and a `grep` for `error:` returns whatever line matches first, which is often a test that prints the word.
Finding the failure in a Jenkins job is a fixed procedure, so following P3 it is code: `tools/ci_summary.py`.

A target is a build URL, a job URL, which means its last build, or a pull request.
For a pull request the script takes the most recent comment with the badges that `ros-ci-for-pr -c` posts and follows the builds it links.
For each build it reads

1. the result, the start, and the duration from the Jenkins JSON API,
2. the test report when a test failed, and lists the failed tests by package with the first line of each error,
3. for a failed build the console as a stream, line by line and up to a byte cap, and keeps the first error blocks with their line numbers and a few lines of context: compiler and linker errors, CMake, make and ninja, rosdep and apt, the Debian packaging tools, and Jenkins itself,
4. the package of each error, from the output blocks and the summary lines that colcon prints.

The output is one line per job and the detail after it, capped by `--max-tests` and `--max-errors`, and it says what it left out.
`--json` gives the same data, and `--wait` polls until no job is building.
The exit status tells a script the outcome: 0 every job succeeded, 1 a job failed, is unstable, was aborted, or was not built, 3 a job is still building, 4 the pull request links no job, 2 an error.

Jenkins is read anonymously by default, and then the GitHub token goes to the GitHub API only.
That is enough for build.ros2.org.
ci.ros2.org answers for its jobs only to a signed-in user, which a first run of the script on 2026-12-20 showed: the old skill text with an anonymous `curl` could not have worked there.
`ros-ci-for-pr` signs in to that server with the GitHub login as the user and the classic GitHub token as the password, so `--sign-in` does the same, for requests to `https://ci.ros2.org` and to no other host, and never prints the token.
It is a flag and not the default, because it sends a credential to another host than the one it was made for, and the skill asks the human before its first use in a session.
This keeps non-goal 7: the token stays in the environment, and the kit stores nothing.
A link on the command line is the human's choice, but a link found in a comment was written by somebody else: it is followed only when it is a build of a job on ci.ros2.org or build.ros2.org, the URL that is read is built again from the host, the job name, and the build number, and a redirect to another host is refused.
Text from a job is data: it is flattened, capped, stripped of control characters, and shown behind a `|`.

What the script can read is the servers' decision, and it was measured, not assumed.
On 2026-12-21 build.ros2.org answered the build itself without a login, with the result, the test counts, and the warning count, and answered a request for the test report or the console with the page of a check against automated clients, whatever the client called itself.
The script recognizes a page where it expected data, says in a note which part it could not read, and prints the link for the human.
It does not try to pass the check: that is the operators' rule for their server, and a tool that works around it would be one more client they have to block.
The sign-in to ci.ros2.org was not tried against the live server, so whether the test report and the console are readable there with a login is not known; the unit tests cover the code with recorded answers.

The skills keep the judgment: whether a failure relates to the change, whether the nightly fails the same way, and whether a re-run is warranted.
Reading the raw log stays possible as the last resort, into a file and one part at a time.

| Alternative | Why not |
| --- | --- |
| The model reads the console, as before | Megabytes of text, and the first match of `grep` is not the first error |
| A summary by a second model | It costs tokens for a fixed procedure and is not repeatable |
| Launching and re-running jobs from the same script | Launching is `ros-ci-for-pr`, wrapped and not replaced under P8; this script only reads |

### 8.7 ABI compliance check

Whether a change keeps binary compatibility decides if it can land on a released distribution, and it is the question behind most backport decisions.
The `api-abi-stability` skill first answered it by having the model read the diff against a list of rules, which costs tokens and can be wrong in both directions.

ROS 2 core repositories are adopting an ABI check on every pull request, starting with `ros2/rclcpp`.
It is built on `ros2-abi-action`: the workflow builds the target branch and the pull request merged into it, compares every shared library with `abidiff`, and records one verdict per library, `compatible`, `additions-only`, `incompatible`, or `error`.
The action applies REP-0009 from the target branch: strict on a released distribution, where an incompatible change fails the check, and advisory on `rolling`.
The result appears on the pull request as a check, a sticky comment, the `ABI compatible` or `ABI break` label, and `backport-<distro>` candidate labels.

Following P3 and P5, the kit treats that verdict as the answer and the model as its reader.
The skills use three sources in a fixed order and name the one they used:

1. The check on the pull request, read with `tools/abi_status.py`.
2. A local `abidiff` run on two builds, recorded in the evidence ledger, when there is no pull request yet or the repository has no check.
3. An estimate from the rules in `api-abi-stability`, always labelled as an estimate, when neither exists.

`abi_status.py` is deterministic code in `tools/`, like package detection.
It finds the workflow on the pull request's base branch that calls the action's `check.yml`, so it works in every repository that adopts the action and reports `not-configured` everywhere else, with no list of repositories to maintain.
It then finds that workflow's run for the head commit and downloads the `abidiff-*` report artifacts, each of which holds `verdict.json` and the `abidiff` report.
Without a token, or after the artifacts have expired, it reads the check's sticky comment instead; only a comment by `github-actions[bot]` for the current head commit counts.

It reports one of six states, because a missing verdict has several causes that call for different actions:

| State | Cause |
| --- | --- |
| `verdict` | The check finished for the head commit |
| `pending` | The run is queued or in progress |
| `awaiting-approval` | GitHub holds the run of a first-time contributor until a maintainer approves it, on every push |
| `not-started` | No run for the head commit: just pushed, or a merge conflict |
| `no-verdict` | The run ended without a verdict, usually because a build failed |
| `not-configured` | No workflow on the base branch calls the action |

With `--wait` the script polls until the run finishes.
An agent starts it in the background once the pull request is open and reports when it returns, instead of spending turns on polling or on its own analysis.
The exit status separates a compatible verdict, an incompatible one, no verdict, and no check.

The verdict files and the reports are produced while building the pull request's own code, so the script treats them as data: an unknown verdict becomes `error`, text is flattened to printable lines, and sizes are capped.
A pull request can also change the check itself, so the script notes when it touches `.github/workflows/` or `.abignore`, and the skills pass that on to the maintainer.
A diff job that left no verdict is reported as `error` for its library, so a partial result is never read as compatible.

The check compares ELF libraries on Linux.
Templates and inline functions in headers, default arguments, source compatibility, Windows and macOS, and the deprecation rules stay in the `api-abi-stability` skill as rules to read the code against, and the skill says that a `compatible` verdict answers the binary question only.

`pr-prepare` writes no ABI statement into the packet, adds the `Depends-On:` lines the check uses to build paired pull requests together, and reads the check after the pull request is open.
`backport` reads the check of the merged `rolling` pull request to choose candidates, and the strict check of the backport pull request for the result that counts.
`maintainer-triage`, `ci-status`, `review-respond`, and the `contribution-auditor` subagent point to the same script.
If the installed tool prompts for Jenkins credentials interactively, the user answers in the terminal, and the skill must not capture what is entered.
Prerequisites are verified once per session on first use, and the skill offers setup help instead of failing cold.
A user without ci.ros2.org access still gets package detection and the composed command, and can hand that command to a maintainer.

Re-runs are common, for example "same but on rolling" or "add rcl_action to the test set".
The skill reuses the previous command from the conversation, applies the delta, and goes through confirmation again.

### 8.8 After the merge

A merged pull request leaves things behind in the contributor's clone: the topic branch, sometimes a worktree and a branch on the fork, colcon output built from the topic branch, the PR packet, and evidence for commits that no longer matter.
Nobody removes them, so branches pile up, and a later build can pick up files that an old branch installed.
The kit opens this loop with `create-pr` and `pr-prepare`, so it also closes it.

The work is split the way the kit splits everything else.
What the local repository can answer is in the gate, what only GitHub can answer is in `tools/`, and what changes anything is a command the human confirms.

**Noticing.**
`ros2_gate.merged` lists the local topic branches and compares each with the long-lived branches: the profile's target, every distribution, the default branch of each remote, and the usual names such as `main`.
A branch is merged when its commits are in a base (merge commit or fast-forward), when `git cherry` finds the patch of every commit there (rebase merge), or when its combined change against the merge base has the same patch id as one commit of the base (squash merge).
The squash form matters most, because squash merges are common on GitHub and `git branch --merged` cannot see them.
The comparison reads objects and refs only; it creates no temporary commit.
A branch that was created and never moved is not reported, so the branch for the next task is left alone.
A branch whose remote branch is gone while its commits are in no base is reported separately, because that is a merge the patches cannot show or a pull request that was closed.
G5 adds one sentence with these branches to the session-start line and points to the `pr-cleanup` skill.
The hook looks at the 20 most recent branches and stops after 2.5 seconds, and it knows only what the last `git fetch` brought.
`ros2-gate merged-branches` prints the same list on demand.

**Deciding.**
`tools/pr_cleanup.py` looks up the pull request of every local topic branch by its head, in the repository of each remote and in the parent of a fork, read-only.
It checks every answer against the branch it asked for, because GitHub ignores a head filter it cannot parse and then lists every pull request.
A branch is removed only when no commit can be lost:

| Situation | Decision |
| --- | --- |
| The pull request is merged, and the branch tip is its head commit or an ancestor of it | Remove |
| The pull request is merged, and the local refs show the work in a base | Remove |
| No pull request, or one closed without a merge, and the local refs show the work in a base | Remove |
| The pull request is merged, and the branch holds commits that were not part of it | Keep |
| The pull request is open, or closed without a merge with commits that exist only on the branch | Keep |
| The branch is checked out with uncommitted changes, or its worktree holds changes or untracked files | Keep |

When GitHub cannot be asked, the decision rests on the local refs alone and the output says so.

**Removing.**
The script prints a plan and runs nothing, following the rule that the kit never changes files or history silently.
The plan is ordered: switch to the base branch and fast-forward it, remove clean worktrees, delete the branches, delete the branch on the fork, remove the build output, remove the packet, and prune the evidence ledger.
`git branch -d` is used where git itself can see the merge, and `-D` only for a squash or a rebase, with the commit that restores the branch in the reason.
Deleting the branch on the fork is the one step that changes GitHub; it is marked, optional, and offered only when the remote branch still points at the merged commit and has no long-lived name.
Build output is removed only where colcon's own marker files identify it, and only when the worktree ends on a base branch with nothing in progress: `build/`, `install/`, and `log/` as a whole when they are inside the repository, and the build and install directories of the packages the merged pull requests changed when the workspace is above it.
The packet goes only when it is older than the merge and no local branch holds unsubmitted work.
Stashes made on a removed branch are reported and kept.
The `pr-cleanup` skill shows the plan, asks once, with the remote step as a choice of its own, and runs the printed commands in order.

**Waiting.**
`pr_cleanup.py --wait` polls one pull request until it is merged or closed, like `abi_status.py --wait`.
An agent starts it in the background while the session goes on and is told when to clean up.
A merge that happens after the session ended is caught by the session-start line of the next one, after a fetch.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| A hook that deletes merged branches by itself | Gates never change files or history silently, and a deletion is the human's to confirm |
| Asking GitHub from the session-start hook | The gate engine makes no network calls, and a hook must not wait on one |
| `git branch --merged` alone | It misses squash and rebase merges |
| A new gate on `git branch -D` | git already refuses `-d` for unmerged work, the plan names the commit that restores a branch, and gates stay narrow |
| A hook after every shell command to catch a fetch or a merge | It doubles the hook cost of every command for a rare event; the skills that end at a merge point to `pr-cleanup` instead |
| A local record of the pull requests opened from the clone | GitHub finds the pull request by its head branch, so there is no state to keep and none to go stale |

### 8.9 Size of a change, and discussion before it

The guardrails of the earlier sections make it easy to open a correct pull request.
They did not look at how much is in it.
An agent writes two thousand lines in an afternoon, and a maintainer who has an hour cannot review them, so the pull request waits or is closed, and the same is true for a redesign or an API change that arrives as finished code.
Upstream says both things in prose: "Keep patches small and avoid unnecessary or incidental changes" in Making a pull request, and "For larger changes, or changes to APIs, discuss your proposal on Open Robotics Discourse before you start" in the contribution guide, which also warns that a feature sent without discussion risks being rejected.
The developer guide requires a design document for a new feature.

Following P3, the part that can be counted is a gate, and the part that needs judgment is a skill.

**Measuring.**
`ros2_gate.size` reads `git diff --numstat` between the merge base with the base branch and one of three targets: the working tree with its untracked files, the staged changes, or a commit.
It counts added and removed lines of every file a reviewer has to read.
Tests and documentation count like code, and the output names the kinds, so a change that is mostly tests is visible as that.
Not counted are files that only moved, binaries, lock files, vendored directories, and files that `.gitattributes` marks `linguist-generated` or `linguist-vendored`, the attributes GitHub itself uses to collapse a file in a diff.
Renames are followed, so a file move in its own commit costs nothing, as section 8.5 asks.
Each file is mapped to its colcon package, and the packages are ordered by the dependencies in their `package.xml` files, because that is the order in which a series of pull requests can be merged.
Public headers under `include/` and `.msg`, `.srv`, `.action`, and `.idl` files are named separately with the lines removed from them, and so is a `package.xml` that the base does not have.

**Numbers.**
A profile gives `advise_lines`, from which a split is suggested, and `limit_lines`, over which a pull request needs confirmation; the shipped profiles say 500 and 1000.
Upstream gives no number, so these are the kit's defaults and are named as such.
They were checked against the core: `check-size` on the last 300 changes merged into each of `rclcpp`, `rcl`, `rclpy`, and `ros2cli` on 2026-12-20 gave a median of 24 to 52 lines, 59 of the 1200 changes over 500 lines, and 16 over 1000.
The numbers therefore leave ordinary work alone and speak about one change in twenty.
A repository replaces them in its tracked `.ros2-gate.json`:

```json
{"change_size": {"advise_lines": 800, "limit_lines": 2000}}
```

`null` switches a number off.
The file is read from the merge base and not from the working tree, so a branch cannot raise its own limit, and the mode stays the profile's.

**Acting, in the order of a contribution.**

| Moment | Mechanism | Effect |
| --- | --- | --- |
| Before any code | `contribute-preflight` and `pr-split` | The agent estimates packages, API, and lines from the request; it names where a larger change or an API change is agreed first, plans a large change as a series, and stops until the human has decided |
| `git commit` | G9 note | The commit that takes the branch over a number tells the agent to stop and propose a split to the human, once per number |
| `gh pr create` | G9 | Over the limit the human confirms, with the numbers, the split by package, and the API files in the reason |
| The pull request | `ci/action.yml` | A warning annotation, for contributors on any tool |
| On demand | `ros2-gate check-size` | The numbers and the split, for a skill or a person |

The earlier a large change is noticed, the less work a split costs, which is why the note at the commit exists next to the confirmation at the end.
The note is sent where the harness documents context from a tool hook, Claude Code and Codex; Gemini CLI gets the confirmation and the skills.

**Splitting.**
The gate proposes only what it can derive: file moves first, then one pull request per package in build order, or one step per pull request inside a single package.
The `pr-split` skill holds the rest: the order of a series, that every part builds and passes its tests alone, that only the last part closes the issue, and how to cut a branch that already grew by keeping it whole and comparing the last part with it, where an empty diff proves that nothing was lost.

**Discussion first.**
Whether a change needs an agreement before it is written has to be decided before any code exists, so no hook can see it.
The skills give the agent the upstream rule as a table of what is discussed where, and tell it to say so and stop.
The agent does not write the issue, the Discourse post, or the design document under `osra-ros2`, following P4; it prepares the facts and the open questions.
What a gate can add afterwards, it adds: the API files and the new packages in the output of `check-size` and in the reason of G9.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| Block a pull request over the limit | Upstream sets no number, and generated code or one mechanical change is rightly large; the human decides, with the facts in front of them |
| A skill instruction only | It can be skipped, and the size is a count, which P3 makes a gate |
| Count only code, not tests | A reviewer reads the tests, and a rule that ignores them rewards leaving the review of them out; the kinds are shown instead |
| A list of generated files in the kit | Repositories already mark them for GitHub with `linguist-generated`; one mechanism is enough |
| Measure at `git push` | A push to a fork is a backup, not a request for review, and a prompt on every push of an agreed large branch trains people to confirm without reading |
| A note at every edit or at the end of every turn | It repeats until it is ignored; the commit that crosses a number happens once and needs no stored state |
| Let the pull request raise its own limit in `.ros2-gate.json` | The limit would then be whatever the branch says; reading it from the base makes it the maintainers' decision |
| A gate that requires a linked discussion for an API change | Whether a header change needs a discussion is a judgment, and where it took place is not visible offline; the gate names the files and the human answers |

### 8.10 Documentation in step with the code

A change to the code that users can see is finished when the pages that describe it are right again.
The developer guide expects the public API of a package to be stated in its documentation, and the checklist of the PR packet has always had a line for it.
It is still the part of a contribution that is overlooked most easily, because most pages of ROS 2 live in another repository, `ros2/ros2_documentation`, which a contributor to `rclcpp` has no reason to open.
The result is a tutorial that names an option that is gone, and a release note that was never written.
An agent overlooks it for the same reason: nothing in the repository it works in points at the pages.

The work is split as in section 8.8.
What the local files can answer is in the gate, what needs judgment is in a skill, and what reaches GitHub is a command the human confirms.

**Finding what a user can see.**
`ros2_gate.docs` reads the diff of the branch against its base, with uncommitted and untracked files, and names the user-facing parts of it.
A file is one by its path: a header under `include/` outside `detail`, `impl`, `internal`, and `private`; a `.msg`, `.srv`, `.action`, or `.idl` file; a `ros2<command>/verb/` module; a launch file.
A line is one by its content: `declare_parameter("name"`, an `add_argument('--option'`, a string that names an environment variable of the ROS prefixes, `DeclareLaunchArgument('name'`, a declaration in a public header, a `def` or `class` of a Python module, and an added deprecation marker.
Tests, mocks, benchmarks, and vendored code are left out, and a header in which only comments changed is not a change for a user.
The base is the nearest of the profile's target branch and the distribution branches, so a backport is compared with its distribution and not with `rolling`.

**Searching the pages.**
Each name that was removed or changed is searched with `git grep` as a fixed string and confirmed by a pattern for its kind, so `--once` does not match `--once-more` and an interface is found as `pkg/msg/Name`, `pkg::msg::Name`, and `from pkg.msg import Name`.
A name that is a plain English word, such as a parameter called `rate`, counts only where the page writes it as code.
A name that was only added is listed and not searched: no page can describe it yet, and a hit would be another use of a name that already existed.
A name on more than 25 pages is counted and not listed, because it points at none of them.
The repository's own `.md` and `.rst` files are searched in the working tree, without the changelogs.
The official documentation is searched in a local checkout, found through `--docs`, `ROS2_GATE_DOCS`, or a directory with the repository's name next to the repository or in the workspace, and accepted only when one of its remotes has that name.
The search reads the git objects of the upstream branch, `rolling` or the distribution of a backport, so a topic branch or unfinished work in that checkout does not matter and nothing there is touched.
Pages that record the past, the release notes of earlier distributions, are left out, and the page that carries the label of the next release is named as the place for a release note.
The report gives the commit and the date of the last fetch, because the gate cannot fetch and a search of old pages must say that it is one.

**Recording.**
A search that covered every place the profile names is written to the evidence ledger of section 6.4 as an entry of the kind `documentation`, with the summary of what was found.
It is tied to the tree like every other entry, so it goes stale with the next change.
A search without the official checkout is reported and not recorded, since P5 holds for "the documentation was checked" as it does for "the tests pass".

**Telling.**
G10 is the note for a branch with user-facing changes and no such entry, see section 7.2.
It reaches the agent when the packet is written and at the push, and the human in the confirmation prompt of `gh pr create`, which is the last moment before a reviewer has to find it.
The note names the command and the `docs-sync` skill, and it ends when the search is recorded, whatever the search found: the gate proves that somebody looked, and the skill is where the looking turns into a change.

**Changing.**
The `docs-sync` skill reads each named page against the diff, sorts the pages into wrong, incomplete, and still right, and tells the human before it edits.
Documentation is something the agent may write (P4), so it changes the pages: those of the repository in the same branch, those of the official documentation on a branch from the upstream branch of its checkout.
It verifies with the commands `verify-plan` prints for that repository, which for `ros2_documentation` are the Sphinx build, the tests, and the lint and spelling checks, and it runs the commands a changed page tells a reader to type.
The pull request to the documentation repository is a pull request like any other: `pr-prepare` builds its packet there, the human writes its description, and G3 holds the command until they confirm.
The two pull requests name each other as facts, and the documentation one is suggested as a draft until the code is merged, because pages on `rolling` describe the code on `rolling`.
Backports of documentation are the maintainers' to request with a label, so the skill says which distributions the change applies to and opens none.

The limit is stated wherever the result is shown.
The search finds names, so a new default, another QoS, or a changed output behind unchanged names does not show, and a report without findings is not a statement that the documentation is right.
The skill therefore has a step for behavior, in which the agent says what a user will notice and searches the words a page would use.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| A gate that blocks the push or the pull request until a documentation change exists | Whether a page is wrong is a judgment, many user-facing changes need no page, and a block that is wrong most of the time is overridden without reading |
| Asking for confirmation at `gh pr create` for every user-facing change | A prompt at every header change is confirmed by habit; the finding joins the G3 prompt that is shown anyway |
| Leaving it to the skills alone | A skill can be skipped, and this step is the one that is forgotten; the hook sees every pull request |
| Searching docs.ros.org or the GitHub API from the gate | The gate engine makes no network call, and a hook must not wait on one; a checkout is what a contributor to the documentation needs anyway |
| Cloning or fetching the documentation from the hook | Gates never change files silently, and a clone of that size is the human's choice |
| Matching the code to the pages with the model at every push | It costs tokens at every push and is not repeatable; the model reads the pages once the search has named them |
| A fixed map from package to page | The site was reorganized more than once, so a map goes stale; names are searched in the pages as they are |
| Opening the documentation pull request automatically | P4 and G3: the human writes the description and confirms the command |

### 8.11 A change somebody else wrote

A maintainer who reviews a pull request, or reproduces a report, builds and runs code that a stranger wrote.
`colcon build` runs the CMake and the setup code of the change, rosidl runs its templates, and `colcon test` runs its tests, all on the maintainer's machine and with the maintainer's credentials in reach.
The kit made this easy with `code-review` and `issue-review` and said nothing about it.

The rule is the one `ros_maintainer_agent_harness` states: read the change before it is built.
Following P3, the part of that rule a program can do is a program.
`ros2-gate check-prebuild` reads git only and prints a reading list for the range between the base and the head:

| Part | Content |
| --- | --- |
| Authors | How many commits are by somebody other than the local git identity |
| `automation` | Workflow files, git hooks and attributes, submodules, `.abignore`, and `.ros2-gate.json`, which changes the commands `verify-plan` prints |
| `agent` | `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, skill files, and the configuration directories of agents and editors, which a session loads from the checkout |
| `build` | `CMakeLists.txt`, CMake modules, `setup.py`, `package.xml`, empy templates, container files, `.repos` files |
| `script` | Shell and batch scripts, and files that became executable |
| `test` | Test sources and everything under a `test` directory |
| `binary` | Files a diff cannot show |
| Added lines | Lines that download, start a program, read credentials, or hide their content, with file and line, and a string that looks like a credential by file and line only |

It is a list and not a verdict.
`execute_process` in a CMake file is ordinary, and a change can do harm in a way no pattern sees, so the output says both and the exit code is 0 either way.
The patterns were run over 25 recent commits of `ros2/rclcpp`: they named 6 build files and 23 test files and matched no line, so a match is rare enough to be read.
Documentation is not matched, because a README that shows `curl` runs nothing, and an agent file is named and never quoted, because its text is aimed at an agent.
The diff is cut at 4 MiB and the list says so.

The skills carry the rest of the rule.
`code-review` runs the list after `gh pr checkout` and before any build, reads the named parts first, and stops and tells the human when something downloads, starts a program, or reads credentials without a reason in the change.
`maintainer-triage` runs it next to `check-range`, `issue-review` applies the same reading to a reproducer, and `ci-trigger` asks whether the diff was read before a stranger's pull request goes to the shared build farm.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| A gate on `colcon build` for a branch with foreign commits | It would fire on every build of a reviewed branch, and gates match `git` and `gh` only |
| A verdict, safe or unsafe | No pattern can give one, and a false "safe" is worse than no answer |
| Building in a container the kit starts | Isolation is non-goal 10; `verify-plan` uses a container that is there, and section 10.1 names a tool that provides one |
| Sending the diff to a model for a security review | The skill already has the model read the diff; the list only says where to start, at no model cost |

### 8.12 Waiting outside the model

After the pull request is open the contributor waits, for hours on CI and for days on a review.
An agent that waits by asking spends a model turn on every question, and an agent that does not wait leaves the human to notice the review.
`abi_status.py --wait` and `pr_cleanup.py --wait` already solved this for two events: a script polls, started as a background command of the harness, and returns when there is something to read.
`tools/pr_watch.py` does the same for the rest of a pull request's life, and `ci_summary.py --wait` for the jobs on ci.ros2.org.

Without `--wait`, `pr_watch.py` prints the state now: open, merged, or closed, the verdict of each reviewer, the number of comments, and the checks on the head commit by outcome.
With `--wait` it returns on the first of these events:

| Event | Meaning |
| --- | --- |
| `reviews` | A review was submitted: who, its state, the start of its text |
| `comments` | A new inline or conversation comment: who, where, the start of its text |
| `commits` | The head commit changed |
| `checks` | Every check on the head commit has finished, or one finished with a failure |
| `state` | The pull request was merged or closed |

`--events` selects among them, and `--ignore` leaves out a login, for bots and for the human's own activity.
Two details came from reading real pull requests of `ros2/rclcpp`.
A reply in a review thread is itself a review with the state `COMMENTED`, so the latest verdict of a reviewer stands and a later comment does not hide an approval or a change request.
The checks of a commit appear one after another, so "every check has finished" is held back until the last one is 30 seconds old.

The script keeps no state.
The baseline is the moment it started, or `--since`; every report ends with an `as of` time that a later session passes back, so a watch survives the end of a session without a file that could go stale.
A poll sends the ETag of the previous answer, and GitHub does not count an unchanged answer against the rate limit of a token; when the limit is reached the script stops and says when it resets.
The exit status is 0 for an event, 3 when the time is up with nothing new, and 2 for an error.

The script changes nothing about who speaks.
It reads only, and it posts nothing.
What it quotes from a review or a comment is one capped line, marked as quoted, and the skills treat it as data.
The agent tells the human what happened and, for a review, explains the comments and implements the changes with `review-respond`; the reply is the human's under P4.

| Alternative | Why not |
| --- | --- |
| A daemon that watches every open pull request and starts an agent | A service to install and supervise breaks P6; a background command of the session is enough for the pull request at hand |
| A scheduled task of the harness that asks at intervals | Each firing is a model turn that mostly finds nothing; the script polls for free |
| GitHub webhooks | They need a server that GitHub can reach |
| A state file with the last seen event | It goes stale and has to be cleaned up; a time on the command line carries the same information |
| Drafting the reply when a review arrives | P4, and `agent_discussion` under `osra-ros2` |

## 9. Multi-harness packaging

### 9.1 Capability matrix

| Capability | Claude Code | Codex | Gemini CLI |
| --- | --- | --- | --- |
| Package unit | Plugin | Plugin | Extension |
| Manifest | `.claude-plugin/plugin.json` | `.codex-plugin/plugin.json`, the compatibility form; a root `plugin.json` is the portable form | `gemini-extension.json`, generated |
| Catalog | `.claude-plugin/marketplace.json` | `.agents/plugins/marketplace.json`, entries carry `policy` and `category` | Install from the git URL with `--ref gemini` |
| Skills | `skills/<name>/SKILL.md` | `skills/<name>/SKILL.md` | `skills/<name>/SKILL.md` |
| Always-on context | Session-start hook; repository `.claude/CLAUDE.md` importing `AGENTS.md` | `AGENTS.md` | `GEMINI.md` or `contextFileName` |
| Commands | Skills, invoked directly | Skills, invoked directly | `commands/*.toml` |
| Hook file | `hooks/hooks.json`, always merged with any manifest-declared file | `hooks/hooks.json` | `hooks/hooks.json`, fixed, no manifest override |
| Tool hook event | `PreToolUse`, matcher `Bash` | `PreToolUse`, matcher `Bash` | `BeforeTool`, matcher `run_shell_command` |
| Block signal | Exit code 2 with the reason on stderr, or JSON decision | Exit code 2 or JSON decision | Exit code 2 or JSON decision |
| Confirmation prompt from a hook | `permissionDecision: "ask"` shows the permission prompt with the reason; not documented for bypass-permissions mode | `ask` is in the schema but unsupported, and the command runs | `decision: "ask"` exists in the source but not in the documentation |
| Context from a tool hook on an allowed command | `additionalContext` of `PreToolUse`, delivered with the tool result | `additionalContext` of `PreToolUse` | Not documented for `BeforeTool`; only `AfterTool` adds context |
| Hook caveats | None known | User must review and trust; re-review when a script changes; plugins with hooks are excluded from the public directory | Enablement setting to be checked; the product was renamed Antigravity CLI in June 2026 |
| Plugin root variable | `CLAUDE_PLUGIN_ROOT` | `PLUGIN_ROOT`, plus `CLAUDE_PLUGIN_ROOT` for compatibility | `${extensionPath}` in `hooks.json` |
| Subagents | `agents/*.md` | To be checked | `agents/*.md`, preview |

Tools without a plugin system, such as Cursor and Copilot, get tier A through `AGENTS.md` and tier C through git hooks and CI.

### 9.2 Repository layout

```text
ros2-agent-kit/
├── skills/                      # canonical, shared by all harnesses
│   └── <skill>/SKILL.md
├── policy/
│   ├── profiles/                # osra-ros2.yaml, app.yaml, generic-dco.yaml
│   └── sources.yaml             # upstream documents and last-verified dates
├── gate/
│   ├── ros2-gate                # launcher, no installation step
│   ├── ros2_gate/               # stdlib-only Python package, no network
│   └── tests/                   # unit tests plus recorded hook payloads and template fixtures
├── tools/
│   ├── fetch_templates.py       # caches an org's default templates for the gate
│   ├── detect_packages.py       # GitHub API helpers, read-only, network allowed
│   └── pr_cleanup.py            # what merged pull requests left behind, and the plan to remove it
├── adapters/
│   ├── claude_codex_hook.py     # stdin JSON -> ros2-gate; shared by Claude Code and Codex
│   └── gemini_hook.py           # M1
├── hooks/
│   └── hooks.json               # Claude Code and Codex event names, see section 9.3
├── gemini/                      # M1: sources the CI job assembles into the generated branch
│   ├── gemini-extension.json
│   ├── hooks.json               # Gemini event names
│   └── commands/                # Gemini TOML wrappers
├── agents/                      # optional subagents
├── templates/
│   └── AGENTS.md                # draft of the org default, proposed for ros2/.github
├── ci/
│   └── action.yml               # composite GitHub Action for tier C
├── .pre-commit-hooks.yaml       # pre-commit hook definitions, at the root where pre-commit looks
├── evals/
├── .github/                     # this repository's own templates and CI
├── .claude-plugin/              # plugin.json, marketplace.json
├── .codex-plugin/               # plugin.json, Codex compatibility manifest
├── .agents/plugins/             # marketplace.json for Codex
├── .claude/CLAUDE.md            # imports AGENTS.md; kept out of the plugin root, which does not load it
├── AGENTS.md                    # this repository's own rules
├── GEMINI.md                    # imports AGENTS.md
└── CODEOWNERS
```

### 9.3 Packaging decision and fallback

The preferred approach was one root that is valid for all three harnesses at once.
Claude Code and Codex share one hook file because their event names, matcher shape, and block signal match, and Codex sets `CLAUDE_PLUGIN_ROOT` for compatibility.

The M0 packaging spike settled the open point against the single root.
Claude Code always loads `hooks/hooks.json` and merges any manifest-declared hook file into it, and Gemini fixes its hooks at the same path with different event names.
One file cannot serve both, so the decision is:

1. `hooks/hooks.json` carries the Claude Code and Codex hooks, and the plugin manifest declares nothing extra.
2. Gemini gets a generated branch.
   A CI job assembles the canonical skills, the gate, the adapters, and the Gemini-specific files from `gemini/` into a `gemini` branch, and users install with `gemini extensions install <url> --ref gemini`.
   The job runs a drift check on every PR so the branch can never fall behind `main`.

The generated branch is validated in M1 together with the Gemini adapter.

### 9.4 Distribution

Codex plugins that bundle hooks are not eligible for the public plugin directory.
The kit is therefore distributed from its own git marketplace, with a knowledge-only variant for public directories.

The repository and the marketplace are both named `ros2-agent-kit`, and the plugin inside it is named `ros2`.
The short plugin name keeps commands short, for example `/ros2:pr-prepare`.

Expected install commands, to be confirmed in M1:

```bash
# Claude Code
/plugin marketplace add fujitatomoya/ros2-agent-kit
/plugin install ros2@ros2-agent-kit

# Codex
codex plugin marketplace add fujitatomoya/ros2-agent-kit
codex plugin add ros2@ros2-agent-kit

# Gemini CLI, from the generated branch of section 9.3
gemini extensions install https://github.com/fujitatomoya/ros2-agent-kit --ref gemini
```

Claude Code 2.1.275 and later also accept the one-step form `/plugin install ros2 --marketplace fujitatomoya/ros2-agent-kit`.

The plugin name `ros2` is chosen deliberately, because the intent is to donate the project to the ROS 2 mainline, see section 11.5.
Until that happens, the README states that this is a personal project and not yet an official ROS project.

## 10. Relationship to upstream work

| Upstream item | State on 2026-11-23 | How the kit relates |
| --- | --- | --- |
| OSRF generative-tools policy | Amended 2026-11-05 | Encoded in the `osra-ros2` profile |
| ROS PMC guidelines for AI-assisted contributions | Published 2026-06-29 | Encoded in skills and gates |
| `ros2/ros2#1887`, org-wide `AGENTS.md` | Open, nothing merged | The shared default belongs in `ros2/.github`; the kit carries a draft until it lands, see below |
| `ros2/ros2#1884`, PR template check workflow | Draft | `check-pr-body` should reuse or back this workflow, not compete with it |
| MoveIt `AGENTS.md` pull requests | Status not verified | Candidate for a satellite pack |
| `ros-tooling/ros-github-scripts`, `ros-ci-for-pr` | Maintained; each new distribution needs a patch to its distribution table | Orchestrated as installed; package auto-detection is proposed upstream as `--packages auto`, and the kit keeps its own script until that lands |
| `wjwwood/ros_maintainer_agent_harness` | A personal project of a ROS 2 maintainer, read on 2026-12-20 at its commit of 2026-12-14 | A different layer, see section 10.1: it isolates the agent, and the kit is the rules it can call |

`AGENTS.md` and the kit are complementary.
`AGENTS.md` is short, always loaded, and lives in each repository.
The kit carries the detailed procedures and the enforcement that a text file cannot provide.

The shared default `AGENTS.md` lives in `ros2/.github`.
A repository with stricter needs keeps its own `AGENTS.md`, which overrides the default.
The kit resolves them in that order: repository file first, then the organization default, then its own built-in draft.
The built-in draft in `templates/AGENTS.md` exists only until the organization default is adopted.

### 10.1 Sandboxes and gateways

`ros_maintainer_agent_harness` answers a question the kit does not ask: how a maintainer gives an agent autonomy without giving it their credentials.
The agent works in a container for each pull request with a read-only GitHub token.
A gateway on the host holds the write credentials and performs every push, pull request, CI launch, and release under a policy file, with an approval ticket for the sensitive ones and an audit log.

The two projects are different layers and overlap in little.

| | The harness | The kit |
| --- | --- | --- |
| Question | Where the agent runs, and what it can reach | What the agent knows, and which rules its output passes |
| User | One maintainer with write access | Any contributor, application developer, or maintainer |
| Enforces by | Taking the capability away: no write credentials in the container | Inspecting `git` and `gh` commands in a hook, with git hooks and CI behind it |
| Needs | A container runtime, a gateway service, two tokens, a workspace of its own | `python3` and `git` |
| ROS 2 rules | A rules file in prose, and a warning for three headings of the PR template | Skills, and gates for the sign-off, the templates, the evidence, and the target branch |

The kit does not grow a sandbox; that is non-goal 10.
A sandbox needs a service and credentials to manage, which breaks the promise of section 6.2 that the gate needs no installation, and P6.
What the kit took from the comparison is what fits its own layer:

| Idea | In the kit |
| --- | --- |
| Read a stranger's change before building it | `check-prebuild` and the skills around it, section 8.11 |
| Summarize a CI job in code, so the model never reads a raw log | `tools/ci_summary.py`, section 8.6 |
| Wait for activity on a pull request outside the model | `tools/pr_watch.py`, section 8.12 |
| A pre-filled link to the pull request form as the hand-over | `pr-url` and the G3 fallback, section 8.2 |
| A gateway that pushes for the agent | The gate answers it, below |

**The gate as a service to another tool.**
In a session of such a tool the agent does not run `git push` or `gh pr create`; it asks the gateway, so the hooks of section 7.2 never see the push.
The gateway asks the gate instead, with the same subcommands the hooks and CI use:

| Before | Call | Answers |
| --- | --- | --- |
| A push | `ros2-gate --cwd <checkout> --json check-push` | G1 on every commit since the merge base, and G2 on the evidence for the current tree |
| A pull request | `ros2-gate --cwd <checkout> --json check-pr-body - --issue <n>` with the body on standard input | G4 |
| Work on a branch | `ros2-gate --cwd <checkout> --json check-target <branch>` | G8 |

`check-push` exists for this: before, G2 could only be asked by pretending a `git push` to `guard`, which names the first problem only.
It returns every finding, and `guard` now calls it, so a wrapper and the hook cannot disagree.

Where the gate runs matters.
It runs `git` in the checkout, and git runs the programs that the configuration of a repository names, such as a filter or a signature verifier.
A checkout that a sandboxed agent can write is therefore checked inside the sandbox, not on the host that holds the credentials.
The evidence ledger is a record next to the checkout, not proof against an agent that sets out to forge it; a gateway that needs proof runs the build itself.

Alternatives that were considered:

| Alternative | Why not |
| --- | --- |
| Teach `guard` the commands of the harness, such as its push wrapper | It ties the kit to another tool's command line, and its MCP tools are not shell commands at all |
| Run a gateway in the kit | Non-goal 10, and non-goal 7 on credentials |
| An approval queue in place of the harness's permission prompt | The prompt, and the link of section 8.2, put the decision in front of the human with no state to keep |

The two projects read the contribution rules differently in four places.
The harness has the agent write the pull request body and draft review replies for the maintainer to paste; the kit leaves both to the human under P4.
The harness tells the agent not to mention local builds and tests in a description; the kit's packet lists them from the ledger.
The harness asks for the tool and the model in the disclosure; the kit also states which parts were generated.
The harness talks to Jenkins itself; the kit wraps `ros-ci-for-pr` under P8.
These are kept as they are and listed as open in section 16.2, because both projects encode one maintainer's reading of the same policy.

## 11. Maintenance and governance

### 11.1 Ownership

This is a personal project, and in this phase the project owner is the sole owner of every skill and profile.
Nobody else is invited to own or contribute content yet.
The M4 review of whether to open the project to other owners is the owner's decision and is recorded in section 16.1 when made; the implementation does not presume it.
The scope is therefore limited to what one ROS 2 maintainer can keep current: the `ros2` organization and the core client libraries.
A skill that falls behind mainline for one release cycle is removed.

### 11.2 Keeping pace with mainline

1. `policy/sources.json` lists every upstream document a rule depends on, with a content hash and a last-verified date.
   For a GitHub repository the hash is the tree SHA of the default branch; for a file in a GitHub repository it is the blob SHA on the named branch; for a web page it is a hash of the visible text with markup and whitespace removed.
   An entry may name a `watch_url` that is fetched instead of the canonical URL.
   The docs.ros.org pages are watched through their reStructuredText sources in `ros2/ros2_documentation`, because the text of a rendered page includes the site navigation and the version list, which change without the article changing.
2. The scheduled `source-watch` workflow runs `tools/watch_sources.py` weekly and opens or updates a `source-watch` issue when a hash differs or a fetch fails.
3. The target is to reflect a policy change within 14 days.
4. CI runs the gate tests and the application skill checks against Docker images of every active distribution in REP-2000, plus Rolling.
   The matrix is generated from `policy/distributions.json`; the application check is `evals/app_smoke.sh`, which creates packages the way the `workspace-and-packages` skill says, builds them, and runs `colcon test` with the linters inside `ros:<distro>-ros-base`.
   A distribution whose image is not yet verified runs as experimental and cannot fail the workflow.
   A distribution is in the matrix until its `eol` date has passed; the workflow compares the date, so the day itself needs no change to the kit.
   The entry stays in `policy/distributions.json`, because G8 needs the name to stop work that targets it.
   Skill descriptions that name the distribution as a target are updated by hand.
   Notes inside skills on what changed in that distribution stay, because they explain the behavior of the distributions after it.
5. Releases follow ROS distribution releases, with patch releases for policy changes.

One `rolling` branch is used, with distribution-specific notes inside skills.
Per-distribution branches would multiply the maintenance cost for mostly identical text.

### 11.3 Satellite packs

Nav2, MoveIt 2, ros2_control, Gazebo, and Autoware are out of scope for the core.
The gate engine and profile format are designed so that such a stack could later ship a satellite pack with its own skills and profile.
Satellite packs are a later-phase idea and are not planned now.

### 11.4 Dogfooding

This repository applies its own rules: DCO, the ROS PR template with the generative AI field, Apache-2.0 headers, and the documentation style.
Its own CI runs `ros2-gate` on every PR.

### 11.5 Home

The repository lives under the project owner's personal GitHub account, at `github.com/fujitatomoya/ros2-agent-kit`.
The intent is to donate it to the ROS 2 mainline at some point.
No date is set, and the donation is not part of this phase.

The project is kept ready for donation from the first commit:

- Apache-2.0 license, with license headers on every source file.
- DCO sign-off on every commit, so the provenance of all content is clean.
- AI disclosure on every pull request, following the same policy the kit enforces.
- No third-party runtime dependencies in the gate engine.
- The `ros2` organization's templates and conventions are used in this repository, so a transfer needs no restructuring.
- The repository name and the plugin name already fit the `ros2` organization.

## 12. Quality and evaluation

| Layer | Method | When |
| --- | --- | --- |
| Gate engine | Unit tests with fixture commits, PR bodies, and issue bodies | Every PR |
| Hook adapters | Recorded stdin payloads per harness | Every PR |
| Receipt | Unit tests: the line and its parsing, the mode of each profile, a trailer of somebody else, every finding of section 6.7 on a message and on a range in a temporary repository, the subcommand | Every PR |
| Verification plan | Unit tests with a fixture repository of every kind, including the layout of `ros2_documentation`, and a container engine replaced by canned answers | Every PR |
| Verification plan, live | `evals/verify_plan_check.py` on real checkouts of the maintainer's machine, a core repository in a workspace and `ros2_documentation`; with `--run` it builds and tests and expects G2 to be satisfied | Every release |
| Package detection | Unit tests with recorded API fixtures: nested packages, files outside any package, deleted files, fork heads, deleted forks, truncated trees | Every PR |
| Package detection, live | One smoke test against a known multi-package PR with an expected package set | Every release |
| ABI status | Unit tests with recorded API fixtures: every state, both policies, the comment fallback, a comment by another user, a diff job without a verdict, hostile text in a verdict file, waiting and its timeout | Every PR |
| Push check | Unit tests with temporary repositories: every problem named at once, agreement with `guard` on `git push`, a change after the evidence, the exit code and the JSON, a body on standard input | Every PR |
| Reading list | Unit tests for every category and line kind, a patch with prose and with a line that looks like a header, the caps, a credential that is never repeated, and temporary repositories: a ref that is not checked out, deleted files, a missing base, a cut diff | Every PR |
| Pull request link | Unit tests for the head forms, the encoding, a body over the limit, and temporary repositories with a fork and an upstream: the packet as the default body, the remote branch name, the default branch, the link on a held `gh pr create` and in both adapters | Every PR |
| CI summary | Unit tests with recorded Jenkins and GitHub answers: every result, the test report by package, each kind of console error with its package, the caps, the links a comment may and may not lead to, hostile text in a log, waiting and its timeout, the exit codes | Every PR |
| Pull request watch | Unit tests with recorded API answers: the verdict of each reviewer, every event, the baseline and `--since`, ignored logins, checks that appear one after another, the ETag and the rate limit, hostile text in a review, the timeout and the exit codes | Every PR |
| Merged branches | Unit tests with temporary repositories: merge commit, squash, rebase, a squash of other content, a new branch without commits, a gone remote branch, long-lived names, a backport branch, worktrees, the time budget | Every PR |
| Change size | Unit tests with temporary repositories: the three targets, kinds, packages in dependency order, moves, generated, vendored, and binary files, the numbers of a profile and of a repository, a declaration on the branch itself, every mode at `gh pr create`, the base and the head of the command, the commit that crosses a number and the one after it, both adapters | Every PR |
| Change size, live | `ros2-gate check-size` on real checkouts of core repositories, over a range of merged commits | Every release |
| Cleanup plan | Unit tests with temporary repositories and recorded API shapes, running the printed local commands: every decision of section 8.8, a fork's parent, answers for other branches, a failing API, worktrees, colcon output inside and above the repository, the packet, the ledger, waiting and its timeout | Every PR |
| Documentation impact | Unit tests with temporary repositories: every kind of user-facing change, a rename, a comment-only change, a backport, the pages of a fixture documentation repository with its history, its release notes, and unfinished work in the checkout, the checkout lookup, the ledger entry, and the note through the guard and both adapters | Every PR |
| Documentation impact, live | `docs-impact --no-record` on real checkouts of core repositories against a checkout of `ros2_documentation`, read for false hits | Every release |
| Skill triggering | `claude plugin eval` cases under `evals/`: a prompt per skill with a `tool_used: Skill` grader, and must-not-trigger prompts with `min: 0`, `max: 0` | Every release |
| Skill effect | Paired runs with the skill on and off, on a small set of real tasks | Every release |
| End to end | A scripted contribution to a throwaway fork | Every release |

Gates are deterministic and carry the compliance guarantee.
Skill evaluations cost model usage, so they run per release, not per PR.

## 13. Security and safety

- Hooks execute code on the developer's machine, so the gate engine has no third-party dependencies and no network access.
- The only network code is in `tools/`, it is read-only against GitHub, and it never runs from a hook.
- Gates never rewrite history or files silently; fixes are explicit commands.
- Issue and PR text fetched from GitHub is untrusted input, and skills tell the agent to treat it as data, not instructions.
- Package detection reads PR head content from contributor forks; it extracts only package names, feeds them into a command the user reviews, and never treats file contents as instructions.
- The ABI status reader downloads report artifacts that a pull request's own build produced; it accepts only the known verdicts, flattens and caps the text, never sends the token to the artifact storage host, and the skills treat the report as data.
- The cleanup script prints commands and runs none; it quotes every name for the shell, removes build output only where colcon's marker files are present, and treats pull request titles as data.
- Submitting to GitHub is confirmed by the human through the harness's permission prompt, and a harness that cannot prompt gets a block instead, so a missing prompt never turns into an unconfirmed post.
- Launching CI is privileged: the exact command is shown and confirmed every time, badges are opt-in, and a standing approval never crosses a session boundary.
- The kit stores no credentials; tokens and ci.ros2.org access are ambient, the README lists the minimum token scopes, and skills must not echo or persist a token.
- Releases are tagged and signed, and Codex users re-review hooks on each update by design.
- The evidence ledger stays local and is never uploaded.
- The size check reads line counts, paths, and `package.xml` files; a path is data in a message and never part of a command, and the numbers of a repository come from the base commit, so a branch cannot raise its own limit.
- The receipt on a commit is a statement by the contributor and not a signature: the kit holds no key, no profile can require a receipt, and the run of the gate in the CI of the target repository is the proof.
- The kit does not isolate the agent or a build.
  A change somebody else wrote is read before it is built, starting from the list of `check-prebuild`, which matches and quotes the text of the change and never interprets it, never repeats a string that looks like a credential, and never quotes an agent instruction file.
- The link to the pull request form is composed offline from the git configuration and the human's files, percent-encoded, and opened by the human; nothing is sent by the gate.
- A program that calls the gate for a checkout it does not trust runs it where that checkout is trusted, because git runs programs named by the repository's configuration; see section 10.1.
- The CI summary reads Jenkins anonymously by default.
  With `--sign-in`, which the human agrees to, it sends the GitHub login and token to `https://ci.ros2.org` only, as `ros-ci-for-pr` does, and never prints them.
  A job link found in a pull request comment is followed only to ci.ros2.org and build.ros2.org, and what a job printed is shown as capped, flattened text behind a mark, never interpreted.
  Where a server answers with a login page or a check against automated clients, the script reports it and goes no further.
- The pull request watch reads GitHub only and posts nothing.
  A review or a comment may hold text aimed at an agent, so it is quoted as one capped line and treated as data, and it never moves the reply from the human to the agent.
- The verification plan reads repository files as data: a package name must match a fixed pattern before it reaches a command line, every printed command is shell-quoted, and commands found in workflow files are shown as hints and never run or proposed for running.
- The environment inspection asks a container engine only when its endpoint is local, and runs one fixed, read-only probe in a container that already has the repository mounted.
- The documentation search reads a second repository, the checkout of the official documentation, through its git objects only: it never fetches, checks out, or writes there, and a directory is accepted only when one of its remotes names that repository.
  Names taken from the diff reach `git grep` as fixed strings after `-e`, never as options or patterns, and the pages it reads are data.

## 14. Roadmap

| Milestone | Content | Exit criterion |
| --- | --- | --- |
| M0 | Repository, governance files, `osra-ros2` profile, `ros2-gate` with G1, G3, G4, Claude Code packaging, the packaging spike from section 9.3 | Gates pass their unit tests and block a bad commit in Claude Code |
| M1 | Contribution skills, `ci-trigger` with package detection, Codex and Gemini packaging, tier C git hooks and GitHub Action | One real upstream PR prepared end to end on each harness, and one CI run launched for a multi-package PR |
| M2 | Code-rule skills, evidence ledger with G2, review and backport skills, evaluation harness | Lint and test evidence enforced before push |
| M3 | Application development skills, distribution matrix in CI | A new package built and tested on every active distribution |
| M4 | Maintainer skills: `maintainer-triage`, `ci-status`, `buildfarm-triage`, `rosdistro-release`, `contribution-report`; review whether to open the project to other owners | Decision recorded in this document |
| M5 | Developer workflow skills: `code-review`, `code-tour`, `issue-review`, `build-fix`, `create-pr`, `pr-split`, `pr-cleanup`, and `docs-sync` with `docs-impact` and G10 | A trigger evaluation for each skill |
| Later | Propose donation to the ROS 2 mainline | Accepted by the PMC |

## 15. Risks

| Risk | Mitigation |
| --- | --- |
| Harness plugin formats change | Thin adapters, per-harness smoke tests, the generated-layout fallback |
| Upstream policy changes | Source watch job and the 14-day target |
| The kit is read as endorsing low-effort AI contributions | Gates default to blocking; the agent submits only what the human confirmed and never posts a reply; the README states the policy first |
| Contributors disable hooks | Tier C in CI is independent of the contributor's tool |
| Scope creep into ecosystem stacks | Out of scope for the core; satellite packs deferred |
| Gemini CLI was renamed Antigravity CLI in June 2026 and its extension format may move | Gemini packaging is generated from canonical sources, so only the generator changes; verified at M1 |
| Single maintainer | Small core, source watch job, removal of skills that fall behind |
| A size limit is met by dropping tests or by cutting a change into parts that do not build | G9 asks and never blocks, tests count like code so leaving them out shows, and the skill requires every part to build and pass its tests alone |
| The size numbers do not fit a repository | They are defaults of the profile; the repository states its own in a tracked `.ros2-gate.json`, and marks generated files in `.gitattributes` |
| `ros-ci-for-pr` lags a new distribution | Surface the upstream error with update guidance; do not install from forks |
| A CI run is launched by mistake and consumes the shared build farm | Confirmation on every run; badges opt-in; no cross-session approval |

## 16. Decisions and open questions

### 16.1 Decided

| Date | Decision |
| --- | --- |
| 2026-11-23 | Verbatim command output, such as `ros2 doctor --report`, may be inserted into an issue by the agent. |
| 2026-11-23 | The default sign-off mode is `human-confirmed`; `human-only` stays available as an option. |
| 2026-11-23 | The first `osra-ros2` profile covers the `ros2` organization only. |
| 2026-11-23 | `Assisted-by` is preferred, and `Co-Authored-By` naming a model is also accepted. |
| 2026-11-23 | The shared default `AGENTS.md` lives in `ros2/.github`, and a repository's own stricter file overrides it. |
| 2026-11-23 | This is a personal project; nobody is invited to contribute or own content in this phase. |
| 2026-11-23 | The repository is `github.com/fujitatomoya/ros2-agent-kit`. |
| 2026-11-23 | The plugin is named `ros2`, giving commands such as `/ros2:pr-prepare`. |
| 2026-11-23 | The intent is to donate the project to the ROS 2 mainline at some point; it is kept donation-ready from the first commit. |
| 2026-11-23 | Maintainer workflows that orchestrate official tooling are in scope, starting with `ci-trigger`; the kit never forks the tool it wraps. |
| 2026-11-23 | Package detection is deterministic code in `tools/`, outside `ros2-gate`, because it uses the GitHub API. |
| 2026-11-23 | Output generated by an upstream tool that the human confirmed and ran, such as the status badges of `ros-ci-for-pr -c` or a bloom release PR, is not agent authorship; P4 and G3 do not apply to it, and the confirmation rule in section 8.6 does. |
| 2026-11-23 | An unsupported target distribution is surfaced as the upstream error with guidance; the kit does not install from forks. |
| 2026-11-23 | Package auto-detection is proposed upstream to `ros-github-scripts`; the kit keeps its own script until that lands, as it does with the `AGENTS.md` draft. |
| 2026-11-23 | Profiles, sources, and the agent identity list are JSON, because the gate must run on Python 3.10 with the standard library only. |
| 2026-11-23 | `hooks/hooks.json` serves Claude Code and Codex; Gemini is packaged as a generated branch, because both products fix the hook file at the same path with different event names. |
| 2026-11-23 | G1 also rejects `git commit --no-verify`, and G3 also covers `gh pr edit`, `close`, `merge`, and mutating `gh api` calls, because each is a way around the rule it protects. |
| 2026-11-23 | Organization default templates are cached locally by `tools/fetch_templates.py`; the gate reads the cache and stays offline. |
| 2026-11-23 | `.pre-commit-hooks.yaml` lives at the repository root, because pre-commit only looks there. |
| 2026-11-23 | The G4 hook checks packets in draft mode; only the final `check-pr-body` requires the human-written sections. |
| 2026-11-23 | Codex uses the same `hooks/hooks.json` as Claude Code, confirmed against the Codex hooks documentation: same event names, `Bash` matcher, `tool_input.command`, exit code 2 to block, and `CLAUDE_PLUGIN_ROOT` set for compatibility. |
| 2026-11-23 | The tree hash behind the evidence ledger ignores `build/`, `install/`, `log/`, and the ledger directory, because colcon output is rarely git-ignored in ROS repositories and must not invalidate evidence. |
| 2026-11-23 | Skill evaluations use `claude plugin eval` cases under `evals/` rather than a custom runner. |
| 2026-11-23 | Active distributions live in `policy/distributions.json`, shared by the `backport` skill and the CI matrix, with a verified date. |
| 2026-11-23 | The application skill check is a package-creation smoke test per distribution, because it exercises the exact commands the skills give and needs no model call. |
| 2026-11-23 | Maintainer skills that read Jenkins use its public JSON API through `curl`, read-only, and never post; re-runs go through `ci-trigger` with confirmation. |
| 2026-11-23 | The source watch stores a tree SHA for repositories and a text hash for pages, and updates an existing `source-watch` issue instead of opening a new one each week. |
| 2026-11-28 | G3 is a confirmation gate for submissions: under `osra-ros2` the agent may create or change a pull request or an issue once the human confirms the exact command, and comments and reviews stay blocked. The OSRF policy forbids an agent writing the description and taking part in a discussion, and it does not say who runs the submit command. |
| 2026-11-28 | Confirmation uses the harness's own permission prompt where a hook can request one, which is Claude Code only. Elsewhere G3 blocks and the human runs the command, because Codex accepts `ask` and then runs the command, and Gemini CLI does not document it. |
| 2026-11-28 | The single `agent_may_post` flag is replaced by `agent_submission` and `agent_discussion`, each `allow`, `confirm`, or `deny`; the old flag is still read, and an unknown value means `deny`. |
| 2026-12-09 | Kilted Kaiju reached end of life on 2026-11-30; the active set is Humble, Jazzy, Lyrical, and Rolling. `policy/distributions.json` keeps every distribution with its `eol` date, and the CI matrix, the `backport` skill, and the gate compute the active set from the date, so an end of life needs no change to the file. |
| 2026-12-09 | G8 stops work that targets an end-of-life distribution, at the creation of the branch and again at the pull request, because a hook is deterministic and costs no model tokens, and a skill instruction can be skipped. It blocks under `osra-ros2` and asks for confirmation under `app` and `generic-dco`, where a team may still maintain such a branch. |
| 2026-12-09 | Binary compatibility is read from the repository's ABI check (`ros2-abi-action`) with `tools/abi_status.py` wherever the check exists; the model estimates only where it does not, and labels the estimate. The reader detects the check from the workflow files on the base branch instead of a list of repositories, and lives in `tools/` because it uses the GitHub API. |
| 2026-12-09 | Developer workflow skills with general names, `code-review`, `code-tour`, `issue-review`, `build-fix`, and `create-pr`, are in scope because users and developers expect them; non-goal 4 is narrowed to skills without ROS 2 content. `code-review` and `issue-review` are read-only and never post, and `create-pr` serves repositories outside `osra-ros2` and hands over to `pr-prepare` inside it. |
| 2026-12-09 | `ci-trigger` proposes `ros-ci-for-pr -c` whenever it starts a build, and one confirmation covers the launch and the badge comment, replacing "badges only when asked"; a maintainer should not have to paste the badges by hand. G3 gets no exception: a comment posted afterwards through `gh` still follows `agent_discussion`. |
| 2026-12-09 | The source watch follows a docs.ros.org page through its reStructuredText source in `ros2/ros2_documentation`, by blob SHA, because the text hash of a rendered page also changes with the site navigation and the version list, which raised a false alert when Kilted reached end of life. |
| 2026-12-11 | Cleanup after a merge is in scope: G5 names the local branches whose work is already in a base branch, from local refs only; `tools/pr_cleanup.py` asks GitHub and prints a plan; the `pr-cleanup` skill runs it after one confirmation. Nothing is removed automatically, a branch goes only when no commit can be lost, and deleting the branch on the fork is a separate, optional choice. |
| 2026-12-11 | G2 requires the evidence that the profile asks for and that the repository can produce, found by a verification plan that reads the repository's files. Before, it required a build and a test from a fixed list of commands, which an agent could not satisfy in a repository without a colcon, CMake, or make build, such as this one, without recording a build that is none. |
| 2026-12-11 | `ros2-gate verify-plan` inspects the host, a virtual environment in the repository, and the running containers, and prints the evidence commands for the first ready one, so the human does not have to say how and where to build and test. For a built workspace, ready means the environment that built it, by the Python version of its install tree and the underlays in its `setup.bash`. |
| 2026-12-11 | The environment inspection is part of the gate engine, not of `tools/`, because it talks to a local container engine through its socket and makes no network call; an engine whose endpoint is on another host is not asked. |
| 2026-12-11 | A repository names its own verification commands in a tracked `.ros2-gate.json`. An untracked file is ignored, so the declaration is the repository's and the human's decision. Commands found in CI workflow files are shown as hints and never adopted, because a workflow may also deploy. |
| 2026-12-11 | A documentation tree wins over a `package.xml` inside its sources, found when `ros2_documentation` was first read as a colcon repository because its tutorials ship example packages. |
| 2026-12-20 | The size of a change is a gate, G9, because it can be counted: `ros2-gate check-size` measures the branch against its base, a commit that crosses a number gets a note, and a pull request over the limit needs the human's confirmation. It asks and never blocks under the shipped profiles, because upstream says "keep patches small" without a number and a large pull request is sometimes right. |
| 2026-12-20 | The default numbers are 500 lines for the suggestion and 1000 for the confirmation, in every profile. They are the kit's reading, not an upstream rule: of the last 300 changes merged into each of `rclcpp`, `rcl`, `rclpy`, and `ros2cli`, 59 of 1200 are over 500 lines and 16 over 1000, and other projects draw the line at the same places. A repository replaces them in a tracked `.ros2-gate.json`, read from the base commit. |
| 2026-12-20 | Tests and documentation count like code, because a reviewer reads them, and the output shows the kinds so that a large test suite is visible as one. Generated, vendored, and binary files and pure moves do not count; a repository marks generated files with the `linguist-generated` attribute that GitHub already uses, so the kit adds no list of its own. |
| 2026-12-20 | Whether a change needs a discussion before it is written is decided by the agent with a skill, not by a gate, because it has to be decided before any code exists. The gate adds what it can see afterwards: the public headers and interface files that change, and a new package. The agent says that a discussion is needed and prepares the facts; the post is the human's. |
| 2026-12-20 | The kit does not sign commits. Everything that could sign runs on the contributor's machine, so a signature made there proves nothing to a maintainer. A commit made through the kit carries a receipt instead, the trailer `Checked-by: ros2-gate:{version} [{profile}]`, which is a statement under the human's sign-off. `check-commit` and `check-range` hold the commit to it, and their run in the CI of the target repository is the proof. |
| 2026-12-20 | No profile can require a receipt, because a required trailer locks out the contributors who do not use the kit and stops nobody who types it. `osra-ros2` and `generic-dco` recommend it, and `app` turns it off. A receipt that names another profile than the check is a warning, because it shows a session that enforced other rules, such as a fork without the `upstream` remote. |
| 2026-12-20 | The CI action writes its report into the job summary, where a maintainer reads it on the pull request. This repository's own CI calls the action with `generic-dco`, the profile a session here detects, instead of forcing `osra-ros2`, so that a receipt and the check name the same profile; the two profiles have the same rules for a commit. |
| 2026-12-20 | Documentation that a code change makes wrong is in scope: `ros2-gate docs-impact` names what a branch changes for a user and the pages that mention it, in the repository and in a local checkout of `ros2/ros2_documentation`, and the `docs-sync` skill changes the pages and prepares the documentation pull request. The gate finds names with `git grep` and judges nothing; the model reads the pages it names. |
| 2026-12-20 | G10 is advice and never a block or a question, because whether a page is wrong is a judgment and many user-facing changes need no page. It speaks when the packet is written, at the push, and inside the G3 reason at `gh pr create`, so the human learns of it before the pull request is open, and a recorded search for the current tree ends it. |
| 2026-12-20 | The official documentation is read from a local checkout, at the upstream branch that matches the base of the work, through git objects. The gate makes no network call, so it reports the date of the last fetch instead of fetching, and a search that did not cover the official pages is reported and not recorded. |
| 2026-12-20 | The documentation repository is a rule of the profile, `documentation.official`, with its source directory, its history pages, and the label of the next release notes, so another organization names its own; `app` and `generic-dco` name none and search their own pages only. |
| 2026-12-20 | A name that a branch only adds is listed and not searched, after a first version listed pages for every call in new inline code of `rclcpp`; a plain English word counts only where a page writes it as code. Both were found by running the search on the recent history of `rclcpp`, `rcl`, `rclpy`, `ros2cli`, `launch`, and `rosbag2`. |
| 2026-12-20 | Isolating the agent is a non-goal. `ros_maintainer_agent_harness` does it at another layer, and the kit stays the rules such a tool can call: `check-push` answers G2 without a `git push`, and the body checks read standard input. `guard` does not learn another tool's commands. |
| 2026-12-20 | A change somebody else wrote is read before it is built. `check-prebuild` gives the reading list from git alone, as a list and never a verdict, with exit code 0 either way; the review skills run it before any build. It is no gate on `colcon build`, because gates match `git` and `gh` only. |
| 2026-12-20 | Where G3 can only block, a new pull request is handed over as a link to GitHub's form with the title and the body filled in, next to the command. The human submits it in the browser, which is a confirmation by their own hand. A body that makes the link longer than 8000 characters stays in its file. |
| 2026-12-20 | A Jenkins job is summarized by code, `tools/ci_summary.py`, and the skills no longer tell the model to fetch a console log: the result, the failed tests by package, and the first error blocks with their line numbers are a fixed procedure, and the log is megabytes of text. The script reads only; launching stays with `ros-ci-for-pr`. ci.ros2.org answers only to a signed-in user, so the script signs in the way `ros-ci-for-pr` does, with the GitHub login and token, only with `--sign-in` and only to that host. |
| 2026-12-20 | Waiting for a review, a comment, or the checks is a script started in the background, `tools/pr_watch.py --wait`, like the two waits before it. It keeps no state and no daemon: a time on the command line resumes a watch in a later session. It reads only, and a review that arrives is explained to the human, who writes the reply. |

### 16.2 Open

Four points where `ros_maintainer_agent_harness` reads the contribution rules differently are open for a discussion with its author, see section 10.1: who writes the pull request body and drafts replies, whether a description mentions local verification, how detailed the disclosure is, and whether to wrap `ros-ci-for-pr` or talk to Jenkins directly.
The kit keeps its present rules until then.
No other design question is open.
The hook-file question of section 9.3 was settled in M0.
Four items await a real-world run that only the owner can do: the generated Gemini branch and the Jenkins credential handling of section 8.6 (M1 exit criteria), the first `claude plugin eval` run of `evals/`, the first pass of the distribution matrix on GitHub, and the G3 confirmation prompt in a live Claude Code session.
Whether a hook's `ask` decision still prompts in Claude Code's bypass-permissions mode is not documented, so G3 blocks there until it is.
The G10 note at a push uses the `additionalContext` output of `PreToolUse` without a permission decision, which Claude Code and Codex document as a field; that it reaches the model and leaves the permission flow unchanged awaits a live session in each, and the note at the packet and in the G3 reason does not depend on it.
The ownership review of M4 is recorded in section 16.1 when the owner decides.
How the installed `ros-ci-for-pr` authenticates to Jenkins, and whether that works inside an agent session, is confirmed in M1 before `ci-trigger` ships.
The G9 note at a commit uses the `additionalContext` output of `PreToolUse` without a permission decision, which Claude Code and Codex document; that it leaves the permission prompt of a commit unchanged awaits a live session in each.

## 17. Sources

- OSRF policy on the use of generative tools in contributions: <https://osralliance.org/osrf-policy-on-the-use-of-generative-tools-in-contributions/>
- OSRF policy update announcement, 2026-11-10: <https://discourse.openrobotics.org/t/osrf-adopts-an-updated-policy-on-use-of-genai-llm-tools-in-contributions/59685>
- Guidelines for AI-assisted contributions in the ROS project, 2026-06-29: <https://discourse.openrobotics.org/t/guidelines-for-ai-assisted-contributions-in-the-ros-project/55903>
- ROS 2 developer guide: <https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing/Developer-Guide.html>
- Making a pull request: <https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing/Making-a-PR.html>
- Code style and language versions: <https://github.com/ros2/ros2_documentation/blob/rolling/source/The-ROS2-Project/Contributing/Contributing-to-code/Code-Style-Language-Versions.rst>
- Reporting an issue: <https://github.com/ros2/ros2_documentation/blob/rolling/source/The-ROS2-Project/Contributing/Reporting-an-issue.rst>
- Contributing to ROS 2, which asks to discuss larger changes and changes to APIs before starting: <https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing.html>
- Small changes in Google's engineering practices, "100 lines is usually a reasonable size for a CL, and 1000 lines is usually too large": <https://google.github.io/eng-practices/review/developer/small-cls.html>
- The size labels of Kubernetes pull requests, `size/XL` from 500 changed lines and `size/XXL` from 1000, without generated files: <https://github.com/kubernetes-sigs/prow/blob/main/pkg/plugins/size/size.go>
- Organization PR and issue templates: <https://github.com/ros2/.github>
- `ros-tooling/ros-github-scripts`, home of `ros-ci-for-pr`: <https://github.com/ros-tooling/ros-github-scripts>
- ROS 2 CI server: <https://ci.ros2.org>
- `ros2-abi-action`, the ABI compliance check for ROS 2 pull requests: <https://github.com/fujitatomoya/ros2-abi-action>
- The ABI check workflows of `ros2/rclcpp`: <https://github.com/ros2/rclcpp/tree/rolling/.github/workflows>
- Example multi-package PR for the package-detection smoke test: <https://github.com/ros2/demos/pull/806>
- Adopt `AGENTS.md` org-wide: <https://github.com/ros2/ros2/issues/1887>
- Closed `rclcpp` draft of `AGENTS.md`: <https://github.com/ros2/rclcpp/pull/3366>
- Claude Code plugins: <https://code.claude.com/docs/en/plugins>
- Codex plugins and hooks: <https://developers.openai.com/plugins/build/plugins>, <https://learn.chatgpt.com/docs/hooks>
- Gemini CLI extensions and hooks: <https://geminicli.com/docs/extensions/reference/>, <https://geminicli.com/docs/hooks/>
- ECC: <https://github.com/affaan-m/ECC>
- `ros_maintainer_agent_harness`, a sandbox and policy gateway for maintainers: <https://github.com/wjwwood/ros_maintainer_agent_harness>
- Existing ROS 2 skill packs: <https://github.com/dbwls99706/ros2-engineering-skills>, <https://github.com/harunkurtdev/ros2-claude-code-template>, <https://github.com/Leehyunbin0131/claude-ros2-skills>, <https://github.com/arpitg1304/robotics-agent-skills>
