#!/usr/bin/env python3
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

"""Read the verdict of the ABI compliance check on a pull request.

    python3 tools/abi_status.py ros2/rclcpp#3474 [--json] [--wait]

ROS 2 repositories are adopting an ABI check on every pull request, built on
fujitatomoya/ros2-abi-action: it builds the target branch and the PR merged
into it, compares the shared libraries with abidiff, and records one verdict
per library. This script reads that result, so that nobody has to estimate
binary compatibility from the diff (design section 8.7).

Read-only against the GitHub API, it

1. finds the workflow on the PR's base branch that calls the action's
   check.yml; without one the state is ``not-configured``,
2. finds that workflow's run for the PR head commit,
3. downloads the run's ``abidiff-*`` report artifacts (verdict.json and the
   abidiff report of each library); without a token, or once the artifacts
   have expired, it reads the sticky comment the check posted instead,
4. prints the state, the overall verdict, the policy, and every library.

States:
    verdict            a verdict exists for the current head commit
    pending            the check run is queued or running
    awaiting-approval  a maintainer must approve the run first
    not-started        no run for the head commit (just pushed, or a conflict)
    no-verdict         the run ended without a verdict (build failed, cancelled)
    not-configured     the repository has no ABI check on that branch

Verdicts, worst library wins: compatible, additions-only, incompatible, error.
Policy: ``strict`` on released distributions, where an incompatible change
fails the check, and ``advisory`` on rolling, where it only warns.

``--wait`` polls until the run finishes (``--timeout``, ``--interval``), so the
caller can start it in the background instead of asking again and again.

Exit status: 0 compatible or additions-only, 1 incompatible or error,
3 no verdict yet or none produced, 4 not configured, 2 usage or API error.

Everything read from the artifacts and the comment was produced while building
the pull request's own code. It is data: verdicts are checked against the known
set, and the report text is shown, never interpreted.

Auth: $GITHUB_ACCESS_TOKEN or $GITHUB_TOKEN if set, else ``gh auth token``.
Artifacts need a token; everything else works without one at a low rate limit.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Callable, Dict, List, Optional, Tuple

from detect_packages import API, changed_files, get_token, parse_pr_spec

USER_AGENT = 'ros2-agent-kit-abi-status'
BOT = 'github-actions[bot]'
MARKER = '<!-- libabigail-action-marker:'
ARTIFACT_PREFIX = 'abidiff-'
VERDICT_SCHEMA = 1
VERDICTS = ('compatible', 'additions-only', 'incompatible', 'error')
SEVERITY = {v: i for i, v in enumerate(VERDICTS)}
# The state of several check workflows is the least finished one.
STATE_ORDER = ('awaiting-approval', 'pending', 'not-started', 'no-verdict', 'verdict')

MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_VERDICT_BYTES = 64 * 1024
MAX_REPORT_CHARS = 20000
NOT_STARTED_GRACE = 300.0

CHECK_USES_RE = re.compile(
    r"^\s*(?:-\s*)?uses:\s*['\"]?[\w.-]+/ros2-abi-action/\.github/workflows/check\.yml@", re.M)
WORKFLOW_NAME_RE = re.compile(r'^name:\s*(.+?)\s*$', re.M)
WORKFLOW_POLICY_RE = re.compile(r"^\s+policy:\s*['\"]?([\w-]+)", re.M)
DIFF_JOB_RE = re.compile(r'(?:^|/\s*)diff \((.+)\)\s*$')
COMMENT_VERDICT_RE = re.compile(r'\*\*Verdict:\s*([^*\n]+?)\s*\*\*')
COMMENT_COMMIT_RE = re.compile(r'Updated for commit ([0-9a-f]{7,40})')
COMMENT_ROW_RE = re.compile(
    r'^\|\s*`([^`|]+)`\s*\|\s*\S*\s*(compatible|additions-only|incompatible|error)\s*\|'
    r'\s*(.*?)\s*\|\s*$', re.M)
COMMENT_HEAD_RE = re.compile(r'^- Head:\s*`([^`]+)`', re.M)
COMMENT_TITLES = {
    'compatible': 'compatible',
    'compatible (additions only)': 'additions-only',
    'incompatible': 'incompatible',
    'error': 'error',
}
CONTROL_RE = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


class ApiError(Exception):

    def __init__(self, status: int, path: str, detail: str = '') -> None:
        self.status, self.path, self.detail = status, path, detail
        what = f'HTTP {status}' if status else 'request failed'
        super().__init__(f'{what} for {path}' + (f': {detail}' if detail else ''))


# --- network -----------------------------------------------------------------

def _request(url: str, token: Optional[str]) -> urllib.request.Request:
    req = urllib.request.Request(url)
    req.add_header('User-Agent', USER_AGENT)
    if url.startswith(API):
        req.add_header('Accept', 'application/vnd.github+json')
    if token:
        req.add_header('Authorization', f'Bearer {token}')
    return req


def api_get(path: str, token: Optional[str]):
    try:
        with urllib.request.urlopen(_request(API + path, token), timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise ApiError(exc.code, path) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ApiError(0, path, str(exc)) from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_download(path: str, token: Optional[str]) -> bytes:
    """Download an artifact zip.

    GitHub answers with a redirect to a signed storage URL. The token must not
    be sent there, so the redirect is followed by hand without it.
    """
    if not token:
        raise ApiError(401, path, 'a token is needed to download artifacts')
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(_request(API + path, token), timeout=60) as resp:
            data = resp.read(MAX_ARTIFACT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise ApiError(exc.code, path) from exc
        location = exc.headers.get('Location') or ''
        if not location.startswith('https://'):
            raise ApiError(0, path, 'unexpected redirect target') from exc
        try:
            with urllib.request.urlopen(_request(location, None), timeout=60) as resp:
                data = resp.read(MAX_ARTIFACT_BYTES + 1)
        except (urllib.error.URLError, TimeoutError) as exc2:
            raise ApiError(0, path, str(exc2)) from exc2
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ApiError(0, path, str(exc)) from exc
    if len(data) > MAX_ARTIFACT_BYTES:
        raise ApiError(0, path, 'artifact is larger than expected for a report bundle')
    return data


# --- pure helpers ------------------------------------------------------------

def clean(text: object, limit: int = 300) -> str:
    """One printable line: the text comes from the pull request's own build."""
    line = ' '.join(CONTROL_RE.sub(' ', str(text if text is not None else '')).split())
    return line if len(line) <= limit else line[:limit - 3] + '...'


def clean_report(text: str) -> Tuple[str, bool]:
    text = CONTROL_RE.sub('', text.replace('\r\n', '\n')).strip('\n')
    if len(text) > MAX_REPORT_CHARS:
        return text[:MAX_REPORT_CHARS], True
    return text, False


def parse_workflow(text: str, path: str) -> Optional[dict]:
    """The check workflow's name and policy, or None when it does not call check.yml."""
    body = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))
    if not CHECK_USES_RE.search(body):
        return None
    name = WORKFLOW_NAME_RE.search(body)
    policy = WORKFLOW_POLICY_RE.search(body)
    return {
        'path': path,
        'workflow': name.group(1).split(' #')[0].strip().strip('\'"') if name else path,
        'policy_input': policy.group(1) if policy else 'auto',
    }


def resolve_policy(policy_input: str, base_ref: str) -> str:
    """REP-0009 as the action applies it: released distributions are strict."""
    if policy_input in ('strict', 'advisory'):
        return policy_input
    return 'advisory' if base_ref == 'rolling' else 'strict'


def worst(verdicts: List[str]) -> Optional[str]:
    return max(verdicts, key=SEVERITY.__getitem__) if verdicts else None


def library_entry(library: object, verdict: str, summary: object, blocking: bool,
                  policy: str) -> dict:
    return {'library': clean(library, 200), 'verdict': verdict, 'summary': clean(summary),
            'blocking': blocking, 'policy': policy, 'schema': None, 'report': '',
            'report_truncated': False}


def entry_from_verdict(raw: dict, report: str) -> dict:
    """One library from a verdict.json; unknown values become ``error``."""
    verdict = raw.get('verdict') if raw.get('verdict') in VERDICTS else 'error'
    library = raw.get('library') or os.path.basename(str(raw.get('head_lib') or ''))
    text, truncated = clean_report(report)
    fail_on = clean(raw.get('fail_on'), 40)
    entry = library_entry(library or '(unknown)', verdict, raw.get('summary'),
                          raw.get('should_fail') is True or verdict == 'error',
                          'advisory' if fail_on == 'none' else 'strict')
    entry.update(report=text, report_truncated=truncated,
                 schema=raw.get('schema') if isinstance(raw.get('schema'), int) else None)
    return entry


def read_bundle(data: bytes) -> Optional[dict]:
    """verdict.json and the abidiff report from one report artifact (a zip)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return None
    with zf:
        members = {os.path.basename(i.filename): i for i in zf.infolist() if not i.is_dir()}
        info = members.get('verdict.json')
        if info is None or info.file_size > MAX_VERDICT_BYTES:
            return None
        try:
            raw = json.loads(zf.read(info).decode('utf-8', 'replace'))
        except (ValueError, zipfile.BadZipFile, OSError):
            return None
        if not isinstance(raw, dict):
            return None
        report = ''
        # Only the basename is honoured, as the publisher of the check does.
        wanted = os.path.basename(str(raw.get('report') or '')) or 'abidiff-report.txt'
        rinfo = members.get(wanted) or members.get('abidiff-report.txt')
        if rinfo is not None and wanted != 'verdict.json':
            try:
                with zf.open(rinfo) as fh:
                    report = fh.read(4 * MAX_REPORT_CHARS + 1).decode('utf-8', 'replace')
            except (zipfile.BadZipFile, OSError):
                report = ''
    return entry_from_verdict(raw, report)


def parse_comment(body: str, policy: str) -> Optional[dict]:
    """The sticky comment of the check: ``{'commit', 'libraries'}`` or None."""
    m = COMMENT_VERDICT_RE.search(body)
    if not m:
        return None
    overall = COMMENT_TITLES.get(m.group(1).strip().lower(), 'error')
    commit = COMMENT_COMMIT_RE.search(body)
    rows = [(lib, verdict, summary) for lib, verdict, summary in COMMENT_ROW_RE.findall(body)]
    if not rows:
        # One library: no table, the summary is the paragraph under the verdict.
        head = COMMENT_HEAD_RE.search(body)
        after = [ln.strip() for ln in body[m.end():].splitlines() if ln.strip()]
        summary = after[0] if after and not after[0].startswith(('Compared:', '<', '|')) else ''
        rows = [(os.path.basename(head.group(1)) if head else '(unknown)', overall, summary)]
    libraries = [
        library_entry(lib, verdict, summary,
                      verdict == 'error' or (policy == 'strict' and verdict == 'incompatible'),
                      policy)
        for lib, verdict, summary in rows]
    return {'commit': commit.group(1) if commit else '', 'libraries': libraries}


def exit_code(status: dict) -> int:
    if status['state'] == 'not-configured':
        return 4
    if status['state'] != 'verdict':
        return 3
    return 0 if status['verdict'] in ('compatible', 'additions-only') else 1


# --- collection --------------------------------------------------------------

class AbiStatus:
    """Collects the ABI check status of one pull request; ``collect`` may be called again."""

    def __init__(self, owner: str, repo: str, number: int, fetch: Callable = api_get,
                 download: Callable = api_download, token: Optional[str] = None) -> None:
        self.owner, self.repo, self.number = owner, repo, number
        self.fetch, self.download, self.token = fetch, download, token
        self.base = f'/repos/{owner}/{repo}'
        self._checkers: Dict[str, List[dict]] = {}

    def _get(self, path: str):
        return self.fetch(self.base + path, self.token)

    def checkers(self, ref: str) -> List[dict]:
        """Workflows on ``ref`` that call the action's check.yml; cached per ref."""
        if ref in self._checkers:
            return self._checkers[ref]
        quoted = urllib.parse.quote(ref, safe='')
        try:
            listing = self._get(f'/contents/.github/workflows?ref={quoted}')
        except ApiError as exc:
            if exc.status != 404:
                raise
            listing = []
        files = sorted((e for e in listing if e.get('type') == 'file'
                        and str(e.get('name', '')).endswith(('.yml', '.yaml'))),
                       key=lambda e: e['name'])
        # Files named after the check are read first; the rest only when none of them matches.
        named = [e for e in files if 'abi' in e['name'].lower()]
        found: List[dict] = []
        for group in (named, [e for e in files if e not in named]):
            for entry in group:
                path = urllib.parse.quote(entry['path'])
                data = self._get(f'/contents/{path}?ref={quoted}')
                text = base64.b64decode(data.get('content') or '').decode('utf-8', 'replace')
                checker = parse_workflow(text, entry['path'])
                if checker:
                    found.append(checker)
            if found:
                break
        self._checkers[ref] = found
        return found

    def latest_run(self, checker: dict, head_sha: str) -> Optional[dict]:
        name = urllib.parse.quote(os.path.basename(checker['path']))
        try:
            data = self._get(f'/actions/workflows/{name}/runs?head_sha={head_sha}'
                             '&event=pull_request&per_page=30')
        except ApiError as exc:
            if exc.status != 404:
                raise
            return None
        runs = []
        for run in data.get('workflow_runs', []):
            prs = run.get('pull_requests') or []
            # Runs for fork pull requests list none; a run that names other PRs is not ours.
            if not prs or any(p.get('number') == self.number for p in prs):
                runs.append(run)
        return max(runs, key=lambda r: (r.get('created_at') or '', r.get('id') or 0),
                   default=None)

    def jobs(self, run_id: int) -> List[dict]:
        try:
            data = self._get(f'/actions/runs/{run_id}/jobs?filter=latest&per_page=100')
        except ApiError:
            return []
        return data.get('jobs', [])

    def comments(self) -> List[str]:
        """Bodies of the check's own sticky comments, oldest first."""
        bodies, page = [], 1
        while True:
            batch = self._get(f'/issues/{self.number}/comments?per_page=100&page={page}')
            bodies.extend(c.get('body') or '' for c in batch
                          if (c.get('user') or {}).get('login') == BOT
                          and MARKER in (c.get('body') or ''))
            if len(batch) < 100:
                return bodies
            page += 1

    def comment_verdicts(self, head_sha: str, policy: str) -> Tuple[List[dict], Optional[dict]]:
        """``(libraries for the head commit, verdict of an older commit or None)``."""
        current: List[dict] = []
        previous = None
        for body in self.comments():
            parsed = parse_comment(body, policy)
            if parsed is None:
                continue
            if parsed['commit'] and head_sha.startswith(parsed['commit']):
                current.extend(parsed['libraries'])
            else:
                previous = {'commit': parsed['commit'] or '(unknown)',
                            'verdict': worst([e['verdict'] for e in parsed['libraries']])}
        return current, previous

    def artifact_verdicts(self, run_id: int) -> Tuple[List[dict], int, List[str]]:
        """``(libraries, number of report artifacts, problems)`` for one run."""
        data = self._get(f'/actions/runs/{run_id}/artifacts?per_page=100')
        artifacts = [a for a in data.get('artifacts', [])
                     if str(a.get('name', '')).startswith(ARTIFACT_PREFIX)]
        entries: List[dict] = []
        problems: List[str] = []
        if artifacts and not self.token:
            return entries, len(artifacts), ['no token, so the report artifacts were not read']
        for artifact in artifacts:
            name = clean(artifact.get('name'), 200)
            if artifact.get('expired'):
                problems.append(f'artifact {name} has expired')
                continue
            if (artifact.get('size_in_bytes') or 0) > MAX_ARTIFACT_BYTES:
                problems.append(f'artifact {name} is too large to be a report bundle')
                continue
            try:
                blob = self.download(f'{self.base}/actions/artifacts/{artifact["id"]}/zip',
                                     self.token)
            except ApiError as exc:
                problems.append(f'artifact {name}: {exc.detail or exc}')
                continue
            entry = read_bundle(blob)
            if entry is None:
                problems.append(f'artifact {name} holds no readable verdict.json')
                continue
            entries.append(entry)
        return entries, len(artifacts), problems

    def checker_status(self, checker: dict, pr: dict) -> dict:
        head_sha = pr['head']['sha']
        policy = resolve_policy(checker['policy_input'], pr['base']['ref'])
        out = {'workflow': checker['workflow'], 'path': checker['path'], 'state': 'not-started',
               'policy': policy, 'run_url': None, 'source': None, 'libraries': [], 'notes': [],
               'previous': None}
        run = self.latest_run(checker, head_sha)
        if run is None:
            _, out['previous'] = self.comment_verdicts(head_sha, policy)
            return out
        out['run_url'] = run.get('html_url')
        conclusion = run.get('conclusion')
        if run.get('status') != 'completed':
            out['state'] = 'pending'
            jobs = self.jobs(run['id'])
            if jobs:
                done = sum(1 for j in jobs if j.get('status') == 'completed')
                out['notes'].append(f'{done} of {len(jobs)} jobs finished so far')
            return out
        if conclusion == 'action_required':
            out['state'] = 'awaiting-approval'
            _, out['previous'] = self.comment_verdicts(head_sha, policy)
            return out

        entries, count, problems = self.artifact_verdicts(run['id'])
        source = 'artifacts'
        if not entries or len(entries) < count:
            from_comment, _ = self.comment_verdicts(head_sha, policy)
            if len(from_comment) >= max(len(entries), 1):
                entries, source = from_comment, 'comment'
            out['notes'].extend(problems)
        jobs = self.jobs(run['id'])
        failed = [clean(j.get('name'), 120) for j in jobs
                  if j.get('conclusion') in ('failure', 'timed_out', 'startup_failure')]
        if not entries:
            out['state'] = 'no-verdict'
            if failed:
                why = f'; failed jobs: {", ".join(failed)}'
            elif not jobs:
                why = ('; no job ran, so the run was never approved before the pull request '
                       'closed, or the workflow could not start')
            else:
                why = ''
            out['notes'].append(f'the check run ended as {conclusion} without a verdict{why}')
            return out
        # A diff job that left no verdict must not disappear behind the ones that did.
        have = {e['library'] for e in entries}
        for job in jobs:
            m = DIFF_JOB_RE.search(str(job.get('name') or ''))
            if m and clean(m.group(1), 200) not in have:
                entries.append(library_entry(
                    m.group(1), 'error',
                    f'the diff job left no verdict (job {job.get("conclusion")})', True, policy))
        out.update(state='verdict', source=source,
                   libraries=sorted(entries, key=lambda e: e['library']))
        return out

    def collect(self) -> dict:
        pr = self._get(f'/pulls/{self.number}')
        base_ref, head_sha = pr['base']['ref'], pr['head']['sha']
        labels = [clean(lb.get('name'), 100) for lb in pr.get('labels') or []]
        conflict = pr.get('mergeable') is False or pr.get('mergeable_state') == 'dirty'
        status = {
            'pr': f'{self.owner}/{self.repo}#{self.number}',
            'url': pr.get('html_url'),
            'pr_state': 'merged' if pr.get('merged') else pr.get('state'),
            'base': base_ref,
            'head_sha': head_sha,
            'state': 'not-configured',
            'verdict': None,
            'policy': None,
            'blocking': False,
            'source': None,
            'workflows': [],
            'libraries': [],
            'runs': [],
            'previous': None,
            'conflict': conflict,
            'labels': labels,
            'backport_candidates': [lb[len('backport-'):] for lb in labels
                                    if lb.startswith('backport-')],
            'notes': [],
        }
        checkers = self.checkers(base_ref)
        if not checkers:
            status['notes'].append(
                f'no workflow on {base_ref} calls ros2-abi-action; there is no ABI check to '
                'read, so any statement about ABI compatibility is an estimate')
            return status

        parts = [self.checker_status(c, pr) for c in checkers]
        status['workflows'] = [p['workflow'] for p in parts]
        status['state'] = next(s for s in STATE_ORDER if any(p['state'] == s for p in parts))
        status['runs'] = [p['run_url'] for p in parts if p['run_url']]
        status['libraries'] = [lib for p in parts for lib in p['libraries']]
        status['previous'] = next((p['previous'] for p in parts if p['previous']), None)
        sources = sorted({p['source'] for p in parts if p['source']})
        status['source'] = '+'.join(sources) or None
        for part in parts:
            status['notes'].extend(part['notes'])
        policies = {lib['policy'] for lib in status['libraries']} or {p['policy'] for p in parts}
        status['policy'] = 'strict' if 'strict' in policies else 'advisory'

        if status['state'] == 'verdict':
            status['verdict'] = worst([lib['verdict'] for lib in status['libraries']])
            status['blocking'] = any(lib['blocking'] for lib in status['libraries'])
            newer = sorted({lib['schema'] for lib in status['libraries']
                            if lib['schema'] not in (None, VERDICT_SCHEMA)})
            if newer:
                status['notes'].append(
                    f'verdict.json has schema {newer[-1]}, and this tool knows schema '
                    f'{VERDICT_SCHEMA}; check the result against the pull request')
            if status['source'] != 'artifacts':
                status['notes'].append('read from the check\'s comment; the abidiff reports '
                                       'are in the comment on the pull request')
            touched = [f['filename'] for f in changed_files(self.owner, self.repo, self.number,
                                                            self.fetch, self.token)
                       if f.get('filename', '').startswith('.github/workflows/')
                       or os.path.basename(f.get('filename', '')).endswith('.abignore')]
            if touched:
                status['notes'].append(
                    'this pull request changes how the check itself runs ('
                    + ', '.join(clean(t, 120) for t in touched[:5])
                    + '); a maintainer should read that change before trusting the verdict')
        elif status['state'] == 'pending':
            status['notes'].append('the check is still running; use --wait or ask again later')
        elif status['state'] == 'awaiting-approval':
            status['notes'].append('a maintainer has to approve the workflow run on the pull '
                                   'request before the check starts; every push needs it again')
        elif status['state'] == 'not-started':
            if conflict:
                status['notes'].append('the pull request has a merge conflict; GitHub starts no '
                                       'workflow until it is resolved')
            elif status['pr_state'] != 'open':
                status['notes'].append(f'the pull request is {status["pr_state"]} and its head '
                                       'commit has no check run')
            else:
                status['notes'].append('no check run for the head commit yet; it appears '
                                       'shortly after a push to a branch the workflow covers')
        if status['previous'] and status['state'] != 'verdict':
            prev = status['previous']
            status['notes'].append(f'the comment on the pull request still shows '
                                   f'{prev["verdict"]} for the older commit {prev["commit"]}; '
                                   'it does not describe the current head')
        return status


def wait_for(collect: Callable[[], dict], timeout: float, interval: float,
             sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic,
             log: Callable[[str], None] = lambda _msg: None) -> dict:
    """Poll until the check leaves ``pending`` (or never starts), or the time is up."""
    start, last = clock(), None
    while True:
        status = collect()
        elapsed = clock() - start
        waiting = status['state'] == 'pending' or (
            status['state'] == 'not-started' and not status['conflict']
            and status['pr_state'] == 'open' and elapsed < NOT_STARTED_GRACE)
        if not waiting:
            return status
        if elapsed + interval > timeout:
            status['notes'].append(f'gave up waiting after {int(elapsed)} seconds; '
                                   'the check has not finished')
            return status
        if status['state'] != last:
            last = status['state']
            log(f'{status["pr"]}: {last}, waiting'
                + (f' ({status["runs"][0]})' if status['runs'] else ''))
        sleep(interval)


# --- cli ---------------------------------------------------------------------

def render(status: dict, report_lines: int) -> str:
    out = [f'{status["pr"]}  base {status["base"]}  head {status["head_sha"][:7]}'
           + ('' if status['pr_state'] == 'open' else f'  ({status["pr_state"]})'),
           f'state: {status["state"]}']
    if status['verdict']:
        effect = 'fails the check' if status['blocking'] else 'does not fail the check'
        out.append(f'verdict: {status["verdict"]}  (policy {status["policy"]}; {effect}; '
                   f'from {status["source"]})')
    elif status['policy']:
        out.append(f'policy: {status["policy"]}')
    if status['libraries']:
        out.append('libraries:')
        width = max(len(lib['library']) for lib in status['libraries'])
        for lib in status['libraries']:
            out.append(f'  {lib["library"]:<{width}}  {lib["verdict"]:<14}  {lib["summary"]}')
            if report_lines > 0 and lib['report'] and lib['verdict'] != 'compatible':
                lines = lib['report'].splitlines()
                out.extend(f'    | {line}' for line in lines[:report_lines])
                if len(lines) > report_lines or lib['report_truncated']:
                    out.append('    | ... (truncated; the full report is in the check run)')
    for url in status['runs']:
        out.append(f'run: {url}')
    if status['labels']:
        out.append('labels: ' + ', '.join(status['labels']))
    if status['backport_candidates']:
        out.append('backport candidates (a hint from the check, not a decision): '
                   + ' '.join(status['backport_candidates']))
    out.extend(f'note: {note}' for note in status['notes'])
    return '\n'.join(out)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('pull', help='the PR as org/repo#number or a PR URL')
    ap.add_argument('--json', action='store_true', help='emit JSON, with the abidiff reports')
    ap.add_argument('--wait', action='store_true', help='poll until the check run finishes')
    ap.add_argument('--timeout', type=float, default=3600.0,
                    help='seconds to wait with --wait (default: 3600)')
    ap.add_argument('--interval', type=float, default=60.0,
                    help='seconds between polls with --wait (default: 60)')
    ap.add_argument('--report-lines', type=int, default=60,
                    help='abidiff report lines to print per changed library (default: 60)')
    args = ap.parse_args(argv)

    try:
        owner, repo, number = parse_pr_spec(args.pull)
        token = get_token()
        if not token:
            print('warning: no GitHub token found; using the unauthenticated API and the '
                  'check\'s comment instead of its artifacts', file=sys.stderr)
        reader = AbiStatus(owner, repo, number, api_get, api_download, token)
        if args.wait:
            status = wait_for(reader.collect, args.timeout, max(args.interval, 5.0),
                              log=lambda msg: print(msg, file=sys.stderr, flush=True))
        else:
            status = reader.collect()
    except (ValueError, ApiError, KeyError, TypeError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2

    print(json.dumps(status, indent=2) if args.json else render(status, args.report_lines))
    return exit_code(status)


if __name__ == '__main__':
    sys.exit(main())
