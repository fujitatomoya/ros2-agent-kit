---
name: pr-split
description: >
  Keep a ROS 2 change small enough to be reviewed: measure the branch with ros2-gate
  check-size, decide whether an issue, a ROS Discourse thread, or a design document has to
  come before the code, plan a large change as a series of small pull requests in package
  dependency order, and split a branch that already grew too large. Use whenever a change is
  or will be large, the user plans a new feature, a redesign, or an API change, asks whether
  a change is too big or needs a discussion or a design first, asks to split, break down, or
  restructure a pull request or a branch, or gate G9 reports the size of the change.
---

# Small pull requests, and discussion before a large change

A pull request of thousands of lines takes more time than a maintainer can give it, so it waits or is closed.
A large design or an API change that nobody agreed to is rejected after the work is done.
Both are avoided before the code is written, and this skill says how.

## 1. Measure

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" check-size
```

It compares the working tree with the base branch and prints the changed lines, by kind and by colcon package in the order the packages build.
Add `--head HEAD` to count only what is committed, and `--base <ref>` for another base.

- Added and removed lines both count, in code, tests, and documentation.
- A file that only moved, a binary, a lock file, a vendored directory, and a file that `.gitattributes` marks `linguist-generated` do not count.
- The profile gives two numbers, 500 and 1000 lines in the shipped profiles: from the first a split is suggested, and over the second gate G9 asks the human to confirm `gh pr create`.
  A repository states its own numbers in `.ros2-gate.json`, see section 6.
- A note names the public headers and the `.msg`, `.srv`, `.action`, and `.idl` files that change, and a package that is new.

G9 also adds a note to the commit that takes the branch over a number.
When you see it, stop adding to the branch and tell the human the numbers and the split you propose.

## 2. Before any code: does it need a discussion first

Estimate the change from the request: which packages, which public API, how many lines.
Then say where it has to be agreed before you write it.

| The change | Before the code | Source |
| --- | --- | --- |
| A bug fix or a small change | An issue in the repository that tracks it | Developer guide |
| A larger change, or a change to an API | The issue, and a thread on [ROS Discourse](https://discourse.openrobotics.org/c/ros/111) | Contributing to ROS 2 |
| A new feature, a new package, or a redesign | An issue with success criteria, and a design document in `ros2/design` or a REP when the discussion recommends one | Developer guide |
| A change to the RMW API | The same, plus the tier 1 RMW implementations in the plan | Developer guide |
| Your own project (`app` profile) | What your team uses; an issue with the plan is enough | |

Rules:

- Say it plainly and stop: "this changes the public API of `rclcpp::Node` and touches 3 packages, so it needs an agreement on the issue before I implement it".
  Do not implement first and ask afterwards.
- You do not write the issue, the Discourse post, or the design document where the profile reserves them for the human (`osra-ros2`).
  Give the human the facts to put in: the packages and files involved, the API before and after, the alternatives you see, and the open questions.
  `issue-report` prepares the issue itself.
- A small prototype helps a discussion.
  When the human wants one, keep it on a draft pull request and say in the summary that it is for feedback, not for merging.
- `contribute-preflight` checks that an existing issue is open, current, and agreed; an API change on a released distribution follows `api-abi-stability`.

## 3. Plan the series

Show the human the list before you write code: one line per pull request with what it does, the packages, and what it depends on.
Each pull request builds and passes its tests on its own on the target branch, and brings its own tests and documentation.

Order the parts like this:

1. File moves and renames, alone, so the diff of the next part shows only real changes.
2. Refactoring that keeps the behavior, with the existing tests unchanged as the proof.
3. Interface definitions and API additions, before any code that uses them.
4. One pull request per package in the order the packages build, which `check-size` prints; an interface package comes before the library, and the library before its users.
5. The new behavior, one step per pull request.
6. A deprecation or a removal of the old API last, following `api-abi-stability`.

Rules:

- A mechanical change, such as a rename across many files or a reformat, goes in a pull request of its own, and the commit message gives the command that produced it.
- A pull request that adds code nothing uses yet says so and links the issue that holds the plan.
- Only the last pull request of the series carries `Fixes #<n>`; the others refer to the issue without closing it.
- A change that must land in several repositories at once is one pull request per repository, each naming the others; `ci-trigger` runs CI on all of them together.

## 4. Split a branch that already grew

Nothing is lost when you keep the large branch and build the parts next to it.

```bash
git branch <topic>-full                       # the whole change, kept until everything is merged
git switch -c <topic>-1-<what> <base>         # the first part starts from the base branch
git checkout <topic>-full -- <paths>          # take whole files or a whole package
git cherry-pick <commit>                      # or a commit that is already one clean step
```

For each part:

1. Take the files of this part, and edit out what belongs to a later part.
2. Build and test this branch alone, recorded with `ros2-gate run` (`lint-and-test`).
3. Commit with the `commit` skill, and measure with `check-size`.
4. Start the next part from this one when it depends on it, else from the base branch.

When the last part is done, compare it with the whole:

```bash
git diff <topic>-full <last-part>
```

An empty diff proves that the parts together are the original change.

Open the first part with `pr-prepare` or `create-pr`.
A pull request from a fork can only target a branch of the upstream repository, so a part that depends on an earlier one waits as a local branch, or as a draft that names what it depends on, until the earlier one is merged.
Then rebase it onto the base branch; a branch that is not under review yet may be rebased.

## 5. When a large pull request is right

Some changes cannot be cut: generated code, an imported library, one mechanical change across the tree, a new package whose parts do not build alone.
Then the human confirms at G9, and says in the description, in their own words, why it is one pull request and how to review it.
Do not hide lines to get under the number, and do not drop tests to get there either.

## 6. The numbers of a repository

A repository whose maintainers want other numbers states them in the `.ros2-gate.json` it tracks:

```json
{"change_size": {"advise_lines": 800, "limit_lines": 2000}}
```

`null` switches a number off.
The file is read from the base branch, so a pull request cannot raise its own limit, and adding it is a decision for the maintainers.
Generated files are marked in `.gitattributes` with `linguist-generated`, which also collapses them in the diff on GitHub.
