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

"""Summarize Jenkins jobs on ci.ros2.org and build.ros2.org without reading their logs.

    python3 tools/ci_summary.py <target>... [--json] [--wait] [--sign-in]

A target is one of
    a build URL     https://ci.ros2.org/job/ci_linux/12345/
    a job URL       https://build.ros2.org/job/Rdev__rclcpp__ubuntu_resolute_amd64/
                    which means its lastBuild; lastCompletedBuild, lastFailedBuild and
                    the other Jenkins aliases are accepted in the build position
    a pull request  ros2/rclcpp#3474 or its URL

The console of one of these jobs is megabytes of text. Nobody can read that, and
an agent that tries fills its context with noise, so this script reads the job
instead and prints only what decides the next step: deterministic code, not
model inference (design principle P3).

Read-only against Jenkins and the GitHub API, it

1. for a pull request, reads the issue comments and takes the most recent one
   with the status badges that ``ros-ci-for-pr -c`` posts (without any, the most
   recent one that links a job build), then follows the builds it links,
2. reads each build from the Jenkins JSON API: result, start, duration,
3. reads the test report when a test failed, and lists the failed tests by
   package (the first part of the class name) with the first line of each error,
   at most ``--max-tests`` of them, and says how many it left out,
4. for a FAILURE, scans the console as a stream, line by line, up to a byte cap,
   and keeps the first ``--max-errors`` error blocks with their line numbers and
   a few lines of context: compiler errors of GCC, Clang and MSVC, linker errors,
   ``CMake Error``, make and ninja, rosdep and apt, Debian packaging tools, and
   Jenkins itself. colcon's ``--- stderr: <pkg>`` and ``--- output: <pkg>``
   blocks name the package of an error, ``Failed <<< <pkg>`` and the ``Summary:``
   lines are reported with it, and a package that failed without a known error
   pattern gets the last lines of its block instead,
5. reads the warning count of the Warnings plugin when the build has one.

The output is one line per job first and the detail after it; ``--json`` gives
the same data as one object.

Results: SUCCESS, UNSTABLE (tests failed or warnings), FAILURE (the build
failed), ABORTED, NOT_BUILT, ``building`` while the build runs, and ``error``
when the build could not be read.

``--wait`` polls until no job is building (``--timeout``, ``--interval``), so the
caller can start it in the background instead of asking again and again.

Exit status, the first that applies: 1 a job failed, is unstable, was aborted or
was not built, 2 usage, network or API error (a build that could not be read),
3 a job is still building, 4 a pull request has no comment that links a CI job,
0 every job succeeded.

Everything read from Jenkins and from the comments was produced by other people
and by their code. It is data: results are checked against the known set,
control characters are stripped, every string is flattened and capped, and the
text is shown behind a ``|``, never interpreted. A link on the command line may
point at any https Jenkins; a link found in a comment is followed only when it
is exactly ``/job/<name>/<number>/`` on ci.ros2.org or build.ros2.org, and the
URL that is read is built from those three parts. Redirects to another host are
refused.

Auth: the token is $GITHUB_ACCESS_TOKEN or $GITHUB_TOKEN if set, else
``gh auth token``. For a pull request api.github.com gets it; without one the
unauthenticated API works at a low rate limit. Jenkins is read anonymously by
default and then never sees a token. ci.ros2.org refuses anonymous reads of its
jobs, so ``--sign-in`` signs in there the way ``ros-ci-for-pr`` does: HTTP basic
auth with the GitHub login (``--user``, else asked from api.github.com) and the
token, which has to be a classic one. That header goes to https://ci.ros2.org
only, request by request: never to build.ros2.org, which is read anonymously,
never to another Jenkins, and never along a redirect. The token is not printed.
"""

from __future__ import annotations

import argparse
import base64
import collections
import datetime
import functools
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Deque, Dict, List, Optional, Set, Tuple

from abi_status import ApiError, api_get, clean
from detect_packages import get_token, parse_pr_spec

USER_AGENT = 'ros2-agent-kit-ci-summary'
TRUSTED_HOSTS = ('ci.ros2.org', 'build.ros2.org')
# The only hosts that ever get the GitHub login and token, and only with --sign-in.
SIGN_IN_HOSTS = frozenset({'ci.ros2.org'})
LOGIN_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}')
RESULTS = ('SUCCESS', 'UNSTABLE', 'FAILURE', 'ABORTED', 'NOT_BUILT')
ALIASES = ('lastBuild', 'lastCompletedBuild', 'lastFailedBuild', 'lastSuccessfulBuild',
           'lastStableBuild', 'lastUnstableBuild', 'lastUnsuccessfulBuild')
FAILED_STATUSES = ('FAILED', 'REGRESSION')
EXIT_STATUS = {'success': 0, 'failed': 1, 'error': 2, 'building': 3, 'no-jobs': 4}

MAX_JSON_BYTES = 64 * 1024 * 1024
MAX_CONSOLE_BYTES = 32 * 1024 * 1024
MAX_LINE_BYTES = 8192
MAX_RAW_CHARS = 8192
LINE_CHARS = 240
MAX_COMMENT_PAGES = 20
MAX_COMMENT_LINKS = 16
MAX_PACKAGES = 100
MAX_SUMMARY_LINES = 12
MAX_BLOCK_LINES = 12
CONTEXT_BEFORE = 2
CONTEXT_AFTER = 4
OUTPUT_TAIL = 8
TAIL_LINES = 10
KEPT_OUTPUTS = 32

BUILD_TREE = ('number,result,building,inProgress,timestamp,duration,estimatedDuration,'
              'actions[failCount,skipCount,totalCount,urlName]')
TEST_TREE = ('failCount,skipCount,passCount,'
             'suites[cases[className,name,status,errorDetails,errorStackTrace]]')
WARNINGS_TREE = 'tools[id,name,size]'

NAME = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
HOSTS = '|'.join(re.escape(host) for host in TRUSTED_HOSTS)
JENKINS_PATH_RE = re.compile(
    r'(?P<prefix>(?:/' + NAME + r')*?)(?P<jobs>(?:/job/' + NAME + r')+)'
    r'(?:/(?P<build>\d{1,9}|' + '|'.join(ALIASES) + r'))?/?')
HOST_RE = re.compile(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?')
COMMENT_URL_RE = re.compile(r'https?://[^\s<>()\[\]"\'`|]+')
COMMENT_LINK_RE = re.compile(r'https?://(' + HOSTS + r')/job/(' + NAME + r')/(\d{1,9})/?')
BADGE_RE = re.compile(r'https?://(?:' + HOSTS + r')/buildStatus/icon\?')

ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
INVISIBLE_RE = re.compile('[\x80-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]')

# Console lines that say why a build failed; the first pattern that matches names the kind.
ERROR_HINT_RE = re.compile(r'[Ee]rror|ERROR|FATAL|[Uu]ndefined|multiple definition|cannot find|'
                           r'linker command|\*\*\*|FAILED|build stopped|timed out|AbortException|'
                           r'^E: ')
ERROR_PATTERNS = (
    ('linker', re.compile(
        r'undefined reference to|undefined symbol|Undefined symbols for architecture|'
        r'multiple definition of|\bld(?:\.\w+)?: (?:error: )?cannot find|collect2: error|'
        r'linker command failed|\b(?:fatal )?error LNK\d+ ?:')),
    ('compiler', re.compile(
        r':\d+(?::\d+)?: (?:fatal |internal compiler )?error\b|'
        r'\b(?:clang(?:\+\+)?|gcc|g\+\+|cc|c\+\+|cc1plus)(?:-\d+)?: (?:fatal )?error\b|'
        r'\b(?:fatal )?error (?:C|MSB|RC)\d+ ?:')),
    ('cmake', re.compile(r'\bCMake Error\b')),
    ('build', re.compile(
        r'\b(?:g|n)?make(?:\[\d+\])?: \*\*\* |^ninja: build stopped|^FAILED: ')),
    ('dependency', re.compile(
        r'^ERROR: the following (?:rosdeps|packages/stacks)|^E: (?:Unable to locate package|'
        r'Package \S+ has no installation candidate|Unable to correct problems|Failed to fetch)')),
    ('packaging', re.compile(r'^(?:dpkg-\w+|dh_\w+|debuild|sbuild|rpmbuild): error:')),
    ('jenkins', re.compile(
        r'^FATAL: |^Build timed out \(after|hudson\.AbortException|^ERROR: Step .* failed')),
)
BLOCK_START_RE = re.compile(r'--- (stderr|output): (\S+)$')
FAILED_RE = re.compile(r'(Failed|Aborted)\s+<<<\s+(\S+)')
SUMMARY_RE = re.compile(r'Summary: \d+ packages? finished')
SUMMARY_ITEM_RE = re.compile(
    r'\s+\d+ packages? (?:failed|aborted|had stderr output|had test failures|not processed)\b')

NOT_DATA = ('the server sent an HTML page instead of data: a login page, or a check against '
            'automated clients')


# --- network -----------------------------------------------------------------

Auth = Optional[Tuple[str, str]]       # the GitHub login and token of --sign-in, or None


def signs_in(url: str) -> bool:
    """Whether a request to this URL may carry the login: https on a sign-in host, only."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.netloc in SIGN_IN_HOSTS


def _basic(auth: Tuple[str, str]) -> str:
    return 'Basic ' + base64.b64encode(f'{auth[0]}:{auth[1]}'.encode()).decode('ascii')


def _sign(req: urllib.request.Request, auth: Auth) -> None:
    """Add the login to this one request when its own URL allows it.

    The header is unredirected, so urllib never copies it to the request that
    follows a redirect; that one is checked by its own URL again.
    """
    if auth is not None and signs_in(req.full_url):
        req.add_unredirected_header('Authorization', _basic(auth))


def _hide(text: object, auth: Auth) -> str:
    """A message that is safe to print: neither the token nor its encoded form is in it."""
    out = str(text)
    for secret in (auth[1], _basic(auth)[len('Basic '):]) if auth else ():
        out = out.replace(secret, '***') if secret else out
    return out


class _SameHost(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to https on the same host."""

    def __init__(self, auth: Auth = None) -> None:
        self.auth = auth

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new.scheme != 'https' or new.netloc != old.netloc:
            return None
        follow = super().redirect_request(req, fp, code, msg, headers, newurl)
        if follow is not None:
            _sign(follow, self.auth)
        return follow


def jenkins_request(url: str, auth: Auth = None) -> urllib.request.Request:
    """A request for a Jenkins host; anonymous unless ``auth`` is given and the host takes it."""
    req = urllib.request.Request(url)
    req.add_header('User-Agent', USER_AGENT)
    _sign(req, auth)
    return req


def _refusal(url: str, signed: bool) -> str:
    """What a 401 or 403 means, and what the user can do about it."""
    if signed:
        return (f'{urllib.parse.urlsplit(url).netloc} refused the login; it needs a classic '
                'GitHub token (ros-ci-for-pr asks for the public_repo, gist and read:org '
                'scopes; a fine-grained token is known to fail there)')
    if signs_in(url):
        return ('the server wants a login; --sign-in signs in with the GitHub login and '
                'token, the way ros-ci-for-pr does')
    return 'the server wants a login, and this script only reads anonymously'


def _open(url: str, timeout: float, auth: Auth = None):
    if not url.startswith('https://'):
        raise ApiError(0, url, 'only https is read')
    opener = urllib.request.build_opener(_SameHost(auth))
    signed = False
    try:
        req = jenkins_request(url, auth)
        signed = req.has_header('Authorization')
        return opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            detail = _refusal(url, signed)
        elif 300 <= exc.code < 400:
            detail = 'a redirect to another host is not followed'
        else:
            detail = ''
        raise ApiError(exc.code, url, detail) from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ApiError(0, url, _hide(exc, auth)) from None


def jenkins_get(url: str, auth: Auth = None):
    """One answer of the Jenkins JSON API."""
    with _open(url, 60, auth) as resp:
        if 'html' in resp.headers.get_content_type():
            raise ApiError(0, url, NOT_DATA)
        try:
            data = resp.read(MAX_JSON_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(0, url, _hide(exc, auth)) from None
    if len(data) > MAX_JSON_BYTES:
        raise ApiError(0, url, 'the answer is larger than expected')
    try:
        return json.loads(data.decode('utf-8', 'replace'))
    except ValueError:
        raise ApiError(0, url, 'the answer is not JSON') from None


def jenkins_open(url: str, auth: Auth = None):
    """The console log as a stream of bytes; the caller reads it by line and closes it."""
    resp = _open(url, 60, auth)
    if 'html' in resp.headers.get_content_type():
        resp.close()
        raise ApiError(0, url, NOT_DATA)
    return resp


# --- pure helpers ------------------------------------------------------------

def plain(text: object, limit: int = 300) -> str:
    """One printable line: the text comes from somebody else's build or comment."""
    raw = str(text if text is not None else '')[:MAX_RAW_CHARS]
    return clean(INVISIBLE_RE.sub('', ANSI_RE.sub('', raw)), limit)


def first_line(text: object, limit: int = 300) -> str:
    for line in str(text if text is not None else '')[:4 * MAX_RAW_CHARS].splitlines():
        line = plain(line, limit)
        if line:
            return line
    return ''


def why(exc: ApiError) -> str:
    if not exc.status:
        return clean(exc.detail or 'request failed', 240)
    return clean(f'HTTP {exc.status}' + (f': {exc.detail}' if exc.detail else ''), 240)


def count(value: object) -> Optional[int]:
    """A count from the API, or None when it is not a non-negative integer."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def span(seconds: Optional[float]) -> str:
    if seconds is None:
        return '?'
    total = int(seconds)
    hours, minutes = total // 3600, total % 3600 // 60
    if hours:
        return f'{hours}h {minutes:02d}m'
    return f'{minutes}m {total % 60:02d}s' if minutes else f'{total}s'


def started_at(timestamp: object) -> Optional[str]:
    millis = count(timestamp)
    if not millis:
        return None
    try:
        when = datetime.datetime.fromtimestamp(millis / 1000.0, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return when.strftime('%Y-%m-%dT%H:%M:%SZ')


def build_ref(host: str, prefix: str, names: List[str], build: str) -> dict:
    """What identifies one build; ``base`` is the job URL, rebuilt from the checked parts."""
    return {'host': host, 'job': '/'.join(names), 'build': build,
            'base': f'https://{host}{prefix}/' + ''.join(f'job/{name}/' for name in names)}


def parse_jenkins_url(url: str) -> dict:
    """A job or build URL typed by the user; any https Jenkins host is accepted."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError:
        parts, port = None, None
    m = JENKINS_PATH_RE.fullmatch(parts.path) if parts else None
    if (m is None or parts.scheme != 'https' or '@' in parts.netloc or parts.query
            or parts.fragment or not HOST_RE.fullmatch(parts.hostname or '')):
        raise ValueError(f"cannot parse target '{url}' (expected org/repo#number, a PR URL, or "
                         'https://<jenkins host>/job/<name>/[<build>/])')
    host = parts.hostname + (f':{port}' if port else '')
    return build_ref(host, m.group('prefix'), m.group('jobs').split('/job/')[1:],
                     m.group('build') or 'lastBuild')


def parse_target(text: str) -> Tuple[str, object]:
    """``('pull', (owner, repo, number))`` or ``('jenkins', ref)``; ValueError otherwise."""
    try:
        return 'pull', parse_pr_spec(text)
    except ValueError:
        return 'jenkins', parse_jenkins_url(text)


def comment_links(body: str) -> Tuple[List[dict], int]:
    """``(builds a comment links, job links that were not accepted)``.

    The comment is untrusted: a link counts only when it is exactly a build of a
    job on one of the trusted hosts, and nothing else of it is kept.
    """
    refs: List[dict] = []
    seen: Set[str] = set()
    ignored = 0
    for token in COMMENT_URL_RE.findall(body):
        m = COMMENT_LINK_RE.fullmatch(token.rstrip('.,;:!?'))
        if m is None:
            ignored += '/job/' in token
            continue
        ref = build_ref(m.group(1), '', [m.group(2)], str(int(m.group(3))))
        if ref['base'] + ref['build'] not in seen:
            seen.add(ref['base'] + ref['build'])
            refs.append(ref)
    return refs, ignored


def choose_comment(comments: List[dict]) -> Tuple[Optional[dict], List[dict], int, int]:
    """``(comment, builds, links not accepted, other comments with CI links)``.

    The most recent comment with status badges wins; a later reply that only
    mentions one job must not hide the badges. Without any badge comment, the
    most recent comment that links a build is used.
    """
    found = []
    for comment in comments:
        body = str(comment.get('body') or '') if isinstance(comment, dict) else ''
        refs, ignored = comment_links(body)
        if refs:
            found.append((bool(BADGE_RE.search(body)), comment, refs, ignored))
    if not found:
        return None, [], 0, 0
    badges = [entry for entry in found if entry[0]]
    _, comment, refs, ignored = (badges or found)[-1]
    return comment, refs, ignored, len(found) - 1


def summarize_tests(report: dict, max_tests: int, counts: Optional[dict] = None) -> dict:
    """Counts and the failed cases of a test report, grouped by package."""
    failed_cases = []
    suites = report.get('suites')
    for suite in suites if isinstance(suites, list) else []:
        cases = suite.get('cases') if isinstance(suite, dict) else None
        for case in cases if isinstance(cases, list) else []:
            if isinstance(case, dict) and case.get('status') in FAILED_STATUSES:
                class_name = plain(case.get('className'), 160)
                failed_cases.append({
                    'package': plain(class_name.split('.', 1)[0], 100) or '(unknown)',
                    'class_name': class_name,
                    'name': plain(case.get('name'), 160),
                    'status': case['status'],
                    'error': (first_line(case.get('errorDetails'), LINE_CHARS)
                              or first_line(case.get('errorStackTrace'), LINE_CHARS)),
                })
    failed_cases.sort(key=lambda c: (c['package'], c['class_name'], c['name']))

    packages: Dict[str, dict] = {}
    shown = 0
    for case in failed_cases:
        entry = packages.setdefault(case['package'],
                                    {'package': case['package'], 'failed': 0, 'tests': []})
        entry['failed'] += 1
        if shown < max_tests:
            entry['tests'].append({k: case[k] for k in ('class_name', 'name', 'status', 'error')})
            shown += 1

    failed = count(report.get('failCount'))
    skipped = count(report.get('skipCount'))
    passed = count(report.get('passCount'))
    if counts and None in (failed, skipped, passed):
        failed, skipped, passed = counts['failed'], counts['skipped'], counts['passed']
    failed = len(failed_cases) if failed is None else failed
    return {'passed': passed or 0, 'failed': failed, 'skipped': skipped or 0,
            'packages': list(packages.values())[:MAX_PACKAGES],
            'more_packages': max(len(packages) - MAX_PACKAGES, 0),
            'omitted': max(failed, len(failed_cases)) - shown}


def classify(text: str) -> Optional[str]:
    if not ERROR_HINT_RE.search(text):
        return None
    return next((kind for kind, pattern in ERROR_PATTERNS if pattern.search(text)), None)


class Console:
    """Finds the error blocks of a console log that is fed to it one line at a time.

    Only a few lines are kept at any time: the context around an error, the end
    of the colcon block that is open, and the end of the log.
    """

    def __init__(self, max_errors: int) -> None:
        self.max_errors = max_errors
        self.errors: List[dict] = []
        self.omitted = 0
        self.failed: List[dict] = []
        self.summary: List[dict] = []
        self._before: Deque[Tuple[int, str]] = collections.deque(maxlen=CONTEXT_BEFORE)
        self._tail: Deque[Tuple[int, str]] = collections.deque(maxlen=TAIL_LINES)
        self._output: Deque[Tuple[int, str]] = collections.deque(maxlen=OUTPUT_TAIL)
        self._outputs: Dict[str, List[Tuple[int, str]]] = {}
        self._block: Optional[dict] = None
        self._after = 0
        self._package: Optional[str] = None
        self._explained: Set[str] = set()
        self._in_summary = False

    @staticmethod
    def _line(entry: Tuple[int, str], match: bool) -> dict:
        return {'line': entry[0], 'text': plain(entry[1], LINE_CHARS), 'match': match}

    def _keep(self, block: dict) -> None:
        if len(self.errors) < self.max_errors:
            self.errors.append(block)
        else:
            self.omitted += 1

    def _close(self) -> None:
        if self._block is not None:
            self._keep(self._block)
            self._block = None

    def _explain(self, package: str) -> None:
        """A package failed and no error pattern matched in it: keep the end of its block."""
        lines = self._outputs.pop(package, None)
        if lines is None and self._package == package:
            lines = list(self._output)
        if package in self._explained or not lines:
            return
        self._explained.add(package)
        self._keep({'line': lines[0][0], 'kind': 'output', 'package': package,
                    'text': plain(lines[-1][1], LINE_CHARS),
                    'context': [self._line(entry, False) for entry in lines]})

    def _colcon(self, number: int, text: str) -> bool:
        """Take what colcon itself reports from a line; True when the line was one of those."""
        if self._in_summary:
            if SUMMARY_ITEM_RE.match(text):
                if len(self.summary) < MAX_SUMMARY_LINES:
                    self.summary.append({'line': number, 'text': plain(text, LINE_CHARS)})
                return True
            self._in_summary = False
        line = text.strip()
        m = BLOCK_START_RE.match(line)
        if m:
            self._close()                # what follows belongs to another package
            self._package = plain(m.group(2), 100)
            self._output.clear()
            return True
        if line == '---' and self._package is not None:
            self._outputs.pop(self._package, None)
            self._outputs[self._package] = list(self._output)
            while len(self._outputs) > KEPT_OUTPUTS:
                del self._outputs[next(iter(self._outputs))]
            self._package = None
            return True
        m = FAILED_RE.match(line)
        if m:
            package = plain(m.group(2), 100)
            if len(self.failed) < MAX_PACKAGES:
                self.failed.append({'package': package, 'how': m.group(1).lower(),
                                    'line': number})
            self._explain(package)
            return True
        if SUMMARY_RE.match(line):
            self._in_summary = True
            if len(self.summary) < MAX_SUMMARY_LINES:
                self.summary.append({'line': number, 'text': plain(text, LINE_CHARS)})
            return True
        return False

    def feed(self, number: int, raw: str) -> None:
        text = ANSI_RE.sub('', raw) if '\x1b' in raw else raw
        entry = (number, text)
        self._tail.append(entry)
        marker = self._colcon(number, text)
        kind = None if marker else classify(text)
        if kind:
            if self._block is None or len(self._block['context']) >= MAX_BLOCK_LINES:
                self._close()
                self._block = {'line': number, 'kind': kind, 'package': self._package,
                               'text': plain(text, LINE_CHARS),
                               'context': [self._line(e, False) for e in self._before]}
                if self._package:
                    self._explained.add(self._package)
            self._block['context'].append(self._line(entry, True))
            self._after = CONTEXT_AFTER
        elif self._block is not None:
            self._block['context'].append(self._line(entry, False))
            self._after -= 1
            if self._after <= 0:
                self._close()
        self._before.append(entry)
        if self._package is not None and not marker:
            self._output.append(entry)

    def result(self) -> dict:
        self._close()
        nothing = not self.errors and not self.omitted and not self.failed
        return {'errors': sorted(self.errors, key=lambda block: block['line']),
                'omitted': self.omitted,
                'failed_packages': self.failed,
                'summary': self.summary,
                'tail': [self._line(entry, False) for entry in self._tail] if nothing else []}


def scan_console(stream, max_errors: int, max_bytes: int = MAX_CONSOLE_BYTES) -> dict:
    """Read a console log line by line, at most ``max_bytes`` of it, and never keep it."""
    console = Console(max_errors)
    size = number = 0
    while size < max_bytes:
        raw = stream.readline(MAX_LINE_BYTES)
        if not raw:
            break
        size += len(raw)
        number += 1
        rest = raw
        while not rest.endswith(b'\n') and size < max_bytes:     # the rest of a very long line
            rest = stream.readline(MAX_LINE_BYTES)
            if not rest:
                break
            size += len(rest)
        console.feed(number, raw.decode('utf-8', 'replace').rstrip('\r\n'))
    out = console.result()
    out.update(lines=number, bytes=size, truncated=size >= max_bytes and bool(stream.read(1)))
    return out


def overall(targets: List[dict], jobs: List[dict]) -> str:
    results = [job['result'] for job in jobs]
    if any(result in RESULTS and result != 'SUCCESS' for result in results):
        return 'failed'
    if 'error' in results or any(target['error'] for target in targets):
        return 'error'
    if 'building' in results:
        return 'building'
    if any(target['kind'] == 'pull' and target['comment'] is None for target in targets):
        return 'no-jobs'
    return 'success'


def exit_code(summary: dict) -> int:
    return EXIT_STATUS[summary['state']]


def label(job: dict) -> str:
    return job['job'] if job['number'] is None else f'{job["job"]} #{job["number"]}'


# --- collection --------------------------------------------------------------

class CiSummary:
    """Collects the summary of the given targets; ``collect`` may be called again.

    A second call reads only the builds that were not finished the first time.
    """

    def __init__(self, targets: List[str], fetch: Optional[Callable] = None,
                 console: Optional[Callable] = None, github: Optional[Callable] = None,
                 token: Optional[str] = None, max_tests: int = 20, max_errors: int = 5,
                 max_console_bytes: int = MAX_CONSOLE_BYTES,
                 now: Callable[[], float] = time.time) -> None:
        self.specs = [(text, *parse_target(text)) for text in targets]
        self.fetch, self.console = fetch or jenkins_get, console or jenkins_open
        self.github, self.token = github or api_get, token
        self.max_tests, self.max_errors = max_tests, max_errors
        self.max_console_bytes, self.now = max_console_bytes, now
        self._targets: Optional[List[Tuple[dict, List[dict]]]] = None
        self._numbers: Dict[str, int] = {}
        self._finished: Dict[str, dict] = {}

    @property
    def has_pulls(self) -> bool:
        return any(kind == 'pull' for _, kind, _ in self.specs)

    @property
    def may_sign_in(self) -> bool:
        """Whether a target can lead to a host that takes a login: a comment's links may."""
        return self.has_pulls or any(kind == 'jenkins' and signs_in(value['base'])
                                     for _, kind, value in self.specs)

    def _api(self, build_url: str, page: str, tree: str):
        return self.fetch(f'{build_url}{page}api/json?tree=' + urllib.parse.quote(tree, safe=','))

    def pull_target(self, owner: str, repo: str, number: int) -> Tuple[dict, List[dict]]:
        target = {'target': f'{owner}/{repo}#{number}', 'kind': 'pull', 'comment': None,
                  'error': None, 'notes': []}
        comments: List[dict] = []
        try:
            for page in range(1, MAX_COMMENT_PAGES + 1):
                batch = self.github(f'/repos/{owner}/{repo}/issues/{number}/comments'
                                    f'?per_page=100&page={page}', self.token)
                if not isinstance(batch, list):
                    raise ApiError(0, target['target'], 'the comments are not a list')
                comments.extend(batch)
                if len(batch) < 100:
                    break
        except ApiError as exc:
            target['error'] = f'the comments could not be read: {why(exc)}'
            return target, []
        comment, refs, ignored, others = choose_comment(comments)
        if comment is None:
            target['notes'].append(
                'no comment links a job build on ' + ' or '.join(TRUSTED_HOSTS) + '; jobs '
                'launched without `ros-ci-for-pr -c` leave none, so give their URLs instead')
            return target, []
        user = comment.get('user')
        target['comment'] = {
            'author': plain(user.get('login') if isinstance(user, dict) else None, 60),
            'created_at': plain(comment.get('created_at'), 30),
            'url': plain(comment.get('html_url'), 200),
        }
        if len(refs) > MAX_COMMENT_LINKS:
            target['notes'].append(f'the comment links {len(refs)} builds; only the first '
                                   f'{MAX_COMMENT_LINKS} are read')
            refs = refs[:MAX_COMMENT_LINKS]
        if ignored:
            target['notes'].append('job links in the comment that were not followed, being on '
                                   f'another host or not /job/<name>/<number>/: {ignored}')
        if others:
            target['notes'].append(f'other comments that link CI jobs and were not used: {others}')
        return target, refs

    def read_tests(self, job: dict, data: dict) -> None:
        actions = data.get('actions')
        action = next((a for a in (actions if isinstance(actions, list) else [])
                       if isinstance(a, dict) and a.get('urlName') == 'testReport'), None)
        counts = None
        if action is not None:
            failed, skipped, total = (count(action.get(key))
                                      for key in ('failCount', 'skipCount', 'totalCount'))
            if None not in (failed, skipped, total):
                counts = {'passed': max(total - failed - skipped, 0), 'failed': failed,
                          'skipped': skipped, 'packages': [], 'more_packages': 0,
                          'omitted': failed}
        if counts and not counts['failed']:
            job['tests'] = counts
            return
        try:
            report = self._api(job['url'], 'testReport/', TEST_TREE)
        except ApiError as exc:
            job['tests'] = counts
            if counts or exc.status != 404:
                job['unread'].append('tests')
                job['notes'].append(f'the test report could not be read: {why(exc)}')
            return
        if not isinstance(report, dict):
            job['tests'] = counts
            job['unread'].append('tests')
            job['notes'].append('the test report could not be read: not an object')
            return
        job['tests'] = summarize_tests(report, self.max_tests, counts)

    def read_warnings(self, job: dict) -> None:
        try:
            data = self._api(job['url'], 'warnings-ng/', WARNINGS_TREE)
        except ApiError as exc:
            if exc.status != 404:
                job['unread'].append('warnings')
                job['notes'].append(f'the warning count could not be read: {why(exc)}')
            return
        tools = data.get('tools') if isinstance(data, dict) else None
        found = [{'id': plain(tool.get('id'), 60), 'name': plain(tool.get('name'), 100),
                  'size': count(tool.get('size'))}
                 for tool in (tools if isinstance(tools, list) else [])[:MAX_PACKAGES]
                 if isinstance(tool, dict) and count(tool.get('size')) is not None]
        if found:
            job['warnings'] = {'total': sum(tool['size'] for tool in found), 'tools': found}

    def read_console(self, job: dict) -> None:
        try:
            stream = self.console(job['url'] + 'consoleText')
        except ApiError as exc:
            job['unread'].append('console')
            job['notes'].append(f'the console could not be read: {why(exc)}')
            return
        try:
            job['console'] = scan_console(stream, self.max_errors, self.max_console_bytes)
        except (OSError, http.client.HTTPException) as exc:
            job['unread'].append('console')
            job['notes'].append(f'the console could not be read: {clean(exc, 200)}')
        finally:
            stream.close()

    def summarize(self, ref: dict) -> dict:
        key = ref['base'] + ref['build']
        build = str(self._numbers.get(key, ref['build']))
        job = {'job': ref['job'], 'host': ref['host'],
               'number': int(build) if build.isdigit() else None,
               'url': f'{ref["base"]}{build}/', 'result': 'error', 'started': None,
               'duration_seconds': None, 'estimated_seconds': None, 'tests': None,
               'warnings': None, 'console': None, 'error': None, 'unread': [], 'sources': [],
               'notes': []}
        try:
            data = self._api(job['url'], '', BUILD_TREE)
        except ApiError as exc:
            job['error'] = why(exc) + ('; no such build, or Jenkins has discarded it'
                                       if exc.status == 404 else '')
            return job
        number = count(data.get('number')) if isinstance(data, dict) else None
        if number is None:
            job['error'] = 'the answer of the server does not describe a build'
            return job
        self._numbers[key] = number
        job.update(number=number, url=f'{ref["base"]}{number}/',
                   started=started_at(data.get('timestamp')))
        estimated = count(data.get('estimatedDuration'))
        job['estimated_seconds'] = estimated / 1000.0 if estimated else None
        result = data.get('result')
        if data.get('building') is True or data.get('inProgress') is True or result is None:
            job['result'] = 'building'
            start = count(data.get('timestamp'))
            if start:
                job['duration_seconds'] = max(self.now() - start / 1000.0, 0.0)
            return job
        if result not in RESULTS:
            job['error'] = f'unknown result {plain(result, 40)!r}'
            return job
        job['result'] = result
        duration = count(data.get('duration'))
        job['duration_seconds'] = duration / 1000.0 if duration is not None else None
        self.read_tests(job, data)
        self.read_warnings(job)
        if result == 'FAILURE':
            self.read_console(job)
        elif result == 'UNSTABLE' and job['tests'] and not job['tests']['failed']:
            job['notes'].append('UNSTABLE without a failed test: look at the warnings and at '
                                'the build page')
        return job

    def collect(self) -> dict:
        if self._targets is None:
            self._targets = []
            for text, kind, value in self.specs:
                if kind == 'pull':
                    self._targets.append(self.pull_target(*value))
                else:
                    self._targets.append(({'target': text, 'kind': 'jenkins', 'comment': None,
                                           'error': None, 'notes': []}, [value]))
        jobs: Dict[str, dict] = {}
        for target, refs in self._targets:
            for ref in refs:
                key = ref['base'] + ref['build']
                job = self._finished.get(key)
                if job is None:
                    job = self.summarize(ref)
                    if job['result'] in RESULTS:
                        self._finished[key] = job
                if job['url'] not in jobs:
                    jobs[job['url']] = job
                    job['sources'] = []
                sources = jobs[job['url']]['sources']
                if target['target'] not in sources:
                    sources.append(target['target'])
        targets = [target for target, _ in self._targets]
        found = list(jobs.values())
        return {'state': overall(targets, found), 'targets': targets, 'jobs': found,
                'limits': {'max_tests': self.max_tests, 'max_errors': self.max_errors},
                'notes': []}


def wait_for(collect: Callable[[], dict], timeout: float, interval: float,
             sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic,
             log: Callable[[str], None] = lambda _msg: None) -> dict:
    """Poll until no job is building, or the time is up."""
    start, last = clock(), None
    while True:
        summary = collect()
        building = [label(job) for job in summary['jobs'] if job['result'] == 'building']
        if not building:
            return summary
        elapsed = clock() - start
        if elapsed + interval > timeout:
            summary['notes'].append(f'gave up waiting after {int(elapsed)} seconds; '
                                    f'still building: {", ".join(building)}')
            return summary
        if building != last:
            last = building
            log(f'{", ".join(building)}: building, waiting')
        sleep(interval)


# --- cli ---------------------------------------------------------------------

def headline(job: dict) -> str:
    if job['result'] == 'error':
        return job['error'] or 'could not be read'
    if job['result'] == 'building':
        usual = job['estimated_seconds']
        return f'running for {span(job["duration_seconds"])}' + (
            f', usually {span(usual)}' if usual else '')
    parts = [span(job['duration_seconds'])]
    tests = job['tests']
    if tests:
        parts.append(f'tests: {tests["failed"]} failed, {tests["passed"]} passed, '
                     f'{tests["skipped"]} skipped')
    else:
        parts.append('tests: not read' if 'tests' in job['unread'] else 'no test report')
    if job['warnings']:
        parts.append(f'warnings: {job["warnings"]["total"]}')
    return '; '.join(parts)


def detail(job: dict, limits: dict) -> List[str]:
    out: List[str] = []
    tests = job['tests']
    if tests and tests['packages']:
        out.append('  failed tests by package:')
        for package in tests['packages']:
            out.append(f'    {package["package"]}: {package["failed"]} failed')
            for case in package['tests']:
                name = '.'.join(part for part in (case['class_name'], case['name']) if part)
                out.append(f'      | {name}' + (f': {case["error"]}' if case['error'] else ''))
        if tests['more_packages']:
            out.append(f'    ... and {tests["more_packages"]} more packages')
        if tests['omitted']:
            out.append(f'    ... {tests["omitted"]} more failed tests are not listed '
                       f'(--max-tests {limits["max_tests"]})')
    elif tests and tests['omitted']:
        out.append(f'  failed tests: {tests["omitted"]}, not listed')
    if job['warnings'] and job['warnings']['total']:
        out.append('  warnings: ' + ', '.join(f'{tool["id"]} {tool["size"]}'
                                               for tool in job['warnings']['tools']))
    console = job['console']
    if console:
        head = f'  console: {len(console["errors"])} error blocks'
        if console['omitted']:
            head += (f', {console["omitted"]} more are not shown '
                     f'(--max-errors {limits["max_errors"]})')
        head += f'; {console["lines"]} lines scanned'
        if console['truncated']:
            head += f', stopped at the cap of {console["bytes"]} bytes with more to read'
        out.append(head)
        for block in console['errors']:
            where = f' in {block["package"]}' if block['package'] else ''
            if block['kind'] == 'output':
                where += ': no known error pattern, the last lines of its output'
            out.append(f'    line {block["line"]} [{block["kind"]}]{where}')
            out.extend(f'      | {">" if line["match"] else " "} {line["line"]:>7}  {line["text"]}'
                       for line in block['context'])
        if console['failed_packages']:
            out.append('    colcon: ' + ', '.join(
                f'{entry["how"]} {entry["package"]} (line {entry["line"]})'
                for entry in console['failed_packages']))
        out.extend(f'      |   {line["line"]:>7}  {line["text"]}' for line in console['summary'])
        if console['tail']:
            out.append('    no known error pattern; the last lines of the console:')
            out.extend(f'      |   {line["line"]:>7}  {line["text"]}'
                       for line in console['tail'])
    out.extend(f'  note: {note}' for note in job['notes'])
    return out


def render(summary: dict) -> str:
    out: List[str] = []
    for target in summary['targets']:
        if target['kind'] != 'pull':
            continue
        comment = target['comment']
        if target['error']:
            out.append(f'{target["target"]}: {target["error"]}')
        elif comment is None:
            out.append(f'{target["target"]}: no CI jobs found')
        else:
            jobs = sum(1 for job in summary['jobs'] if target['target'] in job['sources'])
            out.append(f'{target["target"]}: comment by {comment["author"]} at '
                       f'{comment["created_at"]}, builds linked: {jobs} ({comment["url"]})')
        out.extend(f'  note: {note}' for note in target['notes'])
    rows = [(label(job), job['result'], headline(job), job['url']) for job in summary['jobs']]
    name_width = max((len(row[0]) for row in rows), default=0)
    result_width = max((len(row[1]) for row in rows), default=0)
    out.extend(f'{name:<{name_width}}  {result:<{result_width}}  {text}  {url}'
               for name, result, text, url in rows)
    for job in summary['jobs']:
        lines = detail(job, summary['limits'])
        if lines:
            out.extend(['', f'{label(job)}: {job["result"]}'] + lines)
    out.extend(f'note: {note}' for note in summary['notes'])
    return '\n'.join(out)


def non_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError('must not be negative')
    return value


def credentials(token: Optional[str], user: Optional[str], github: Callable) -> Tuple[str, str]:
    """The GitHub login and token for --sign-in; ValueError says what is missing.

    No message of this function holds the token.
    """
    if not token or not token.strip():
        raise ValueError('--sign-in needs a GitHub token and found none: set '
                         'GITHUB_ACCESS_TOKEN or GITHUB_TOKEN, or log in with gh')
    login: object = user
    if user is None:
        try:
            data = github('/user', token)
        except ApiError as exc:
            raise ValueError('--sign-in needs the GitHub login, and api.github.com did not '
                             f'give it ({why(exc)}); pass --user LOGIN') from None
        login = data.get('login') if isinstance(data, dict) else None
    if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
        raise ValueError('--sign-in needs the GitHub login, and '
                         + ('--user does not hold one' if user is not None else
                            'the answer of api.github.com holds none; pass --user LOGIN'))
    return login, token.strip()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('targets', nargs='+', metavar='target',
                    help='a Jenkins build or job URL, or a PR as org/repo#number or a PR URL')
    ap.add_argument('--json', action='store_true', help='emit JSON')
    ap.add_argument('--wait', action='store_true', help='poll until no job is building')
    ap.add_argument('--timeout', type=float, default=3600.0,
                    help='seconds to wait with --wait (default: 3600)')
    ap.add_argument('--interval', type=float, default=60.0,
                    help='seconds between polls with --wait (default: 60)')
    ap.add_argument('--max-tests', type=non_negative, default=20,
                    help='failed tests to list over all packages of a job (default: 20)')
    ap.add_argument('--max-errors', type=non_negative, default=5,
                    help='console error blocks to show per failed job (default: 5)')
    ap.add_argument('--sign-in', action='store_true',
                    help='sign in to ci.ros2.org with the GitHub login and token, the way '
                         'ros-ci-for-pr does; no other host gets them')
    ap.add_argument('--user', metavar='LOGIN',
                    help='GitHub login for --sign-in (default: asked from api.github.com)')
    args = ap.parse_args(argv)
    if args.user is not None and not args.sign_in:
        ap.error('--user is for --sign-in')

    token = None
    try:
        reader = CiSummary(args.targets, max_tests=args.max_tests, max_errors=args.max_errors)
        sign_in = args.sign_in and reader.may_sign_in
        token = get_token() if sign_in or reader.has_pulls else None
        if sign_in:
            auth = credentials(token, args.user, reader.github)
            reader.fetch = functools.partial(jenkins_get, auth=auth)
            reader.console = functools.partial(jenkins_open, auth=auth)
        if reader.has_pulls:
            reader.token = token
            if not token:
                print('warning: no GitHub token found; using the unauthenticated API '
                      '(low rate limit)', file=sys.stderr)
        if args.wait:
            summary = wait_for(reader.collect, args.timeout, max(args.interval, 5.0),
                               log=lambda msg: print(msg, file=sys.stderr, flush=True))
        else:
            summary = reader.collect()
    except (ValueError, ApiError, KeyError, TypeError, OSError) as exc:
        print(f'error: {_hide(exc, ("", token) if token else None)}', file=sys.stderr)
        return 2

    print(json.dumps(summary, indent=2) if args.json else render(summary))
    return exit_code(summary)


if __name__ == '__main__':
    sys.exit(main())
