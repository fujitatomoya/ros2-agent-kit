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

"""Decide whether a shell command is allowed under the active profile.

Only ``git`` and ``gh`` invocations are inspected. Everything else is allowed
so the gate stays narrow and fast next to other plugins' hooks.

G1 is on ``git commit``, G2 on ``git push``, G3 on ``gh`` commands that write to GitHub,
G8 on a new branch or a pull request that targets a distribution past its end of life, and G9
on a pull request that is too large to review, with a note at the commit that takes the branch
over a number of the profile.
G10 adds a note to ``git push`` and ``gh pr create`` when the branch changes what users see
and no documentation search is recorded; it is advice and changes no decision.

A ``gh pr create`` that G3 holds also carries a link to GitHub's pull request form with the
same title and body, for a harness that cannot show a confirmation prompt.
"""

from __future__ import annotations

import datetime
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from . import commit as commit_checks
from . import distros, docs, evidence, gitinfo, size, verification, weburl
from .findings import Report
from .identities import AgentIdentities
from .profile import Profile

ALLOW = 'allow'
BLOCK = 'block'
ASK = 'ask'  # allowed only after the human confirms the exact command

_SEPARATORS = {'&&', '||', ';', '|', '(', ')', '&', ';;'}

# gh subcommands that create or change content on GitHub (G3), in two kinds.
# Submission creates or changes a pull request or an issue: the human wrote the text and
# stays responsible, so the agent may run the command once the human confirms it.
# Discussion posts a comment or a review, which the OSRF policy reserves for the human.
_GH_PR_SUBMISSION = {'create', 'edit', 'close', 'reopen', 'merge', 'ready', 'lock', 'unlock',
                     'update-branch'}
_GH_PR_DISCUSSION = {'comment', 'review'}
_GH_ISSUE_SUBMISSION = {'create', 'edit', 'close', 'reopen', 'delete', 'pin', 'unpin',
                        'transfer', 'lock', 'unlock', 'develop'}
_GH_ISSUE_DISCUSSION = {'comment'}
_GH_COMMENTING_VERBS = {'close', 'reopen'}  # these accept -c/--comment and then post a reply
_GH_API_BODY_FLAGS = {'-f', '--raw-field', '-F', '--field', '--input'}
_GH_API_DISCUSSION_WORDS = ('comment', 'review', 'replies', 'reaction')
_GIT_COMMIT_VALUE_FLAGS = {'-m', '--message', '-F', '--file', '-C', '--reuse-message',
                           '-c', '--reedit-message', '--author', '--date', '-t', '--template',
                           '--fixup', '--squash', '--trailer', '--cleanup', '--pathspec-from-file'}
# git commands that create a branch, with the flags of each that take a value, and the gh
# commands that name the base branch of a pull request (G8).
_GIT_SWITCH_CREATE = {'-c', '-C', '--create', '--force-create'}
_GIT_SWITCH_VALUE_FLAGS = _GIT_SWITCH_CREATE | {'--orphan', '--conflict'}
_GIT_CHECKOUT_CREATE = {'-b', '-B'}
_GIT_CHECKOUT_VALUE_FLAGS = _GIT_CHECKOUT_CREATE | {'--orphan', '--conflict'}
_GIT_WORKTREE_VALUE_FLAGS = _GIT_CHECKOUT_CREATE | {'--reason'}
_GIT_BRANCH_CREATE_FLAGS = {'-f', '--force', '-t', '--track', '--no-track', '-q', '--quiet'}
_GIT_BRANCHING = ('switch', 'checkout', 'worktree', 'branch')
_GH_PR_BASE_VERBS = {'create', 'edit'}


@dataclass
class Decision:
    decision: str
    gate: Optional[str] = None
    reason: Optional[str] = None
    command: Optional[str] = None
    advice: Optional[str] = None       # a note for the agent that stops nothing
    advice_gate: Optional[str] = None  # the gate of the note, when it is not ``gate``
    # For a held ``gh pr create``: the link that opens the same pull request in the browser.
    web_url: Optional[str] = None
    web_note: Optional[str] = None

    @property
    def allowed(self) -> bool:
        return self.decision == ALLOW

    @property
    def needs_confirmation(self) -> bool:
        return self.decision == ASK

    def to_dict(self) -> dict:
        d = {'decision': self.decision}
        if self.gate:
            d['gate'] = self.gate
        if self.reason:
            d['reason'] = self.reason
        if self.command:
            d['command'] = self.command
        if self.advice:
            d['advice'] = self.advice
            d['advice_gate'] = self.advice_gate or self.gate
        if self.web_url:
            d['web_url'] = self.web_url
        if self.web_note:
            d['web_note'] = self.web_note
        return d

    def hand_over(self) -> str:
        """What to tell the human about the link, or '' when the command has none."""
        if not self.web_url:
            return ''
        text = (' Or give the human this link once the branch is pushed; it opens the pull '
                'request form with the same title'
                + (' and description' if not self.web_note else '')
                + ', for them to read and submit in the browser: ' + self.web_url)
        return text + (f' ({self.web_note})' if self.web_note else '')


def tokenize(command: str) -> List[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        # Unbalanced quotes: fall back to a plain split so we still see the verbs.
        return command.split()


def segments(command: str) -> List[List[str]]:
    """Split a compound command line into simple commands."""
    result: List[List[str]] = []
    current: List[str] = []
    for tok in tokenize(command):
        if tok in _SEPARATORS:
            if current:
                result.append(current)
            current = []
        else:
            current.append(tok)
    if current:
        result.append(current)
    return result


def _strip_prefixes(tokens: List[str]) -> List[str]:
    """Drop ``sudo``, ``env VAR=x``, ``time``, ``nice`` and leading assignments."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ('sudo', 'env', 'time', 'nice', 'command', 'exec', 'nohup'):
            i += 1
            continue
        if '=' in tok and not tok.startswith('-') and tok.split('=', 1)[0].isidentifier():
            i += 1
            continue
        break
    return tokens[i:]


def _git_subcommand(tokens: List[str]) -> Tuple[Optional[str], List[str], dict]:
    """Return ``(subcommand, args_after_it, global_config_overrides)`` for a git command."""
    overrides = {}
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == '-c' and i + 1 < len(tokens):
            key, _, value = tokens[i + 1].partition('=')
            overrides[key.lower()] = value
            i += 2
            continue
        if tok.startswith('-c') and len(tok) > 2 and '=' in tok:
            key, _, value = tok[2:].partition('=')
            overrides[key.lower()] = value
            i += 1
            continue
        if tok in ('-C', '--git-dir', '--work-tree', '--namespace', '--exec-path') and i + 1 < len(tokens):
            i += 2
            continue
        if tok.startswith('-'):
            i += 1
            continue
        return tok, tokens[i + 1:], overrides
    return None, [], overrides


def _parse_git_commit_args(args: List[str]) -> dict:
    """Extract what G1 needs from ``git commit`` arguments."""
    info = {'signoff': False, 'no_signoff': False, 'amend': False, 'no_edit': False,
            'no_verify': False, 'author': None, 'messages': [], 'message_file': None,
            'reuse': None, 'all': False}
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == '--':
            break
        if tok.startswith('--'):
            name, has_eq, value = tok.partition('=')
            if name in ('--signoff',):
                info['signoff'] = True
            elif name == '--no-signoff':
                info['no_signoff'] = True
            elif name == '--amend':
                info['amend'] = True
            elif name == '--no-edit':
                info['no_edit'] = True
            elif name in ('--no-verify',):
                info['no_verify'] = True
            elif name == '--all':
                info['all'] = True
            elif name in _GIT_COMMIT_VALUE_FLAGS:
                if not has_eq:
                    value = args[i + 1] if i + 1 < len(args) else ''
                    i += 1
                if name == '--author':
                    info['author'] = value
                elif name == '--message':
                    info['messages'].append(value)
                elif name == '--file':
                    info['message_file'] = value
                elif name in ('--reuse-message', '--reedit-message'):
                    info['reuse'] = value
            i += 1
            continue
        if tok.startswith('-') and len(tok) > 1:
            # Short flag cluster such as -sam "msg" or -sm"msg".
            j = 1
            while j < len(tok):
                ch = tok[j]
                if ch == 's':
                    info['signoff'] = True
                elif ch == 'n':
                    info['no_verify'] = True
                elif ch == 'a':
                    info['all'] = True
                elif ch in 'mFCc':
                    rest = tok[j + 1:]
                    if not rest:
                        rest = args[i + 1] if i + 1 < len(args) else ''
                        i += 1
                    if ch == 'm':
                        info['messages'].append(rest)
                    elif ch == 'F':
                        info['message_file'] = rest
                    else:
                        info['reuse'] = rest
                    break
                j += 1
            i += 1
            continue
        i += 1
    return info


def _message_has_signoff(info: dict, cwd: Optional[str]) -> Optional[bool]:
    """True/False when the message content is knowable, None when it is not."""
    if info['messages']:
        return commit_checks.has_signoff('\n'.join(info['messages']))
    if info['message_file']:
        try:
            with open(info['message_file'], encoding='utf-8', errors='replace') as fh:
                return commit_checks.has_signoff(fh.read())
        except OSError:
            return None
    ref = info['reuse'] or ('HEAD' if info['amend'] and info['no_edit'] else None)
    if ref:
        try:
            return commit_checks.has_signoff(gitinfo.commit_info(ref, cwd).message)
        except gitinfo.GitError:
            return None
    return None


def _positionals(args: List[str], value_flags: Iterable[str]) -> List[str]:
    """Positional arguments before ``--``, without flags and the values of ``value_flags``."""
    result: List[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == '--':
            break
        if tok in value_flags:
            i += 2
            continue
        if not (tok.startswith('-') and len(tok) > 1):
            result.append(tok)
        i += 1
    return result


def _has_flag(args: List[str], flags: Iterable[str]) -> bool:
    return any(a.split('=', 1)[0] in flags for a in args)


def _new_branch_start(sub: str, args: List[str]) -> Tuple[bool, Optional[str]]:
    """``(creates a branch, start point)``; the start point is None when the command names none."""
    if sub == 'switch' and _has_flag(args, _GIT_SWITCH_CREATE):
        rest = _positionals(args, _GIT_SWITCH_VALUE_FLAGS)
        return True, rest[0] if rest else None
    if sub == 'checkout' and _has_flag(args, _GIT_CHECKOUT_CREATE):
        rest = _positionals(args, _GIT_CHECKOUT_VALUE_FLAGS)
        return True, rest[0] if rest else None
    if sub == 'worktree' and args[:1] == ['add'] and _has_flag(args, _GIT_CHECKOUT_CREATE):
        rest = _positionals(args[1:], _GIT_WORKTREE_VALUE_FLAGS)
        return True, rest[1] if len(rest) > 1 else None
    if sub == 'branch' and all(a in _GIT_BRANCH_CREATE_FLAGS for a in args if a.startswith('-')):
        rest = _positionals(args, ())
        if rest:
            return True, rest[1] if len(rest) > 1 else None
    return False, None


def _eol_decision(ref: str, what: str, profile: Profile, remotes: Optional[Iterable[str]],
                  today: Optional[datetime.date]) -> Optional[Decision]:
    """G8: a decision when ``ref`` is the branch of a distribution past its end of life."""
    mode = distros.mode(profile)
    if mode == 'allow':
        return None
    hit = distros.end_of_life_target(ref, remotes, today)
    if hit is None:
        return None
    text = f'{what} targets an end-of-life distribution: {distros.describe(*hit)}'
    if mode == 'deny':
        return Decision(BLOCK, distros.GATE, text + '; upstream takes no more changes for it, so '
                                                    'stop here, before any work is done, and '
                                                    'tell the human')
    return Decision(ASK, distros.GATE, text + '; it gets no more releases upstream, so the human '
                                              'confirms that work on it is intended')


def _guard_git_branch(sub: str, args: List[str], profile: Profile, cwd: Optional[str],
                      today: Optional[datetime.date]) -> Decision:
    """G8 at the earliest point: a new branch that starts from an end-of-life distribution."""
    creates, start = _new_branch_start(sub, args)
    if not creates or distros.mode(profile) == 'allow':
        return Decision(ALLOW)
    if start is None:
        # No start point on the command line: the new branch starts from the current one.
        try:
            start = gitinfo.run_git(['rev-parse', '--abbrev-ref', 'HEAD'], cwd,
                                    check=False).strip()
        except (gitinfo.GitError, OSError):
            start = ''
        if not start:
            return Decision(ALLOW)
        d = _eol_decision(start, f'a branch from the current branch {start}', profile, (), today)
    else:
        d = _eol_decision(start, f'a branch from {start}', profile, distros.remote_names(cwd),
                          today)
    return d or Decision(ALLOW)


def _guard_git(tokens: List[str], profile: Profile, identities: AgentIdentities,
               cwd: Optional[str], today: Optional[datetime.date] = None) -> Decision:
    sub, args, overrides = _git_subcommand(tokens)
    if sub == 'push':
        return _guard_git_push(args, profile, identities, cwd)
    if sub in _GIT_BRANCHING:
        return _guard_git_branch(sub, args, profile, cwd, today)
    if sub != 'commit':
        return Decision(ALLOW)
    info = _parse_git_commit_args(args)

    if info['no_verify'] and not profile.rule('hooks.allow_bypass', False):
        return Decision(BLOCK, 'G1', 'git commit --no-verify bypasses the repository hooks; '
                                     'run the commit without --no-verify and fix what the hooks report')

    # Identity: --author, then -c user.*, then what git would use in cwd.
    name = email = None
    if info['author']:
        try:
            name, email = gitinfo.parse_ident(info['author'])
        except gitinfo.GitError:
            name, email = info['author'], ''
    else:
        try:
            name, email = gitinfo.author_ident(cwd)
        except gitinfo.GitError:
            name, email = None, None
        if 'user.name' in overrides:
            name = overrides['user.name']
        if 'user.email' in overrides:
            email = overrides['user.email']

    if profile.rule('dco.forbid_agent_identity', False):
        if name is None:
            return Decision(BLOCK, 'G1', 'git has no author identity configured; the human '
                                         'contributor must set user.name and user.email first')
        if identities.matches(name, email or ''):
            return Decision(BLOCK, 'G1', f'commit author "{name} <{email}>" is an agent identity; '
                                         'commits must be authored and signed off by the human '
                                         'contributor (set git user.name and user.email)')

    if profile.rule('dco.required', False):
        if info['no_signoff']:
            return Decision(BLOCK, 'G1', 'DCO sign-off is required; remove --no-signoff')
        known = _message_has_signoff(info, cwd)
        if not info['signoff'] and known is not True:
            return Decision(BLOCK, 'G1', 'DCO sign-off is required; add -s (--signoff) to '
                                         'git commit so the Signed-off-by trailer matches the author')
    return _commit_size_note(info, profile, cwd)


def _commit_size_note(info: dict, profile: Profile, cwd: Optional[str]) -> Decision:
    """G9 while the work goes on: a note at the commit that takes the branch over a number."""
    if not profile.rule(size.SECTION):
        return Decision(ALLOW)
    try:
        advice = size.commit_advice(profile, cwd, all_tracked=info['all'])
    except (gitinfo.GitError, OSError, ValueError):
        advice = None
    if not advice:
        return Decision(ALLOW)
    return Decision(ALLOW, size.GATE, advice=advice, advice_gate=size.GATE)


def check_push(profile: Profile, identities: AgentIdentities, cwd: Optional[str] = None,
               base: Optional[str] = None) -> Report:
    """G2 as a report: the commits since the merge base, and the evidence for the current tree.

    This is what ``git push`` is held to. A program that pushes for the agent, such as a
    gateway that keeps the credentials, asks here before it does.
    """
    report = Report()
    if base is None:
        base = commit_checks.default_base(profile, cwd)
    if base is None:
        report.info('G2', 'no base branch was found, so the commits were not checked')
    else:
        report.extend(commit_checks.check_range(profile, identities, base=base, cwd=cwd))
    try:
        plan = verification.plan(cwd, profile)
    except (gitinfo.GitError, OSError):
        plan = verification.Plan(top=Path(cwd or '.'))
    required = verification.required_kinds(profile, plan)
    have = evidence.successful_kinds(cwd) if required else {}
    missing = [k for k in required if k not in have]
    for kind in required:
        if kind in have:
            report.info('G2', f"{kind} evidence for the current tree: {have[kind].get('command')}")
    if missing:
        message, fix = _missing_evidence(missing, plan)
        report.error('G2', message, fix=fix)
    elif not required:
        report.info('G2', 'the profile and this repository require no evidence before a push')
    return report


def _documentation_advice(decision: Decision, profile: Profile, cwd: Optional[str]) -> Decision:
    """G10: add the documentation note to a decision, which stays what it is.

    The agent gets the whole note. The human who is asked to confirm the command reads the
    finding in the reason, because the pull request goes out under their name.
    """
    note = docs.notice(profile, cwd)
    if note is None:
        return decision
    decision.advice = note.text
    decision.advice_gate = docs.GATE
    if decision.allowed and not decision.gate:
        decision.gate = docs.GATE
    elif decision.needs_confirmation:
        decision.reason = f'{decision.reason}; also, {docs.GATE} (advisory): {note.fact}'
    return decision


def _opens_pull_request(tokens: List[str]) -> bool:
    return [t for t in tokens[1:] if not t.startswith('-')][:2] == ['pr', 'create']


def _guard_git_push(args: List[str], profile: Profile, identities: AgentIdentities,
                    cwd: Optional[str]) -> Decision:
    """G2: every commit since the merge base passes, and evidence exists for the current tree."""
    if any(a in ('--dry-run', '-n', '--delete', '-d', '--tags') for a in args):
        return Decision(ALLOW)
    if not gitinfo.is_repository(cwd):
        return Decision(ALLOW)
    report = check_push(profile, identities, cwd)
    if report.ok:
        return _documentation_advice(Decision(ALLOW), profile, cwd)
    first = next(f for f in report.findings if f.level == 'error')
    if first.gate == commit_checks.GATE:
        return Decision(BLOCK, 'G2', f'a commit on this branch fails G1: {first.message}'
                                     + (f' (fix: {first.fix})' if first.fix else ''))
    return Decision(BLOCK, 'G2', f'{first.message}; {first.fix}')


def _missing_evidence(missing: List[str], plan: verification.Plan) -> Tuple[str, str]:
    """The G2 finding: what is missing, and the commands of this repository that provide it."""
    message = 'no successful ' + ' and '.join(missing) + ' evidence for the current tree'
    fix = ''
    known = [plan.methods_for(k)[0] for k in missing if plan.methods_for(k)]
    unknown = [k for k in missing if not plan.methods_for(k)]
    if known:
        fix += ('`ros2-gate verify-plan` prints the commands that fit this machine; for this '
                f'{plan.kind} repository run '
                + '; '.join(f'ros2-gate run -- {m.command}' for m in known)
                + ' and then push')
    if unknown:
        fix += ('; ' if known else '') + (
            f'ros2-gate knows no {" or ".join(unknown)} command for this repository, so the '
            f'human pushes, or commits a {verification.DECLARATION} that names the commands '
            '(`ros2-gate verify-plan` shows what was found)')
    return message, fix


def _gh_api_is_mutation(args: List[str]) -> bool:
    method = None
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ('-X', '--method'):
            method = args[i + 1].upper() if i + 1 < len(args) else None
            i += 2
            continue
        if tok.startswith('--method='):
            method = tok.split('=', 1)[1].upper()
        elif tok in _GH_API_BODY_FLAGS or any(tok.startswith(f + '=') for f in _GH_API_BODY_FLAGS):
            if method is None:
                method = 'POST'
        elif tok == 'graphql':
            pass
        i += 1
    if method is None:
        joined = ' '.join(args).lower()
        if 'graphql' in joined and 'mutation' in joined:
            return True
        return False
    return method != 'GET'


def _gh_api_is_discussion(args: List[str]) -> bool:
    """A mutating gh api call that touches comments or reviews, judged by its visible text."""
    joined = ' '.join(args).lower()
    return any(word in joined for word in _GH_API_DISCUSSION_WORDS)


def _has_comment_flag(tokens: List[str]) -> bool:
    return any(t in ('-c', '--comment') or t.startswith('--comment=') for t in tokens)


def _classify_gh(tokens: List[str]) -> Tuple[Optional[str], str]:
    """Return ``(kind, description)``; kind is ``submission``, ``discussion``, or None."""
    positional = [t for t in tokens[1:] if not t.startswith('-')]
    if not positional:
        return None, ''
    group = positional[0]
    verb = positional[1] if len(positional) > 1 else ''
    for name, submission, discussion in (('pr', _GH_PR_SUBMISSION, _GH_PR_DISCUSSION),
                                         ('issue', _GH_ISSUE_SUBMISSION, _GH_ISSUE_DISCUSSION)):
        if group != name:
            continue
        if verb in discussion:
            return 'discussion', f'gh {name} {verb}'
        if verb in submission:
            if verb in _GH_COMMENTING_VERBS and _has_comment_flag(tokens):
                return 'discussion', f'gh {name} {verb} with a comment'
            return 'submission', f'gh {name} {verb}'
    if group == 'api' and _gh_api_is_mutation(tokens[2:]):
        if _gh_api_is_discussion(tokens[2:]):
            return 'discussion', 'a gh api call that writes a comment or a review'
        return 'submission', 'a mutating gh api call'
    return None, ''


def _gh_pr_base(tokens: List[str]) -> Optional[str]:
    """The base branch a ``gh`` command gives to a pull request, when it names one."""
    positional = [t for t in tokens[1:] if not t.startswith('-')]
    if positional[:1] == ['pr'] and positional[1:2] and positional[1] in _GH_PR_BASE_VERBS:
        for i, tok in enumerate(tokens):
            if tok in ('--base', '-B') and i + 1 < len(tokens):
                return tokens[i + 1]
            if tok.startswith('--base='):
                return tok.split('=', 1)[1]
    elif positional[:1] == ['api'] and any('/pulls' in t for t in positional):
        for tok in tokens:
            if tok.startswith('base='):
                return tok.split('=', 1)[1]
    return None


def _flag_value(tokens: List[str], flags: Tuple[str, ...]) -> Optional[str]:
    for i, tok in enumerate(tokens):
        if tok in flags and i + 1 < len(tokens):
            return tokens[i + 1]
        if tok.startswith('--') and tok.split('=', 1)[0] in flags and '=' in tok:
            return tok.split('=', 1)[1]
    return None


def _size_decision(tokens: List[str], profile: Profile, cwd: Optional[str]) -> Optional[Decision]:
    """G9: a decision when ``gh pr create`` opens a pull request over the limit of the profile."""
    positional = [t for t in tokens[1:] if not t.startswith('-')]
    if positional[:2] != ['pr', 'create'] or size.mode(profile) == 'allow':
        return None
    try:
        # --head names the branch of the pull request, as owner:branch from a fork.
        head = (_flag_value(tokens, ('--head', '-H')) or '').rsplit(':', 1)[-1]
        target = head if head and gitinfo.ref_exists(head, cwd) else 'HEAD'
        measured = size.measure(profile, cwd, target=target, wanted=_gh_pr_base(tokens))
        if measured is None:
            return None
        found = size.limits(profile, cwd, measured.base)
    except (gitinfo.GitError, OSError, ValueError):
        return None
    if size.level(measured.lines, found) != 'limit':
        return None
    reason = size.pull_request_reason(measured, found)
    if found.mode == 'deny':
        return Decision(BLOCK, size.GATE, reason)
    return Decision(ASK, size.GATE, reason + '; when the maintainers agreed to this size, the '
                                             'human confirms it')


def _guard_gh(tokens: List[str], profile: Profile, today: Optional[datetime.date] = None,
              cwd: Optional[str] = None) -> Decision:
    """G8 on the base branch of a pull request, G9 on its size, G3 on what is sent to GitHub."""
    base = _gh_pr_base(tokens)
    eol = _eol_decision(base, f'a pull request with base {base}', profile, (), today) if base \
        else None
    if eol is not None and eol.decision == BLOCK:
        return eol
    posting = _guard_gh_posting(tokens, profile)
    if posting.decision == BLOCK:
        return posting
    large = _size_decision(tokens, profile, cwd)
    if large is not None and large.decision == BLOCK:
        return large
    asks = [d for d in (eol, large, posting) if d is not None and d.decision == ASK]
    if len(asks) > 1:
        return Decision(ASK, ', '.join(d.gate for d in asks), '; '.join(d.reason for d in asks))
    return asks[0] if asks else posting


def _guard_gh_posting(tokens: List[str], profile: Profile) -> Decision:
    """G3: what the agent may send to GitHub, and whether the human confirms it first."""
    kind, what = _classify_gh(tokens)
    if kind is None:
        return Decision(ALLOW)
    mode = profile.posting(kind)
    if mode == 'allow':
        return Decision(ALLOW)
    if mode == 'confirm':
        if kind == 'submission':
            duty = ('by confirming, the human states that they wrote the description, understand '
                    'every change, and verified it')
        else:
            duty = 'by confirming, the human states that they wrote this text by hand'
        return Decision(ASK, 'G3', f"{what} goes out under the human's name, so profile "
                                   f'{profile.id} requires the human to confirm the exact '
                                   f'command first; {duty}')
    if kind == 'discussion':
        return Decision(BLOCK, 'G3', f'{what} is not allowed for an agent under profile '
                                     f'{profile.id}: replies in a review or an issue thread are '
                                     "the human's to write by hand and to post; tell the human "
                                     'what was done and let them reply')
    return Decision(BLOCK, 'G3', f'{what} is not allowed for an agent under profile '
                                 f'{profile.id}: the profile requires the human to write and '
                                 'submit this; prepare the text in a local file, show the exact '
                                 'command, and let the human run it')


def guard(command: str, profile: Profile, identities: AgentIdentities,
          cwd: Optional[str] = None, today: Optional[datetime.date] = None) -> Decision:
    """Decide on a command line: the first block wins, then the first ask, else allow.

    ``today`` is the date G8 compares end-of-life dates with; the default is the current date.
    A decision can carry ``advice``, a note for the agent that stops nothing; the first note
    of the command line is kept.
    """
    pending: Optional[Decision] = None
    advised: Optional[Decision] = None
    for seg in segments(command):
        seg = _strip_prefixes(seg)
        if not seg:
            continue
        prog = seg[0].rsplit('/', 1)[-1]
        if prog in ('bash', 'sh', 'zsh') and '-c' in seg:
            inner = seg[seg.index('-c') + 1] if seg.index('-c') + 1 < len(seg) else ''
            d = guard(inner, profile, identities, cwd, today)
        elif prog == 'git':
            d = _guard_git(seg, profile, identities, cwd, today)
        elif prog == 'gh':
            d = _guard_gh(seg, profile, today, cwd)
            if not d.allowed and 'G3' in (d.gate or ''):
                link = weburl.for_gh_command(seg, profile, cwd)
                if link is not None:
                    d.web_url, d.web_note = link.url, link.note
            if _opens_pull_request(seg):
                d = _documentation_advice(d, profile, cwd)
        else:
            continue
        if d.advice and advised is None:
            advised = d
        if d.allowed:
            continue
        if d.command is None:
            d.command = ' '.join(seg)
        if not d.needs_confirmation:
            return _with_advice(d, advised)
        if pending is None:
            pending = d
    return _with_advice(pending or Decision(ALLOW), advised)


def _with_advice(decision: Decision, advised: Optional[Decision]) -> Decision:
    """Give the decision on a command line the note of one of its commands."""
    if advised is None or decision.advice:
        return decision
    decision.advice = advised.advice
    decision.advice_gate = advised.advice_gate or advised.gate
    if decision.allowed and not decision.gate:
        decision.gate = decision.advice_gate
    return decision
