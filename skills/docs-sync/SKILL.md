---
name: docs-sync
description: >
  Keep the documentation in step with a change to the code: find the pages that a branch makes
  wrong or incomplete, in the repository itself and in the official ROS 2 documentation
  (ros2/ros2_documentation, docs.ros.org), tell the human what has to change, make the
  documentation change, verify it with the documentation build, and prepare its pull request.
  Use whenever a branch changes what users see, such as a public header or API, a message,
  service, or action definition, a ros2 command or option, a parameter, an environment variable,
  a launch file, a default, a deprecation, or a removal, and before the pull request is
  prepared; when the user asks whether the documentation, a tutorial, or the release notes must
  change for a code change, or asks to update docs.ros.org for it; and when ros2-gate reports
  G10.
---

# Documentation in step with the code

A change to the code is finished when the pages that describe it are right again.
Those pages are easy to forget, because for ROS 2 most of them live in another repository, `ros2/ros2_documentation`, which builds docs.ros.org.
You find them, you tell the human, and the human decides; then you change them, verify the change, and prepare its pull request.

## 1. Find what the branch changes for a user

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" docs-impact
```

It reads the diff of the branch against its base, uncommitted work included, and prints:

- what a user can see in the change: public headers, interface definitions, `ros2` commands and their options, parameters, environment variables, launch files and their arguments, public Python names, and new deprecations;
- the pages that mention a name that was removed or changed, with line numbers, in the repository itself and in the official documentation;
- the names that are new, which no page describes yet;
- the release notes page of the next distribution.

The official documentation is read from a local checkout, at the branch that matches the base of your branch: `rolling`, or the distribution branch for a backport.
The checkout is found through `--docs <directory>`, the `ROS2_GATE_DOCS` environment variable, or a `ros2_documentation` directory next to the repository or in the workspace.
When there is none, ask the human where theirs is, or clone one after they agree:

```bash
git clone https://github.com/ros2/ros2_documentation.git ../ros2_documentation
```

The gate makes no network call, so the fetch is yours; do it before the search, and again when the report says the checkout is old:

```bash
git -C <checkout> fetch --all --prune
```

A search of every place the profile names is written to the evidence ledger for the current tree.
That entry is what ends the G10 note, and what the pull request packet can quote.
The note comes back after the next change to the tree, and the search is fast, so run it again then.

## 2. What the search cannot see

It finds names, not meaning.
A change that keeps every name is invisible to it: a new default value, another QoS, a unit, an order of calls, an error that is now returned, a command that prints something else.
For those, say in one sentence what a user will notice, and search for the words a page would use:

```bash
git -C <checkout> grep -n -i -e "<word>" origin/rolling -- source
```

A name on too many pages is counted and not listed; search it together with a second word.
A report with no user-facing change is a statement about names only, so do not turn it into "the documentation needs no change" without this step.

## 3. Read the pages and judge

Read every page the report names at the lines it gives, next to the diff.

```bash
git -C <checkout> show origin/rolling:<path>
```

Sort what you find into three groups:

- wrong after this change: a signature, an option, a parameter, a command, or an output that no longer exists or behaves differently;
- incomplete after this change: a list of options or parameters that now lacks one, or a tutorial step that the new feature replaces;
- still right: the page mentions the name and what it says holds.

New features, behavior changes, deprecations, and removals also belong in the release notes of the next distribution, the page the report names; it has a section for new features and one for changes since the last release.
A deprecation states what replaces the old name.
A fix that is backported to a released distribution usually needs no release note; see `backport`.

## 4. Tell the human before you change anything

Report in a few lines:

- what changes for a user;
- each page and line that is wrong or incomplete, and what no longer holds there;
- what is new and described nowhere;
- what you propose: a change in this branch for pages of this repository, and a separate pull request to `ros2/ros2_documentation` for the official pages.

Say it as plainly when you found nothing to change, with the reason.
Say "the documentation was not checked" when the search did not run, or did not cover the official documentation; that is not the same as "no change needed".
The human decides what is done, and may know of a page the search cannot find.

## 5. Change the documentation

Follow `docs-style` for every page.
Write only what the diff makes true, and only behavior you read in the code or ran yourself.
Change the sentences that are wrong and add what is missing; leave the rest of the page alone.

Pages of this repository, such as the package `README.md` and `doc/`, change in the same branch and the same pull request as the code.

The official documentation is a `ros2/*` repository with the same rules, so start there as `contribute-preflight` says, from the upstream branch:

```bash
git -C <checkout> switch -c <topic>-docs upstream/rolling
```

- Copy the structure of a neighboring page for a new page, and add it to the index of its section.
- A command on a page is one a reader will paste, so run every command you add or change, in a workspace that has the branch built, and say which ones you could not run.
- The pages on `rolling` describe the code on `rolling`.
  Documentation for code that is not merged yet is right only after that code is merged, so the two pull requests name each other and the documentation is merged second.

## 6. Verify

In the documentation checkout, ask the gate for the commands that fit the machine, and run them through it:

```bash
python3 "${CLAUDE_PLUGIN_ROOT:-.}/gate/ros2-gate" --cwd <checkout> verify-plan
```

For `ros2_documentation` they are the build (`make html`), the tests (`make test`), and the lint and spelling checks (`make lint`, `make spellcheck`), usually inside the virtual environment of the repository.
A build with a new warning is not done.
Open the built page of every section you changed and read it once as a reader would; a broken directive can build without an error and render as plain text.

Then run `docs-impact` again in the code repository, so that its ledger entry is for the tree you will push.

## 7. Commit and open the pull request

- Commits in both repositories follow `commit`: the human's identity, their sign-off, and an `Assisted-by` trailer.
- The pull request for the official documentation is built by `pr-prepare`, run in the documentation checkout.
  The human writes its description as well.
  You fill in the facts: the pull request of the code change as `ros2/<repo>#<n>`, the pages changed, the verification entries of the ledger, and the generative-AI disclosure.
- `gh pr create --repo ros2/ros2_documentation --base rolling ...` runs only after the human confirms the exact command.
  Suggest `--draft` while the code change is not merged.
- In the packet of the code change, list the documentation pull request, or the ledger entry of the search when no page had to change, under "Additional Information".
  These are facts; the sentence that explains the user-facing change stays the human's.
- Older distributions are branches of the documentation repository, and its maintainers backport a merged pull request with a label.
  Tell the human which distributions the change applies to, so they can ask for it; do not open backport pull requests on your own.
- A question from a documentation reviewer is answered by the human; see `review-respond`.

## 8. Outside the ROS 2 mainline

For your own application or a company repository, the profile names no official documentation, and the search covers the pages of the repository itself.
When your project keeps its documentation in another repository, do steps 2 to 7 there by hand, and say in the pull request which pages you checked.
