---
name: docs-style
description: >
  ROS documentation conventions for Markdown and reStructuredText: one sentence per line, ATX
  headings in Markdown, the RST heading hierarchy used by ros2_documentation, a language on every
  code block, and README expectations for packages. Use whenever writing or editing README.md,
  design documents, docs.ros.org pages, package documentation, or any .md or .rst file in a ROS 2
  repository.
---

# ROS documentation style

- One sentence per line.
  Diffs then show exactly which sentence changed, and reviewers can comment on one sentence.
- Markdown headings are ATX (`#`, `##`), one `#` title per file, no skipped levels.
- Every fenced code block names a language: `bash`, `cpp`, `python`, `cmake`, `xml`, `yaml`, `text`.
- Prefer `ros2 run <package> <executable>` and full commands that a reader can paste.
- Use the distribution name the page is for, and `rolling` only for unreleased behavior.
- Link to docs.ros.org pages by their stable URL, and to GitHub issues and PRs by number with a link.

## reStructuredText on docs.ros.org

Heading hierarchy in `ros2_documentation`:

```rst
Page title
==========

Section
-------

Subsection
^^^^^^^^^^

Sub-subsection
~~~~~~~~~~~~~~
```

Underlines are exactly as long as the title.
Code blocks are `.. code-block:: <language>` followed by a blank line and a 3-space indent.
Commands to type in a terminal use `console` with a `$` prompt on each command line, so that output can follow and the copy button takes only the commands; `bash` is for scripts, without `$`.
Tabs use the `.. tabs::` directive with `.. group-tab::` entries already present on neighboring pages; copy a sibling page's structure.
Inside the documentation repository, link to other pages with `:doc:` and a relative path, not with a docs.ros.org URL.
Build locally with `make html` when changing more than a sentence, and run `make lint`, `make test`, and `make spellcheck` before proposing the change.
`ros2-gate verify-plan` prints them as `ros2-gate run --` commands for the environment that has Sphinx, which is usually the virtual environment of the repository, and G2 requires the build and the test before a push.

The site was reorganized into sections such as `Get-Started`, `ROS-Framework`, `Developer-Tools`, and `The-ROS2-Project`, so page paths remembered from older versions are often wrong.
Find the page in the repository tree, or check that the URL resolves, before citing it.

## When the code changes

This skill is about how a page is written.
Which pages a change to the code makes wrong, here and in `ros2_documentation`, and how that change reaches them, is the `docs-sync` skill.

## Package README

A package README states what the package does, how to build and run it, its parameters and interfaces (topics, services, actions with types and QoS), and a link to the design or API docs.
Keep examples runnable.

## Design documents

ROS 2 design documents live in `ros2/design` or the repository's `doc/` directory and follow the same one-sentence-per-line rule.
New features and infrastructure changes need one before the PR; see the `contribute-preflight` skill.
