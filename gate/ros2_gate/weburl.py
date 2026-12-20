# Copyright 2026 Tomoya Fujita
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""A link that opens GitHub's pull request form with the title and the body filled in.

G3 holds ``gh pr create`` until the human confirms the exact command. Where the harness cannot
show a confirmation prompt, the command is blocked and handed to the human to run. This link
is the other way to hand it over: the human opens it, reads the diff, the title, and the
description in the browser, and presses "Create pull request" themselves.

The link is composed from the git configuration and the files of the repository. Nothing is
sent anywhere, and the branch has to be pushed before the link shows a diff.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Tuple
from urllib.parse import quote, urlencode

from . import gitinfo
from .profile import Profile

# GitHub answers a longer request line with an error, so a long body stays in its file.
MAX_URL = 8000
# Where ``pr-prepare`` and ``create-pr`` write the packet.
DEFAULT_BODY = os.path.join('.ros2-agent-kit', 'PR_BODY.md')

_VALUE_FLAGS = {'-R': 'repo', '--repo': 'repo', '-B': 'base', '--base': 'base',
                '-H': 'head', '--head': 'head', '-t': 'title', '--title': 'title',
                '-b': 'body', '--body': 'body', '-F': 'body_file', '--body-file': 'body_file'}


@dataclass
class Link:
    """The link, and what it carries."""

    url: str
    repository: str
    base: str
    head: str
    title: Optional[str] = None
    body_included: bool = False
    note: Optional[str] = None

    def to_dict(self) -> dict:
        return {'url': self.url, 'repository': self.repository, 'base': self.base,
                'head': self.head, 'title': self.title, 'body_included': self.body_included,
                'note': self.note}


def _config(key: str, cwd: Optional[str]) -> str:
    return gitinfo.run_git(['config', '--get', key], cwd, check=False).strip()


def _repository(spec: str) -> Optional[Tuple[str, str, str]]:
    """``(host, owner, repository)`` from ``host/owner/repo`` or gh's ``[host/]owner/repo``."""
    parts = [p for p in spec.strip().strip('/').split('/') if p]
    if len(parts) == 2:
        parts = ['github.com'] + parts
    if len(parts) != 3:
        return None
    return parts[0], parts[1], parts[2]


def _remote_repository(remote: str, cwd: Optional[str]) -> Optional[Tuple[str, str, str]]:
    url = gitinfo.run_git(['remote', 'get-url', remote], cwd, check=False).strip()
    return _repository(gitinfo.normalize_remote(url)) if url else None


def _base_remote(profile: Profile, cwd: Optional[str]) -> Optional[str]:
    """The remote the pull request goes to: the one the profile matched, else the first."""
    found = gitinfo.remotes(cwd)
    for name, url in found:
        if profile.matched_remote and gitinfo.normalize_remote(url) == profile.matched_remote:
            return name
    return found[0][0] if found else None


def _base_branch(profile: Profile, remote: str, cwd: Optional[str]) -> Optional[str]:
    """The target of the profile when the remote has it, else the default branch of the remote."""
    target = profile.rule('branching.target')
    if target and gitinfo.ref_exists(f'refs/remotes/{remote}/{target}', cwd):
        return target
    head = gitinfo.run_git(['symbolic-ref', '--quiet', '--short', f'refs/remotes/{remote}/HEAD'],
                           cwd, check=False).strip()
    if head.startswith(remote + '/'):
        return head[len(remote) + 1:]
    for name in ('main', 'master'):
        if gitinfo.ref_exists(f'refs/remotes/{remote}/{name}', cwd):
            return name
    return target or None


def _head(cwd: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """``(remote, branch on that remote)`` the current branch is pushed to, or would be."""
    branch = gitinfo.run_git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd, check=False).strip()
    if not branch or branch == 'HEAD':
        return None, None
    names = [n for n in gitinfo.run_git(['remote'], cwd, check=False).split() if n]
    pushed = gitinfo.run_git(['rev-parse', '--abbrev-ref', f'{branch}@{{push}}'], cwd,
                             check=False).strip()
    for name in sorted(names, key=len, reverse=True):
        if pushed.startswith(name + '/'):
            return name, pushed[len(name) + 1:]
    for key in (f'branch.{branch}.pushRemote', 'remote.pushDefault', f'branch.{branch}.remote'):
        remote = _config(key, cwd)
        if remote in names:
            return remote, branch
    if 'origin' in names:
        return 'origin', branch
    return (names[0] if names else None), branch


def compose(repository: Tuple[str, str, str], base: str, head: str, title: Optional[str] = None,
            body: Optional[str] = None, head_repository: Optional[Tuple[str, str, str]] = None
            ) -> Link:
    """Compose the link; ``head`` is a branch, or ``owner:branch`` as gh takes it."""
    host, owner, repo = repository
    if ':' not in head and head_repository is not None:
        _, head_owner, head_repo = head_repository
        if head_repo != repo:
            head = f'{head_owner}:{head_repo}:{head}'
        elif head_owner != owner:
            head = f'{head_owner}:{head}'
    start = (f'https://{host}/{quote(owner)}/{quote(repo)}/compare/'
             f"{quote(base, safe='/')}...{quote(head, safe='/:')}")
    params = [('quick_pull', '1')]
    if title:
        params.append(('title', title))
    link = Link(url='', repository=f'{owner}/{repo}', base=base, head=head, title=title or None)
    if body:
        url = start + '?' + urlencode(params + [('body', body)], quote_via=quote)
        if len(url) <= MAX_URL:
            link.url, link.body_included = url, True
            return link
        link.note = (f'the description is too long for a link ({len(url)} characters, the '
                     f'limit is {MAX_URL}), so the form opens without it and the human pastes '
                     'it from the file')
    link.url = start + '?' + urlencode(params, quote_via=quote)
    return link


def _read(path: str, cwd: Optional[str]) -> Optional[str]:
    if path == '-':
        return None
    full = path if os.path.isabs(path) else os.path.join(cwd or '.', path)
    try:
        with open(full, encoding='utf-8', errors='replace') as fh:
            return fh.read()
    except OSError:
        return None


def build(profile: Profile, cwd: Optional[str] = None, repo: Optional[str] = None,
          base: Optional[str] = None, head: Optional[str] = None, title: Optional[str] = None,
          body: Optional[str] = None, body_file: Optional[str] = None) -> Link:
    """The link for the current branch; what is not given is read from the git configuration.

    Raises ``ValueError`` with the missing piece when the repository, the base branch, or the
    head branch cannot be found.
    """
    remote = _base_remote(profile, cwd) if gitinfo.is_repository(cwd) else None
    repository = _repository(repo) if repo else (
        _remote_repository(remote, cwd) if remote else None)
    if repository is None:
        raise ValueError('cannot tell which repository the pull request goes to; pass --repo '
                         '<owner>/<repository>')
    if base is None and remote is not None:
        base = _base_branch(profile, remote, cwd)
    if not base:
        raise ValueError('cannot tell the base branch; pass --base <branch>')
    head_repository = None
    if head is None:
        head_remote, head = _head(cwd)
        if head_remote is not None:
            head_repository = _remote_repository(head_remote, cwd)
    if not head:
        raise ValueError('cannot tell the branch of the change, because no branch is checked '
                         'out; pass --head <owner>:<branch>')
    if body is None:
        if body_file is None and os.path.isfile(os.path.join(cwd or '.', DEFAULT_BODY)):
            body_file = DEFAULT_BODY
        if body_file is not None:
            body = _read(body_file, cwd)
    link = compose(repository, base, head, title, body, head_repository)
    if link.note and body_file:
        link.note += f' {body_file}'
    return link


def gh_pr_create_options(tokens: List[str]) -> Optional[dict]:
    """The options of a ``gh pr create`` command that the link can carry, else None."""
    words = [t for t in tokens[1:] if not t.startswith('-')]
    if words[:2] != ['pr', 'create']:
        return None
    options: dict = {}
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        name, has_value, value = tok.partition('=')
        if name in _VALUE_FLAGS:
            if not has_value:
                value = tokens[i + 1] if i + 1 < len(tokens) else ''
                i += 1
            options[_VALUE_FLAGS[name]] = value
        i += 1
    return options


def for_gh_command(tokens: List[str], profile: Profile, cwd: Optional[str] = None
                   ) -> Optional[Link]:
    """The link that stands for a ``gh pr create`` command, or None when there is none."""
    options = gh_pr_create_options(tokens)
    if options is None:
        return None
    try:
        return build(profile, cwd, **options)
    except (ValueError, gitinfo.GitError, OSError):
        return None
