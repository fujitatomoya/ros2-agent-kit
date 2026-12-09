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

"""Unit tests with recorded GitHub API shapes; no network."""

import base64
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import abi_status as ab  # noqa: E402

HEAD = '4ab498993870152edc71d776290280deb5f926a4'
REPO = '/repos/ros2/rclcpp'

CHECK_WORKFLOW = """\
# uses: fujitatomoya/ros2-abi-action/.github/workflows/report.yml@v1 is the other file
name: abi

on:
  pull_request:
    branches: [ "rolling", "jazzy" ]

jobs:
  abi:
    permissions:
      contents: read
    uses: fujitatomoya/ros2-abi-action/.github/workflows/check.yml@v1
    with:
      package: rclcpp rclcpp_action
      soname: "lib*.so"
      policy: auto
      publish: workflow-run
"""

REPORT_WORKFLOW = """\
name: abi-report
on:
  workflow_run:
    workflows: [abi]
    types: [completed]
jobs:
  report:
    uses: fujitatomoya/ros2-abi-action/.github/workflows/report.yml@v1
"""

COMMENT = """\
## ABI Compliance Check

✅ **Verdict: compatible (additions only)**

| Library | Verdict | Summary |
|---|---|---|
| `librclcpp.so` | ✅ additions-only | ABI changed but only with additions. |
| `librclcpp_action.so` | ✅ compatible | No ABI changes detected. |

<details><summary>✅ <code>librclcpp.so</code> — full abidiff report</summary>

Compared:
- Base: `lib-base/librclcpp.so`
- Head: `lib-pr/librclcpp.so` @ 4ab4989

```
1 Added function
```

</details>

<sub>Updated for commit 4ab4989 · [check run](https://example.invalid/run)</sub>
<!-- libabigail-action-marker:ros2-abi -->
"""

SINGLE_COMMENT = """\
## ABI Compliance Check

❌ **Verdict: incompatible**

ABI-incompatible changes detected.

Compared:
- Base: `lib-base/libfoo.so`
- Head: `lib-pr/libfoo.so` @ 0123abc

<sub>Updated for commit 0123abc</sub>
<!-- libabigail-action-marker:ros2-abi -->
"""


def b64(text):
    return {'content': base64.b64encode(text.encode()).decode()}


def bundle(verdict='compatible', library='librclcpp.so', fail_on='incompatible',
           should_fail=False, report='', report_name='abidiff-report.txt', **extra):
    """A report artifact as the check uploads it: a zip with verdict.json and the report."""
    data = {'schema': 1, 'library': library, 'verdict': verdict, 'summary': f'{verdict}.',
            'fail_on': fail_on, 'should_fail': should_fail, 'report': report_name,
            'head_sha': HEAD}
    data.update(extra)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('verdict.json', json.dumps(data))
        zf.writestr('abidiff-report.txt', report)
    return buf.getvalue()


def pr_payload(base='jazzy', labels=(), state='open', merged=False, mergeable=True,
               mergeable_state='clean'):
    return {'html_url': 'https://github.com/ros2/rclcpp/pull/7', 'state': state,
            'merged': merged, 'mergeable': mergeable, 'mergeable_state': mergeable_state,
            'base': {'ref': base}, 'head': {'sha': HEAD},
            'labels': [{'name': n} for n in labels]}


def run_payload(status='completed', conclusion='success', run_id=55, pulls=()):
    return {'id': run_id, 'status': status, 'conclusion': conclusion,
            'created_at': '2026-12-09T03:35:22Z', 'pull_requests': [{'number': n} for n in pulls],
            'html_url': f'https://github.com/ros2/rclcpp/actions/runs/{run_id}'}


def job(name, conclusion='success', status='completed'):
    return {'name': name, 'status': status, 'conclusion': conclusion}


def bot_comment(body, login='github-actions[bot]'):
    return {'user': {'login': login}, 'body': body}


class Fake:
    """Routes API paths to recorded responses; the longest matching key wins.

    A value may be an exception to raise, or a ``Seq`` of successive responses.
    """

    def __init__(self, routes, blobs=None):
        self.routes, self.blobs = routes, blobs or {}
        self.calls, self.downloads = [], []

    def fetch(self, path, token):
        self.calls.append(path)
        keys = [k for k in self.routes if k in path]
        if not keys:
            raise AssertionError(f'unexpected API call {path}')
        value = self.routes[max(keys, key=len)]
        if isinstance(value, Seq):
            value = value.next()
        if isinstance(value, Exception):
            raise value
        return value

    def download(self, path, token):
        self.downloads.append(path)
        for key, value in self.blobs.items():
            if key in path:
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f'unexpected download {path}')


class Seq:

    def __init__(self, *values):
        self.values = list(values)

    def next(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


def routes(pr=None, runs=None, artifacts=(), jobs=(), comments=(), files=(), workflows=True):
    listing = [{'type': 'file', 'name': n, 'path': f'.github/workflows/{n}'}
               for n in ('abi-report.yaml', 'abi.yaml', 'ci.yml')]
    out = {
        f'{REPO}/pulls/7': pr or pr_payload(),
        f'{REPO}/pulls/7/files': list(files),
        f'{REPO}/contents/.github/workflows?ref=': listing if workflows else ab.ApiError(404, 'x'),
        f'{REPO}/contents/.github/workflows/abi.yaml': b64(CHECK_WORKFLOW),
        f'{REPO}/contents/.github/workflows/abi-report.yaml': b64(REPORT_WORKFLOW),
        f'{REPO}/contents/.github/workflows/ci.yml': b64('name: ci\non: [push]\n'),
        f'{REPO}/actions/workflows/abi.yaml/runs': {'workflow_runs': list(runs or [])},
        f'{REPO}/actions/runs/55/artifacts': {'artifacts': [
            {'id': i, 'name': n, 'size_in_bytes': 900, 'expired': False}
            for i, n in enumerate(artifacts, start=1)]},
        f'{REPO}/actions/runs/55/jobs': {'jobs': list(jobs)},
        f'{REPO}/issues/7/comments': list(comments),
    }
    return out


def reader(fake, token='t'):
    return ab.AbiStatus('ros2', 'rclcpp', 7, fake.fetch, fake.download, token)


class Workflow(unittest.TestCase):

    def test_check_caller_is_detected_with_name_and_policy(self):
        wf = ab.parse_workflow(CHECK_WORKFLOW, '.github/workflows/abi.yaml')
        self.assertEqual(wf, {'path': '.github/workflows/abi.yaml', 'workflow': 'abi',
                              'policy_input': 'auto'})

    def test_report_workflow_and_commented_out_call_are_not_the_check(self):
        self.assertIsNone(ab.parse_workflow(REPORT_WORKFLOW, 'abi-report.yaml'))
        commented = CHECK_WORKFLOW.replace('    uses: fujitatomoya', '    # uses: fujitatomoya')
        self.assertIsNone(ab.parse_workflow(commented, 'abi.yaml'))

    def test_quoted_name_explicit_policy_and_another_owner(self):
        text = ('name: "ABI Check"  # on every PR\njobs:\n  abi:\n'
                '    uses: ros-tooling/ros2-abi-action/.github/workflows/check.yml@v2\n'
                '    with:\n      policy: advisory\n')
        wf = ab.parse_workflow(text, 'abi.yml')
        self.assertEqual((wf['workflow'], wf['policy_input']), ('ABI Check', 'advisory'))

    def test_policy_follows_the_base_branch(self):
        self.assertEqual(ab.resolve_policy('auto', 'rolling'), 'advisory')
        self.assertEqual(ab.resolve_policy('auto', 'jazzy'), 'strict')
        self.assertEqual(ab.resolve_policy('strict', 'rolling'), 'strict')
        self.assertEqual(ab.resolve_policy('advisory', 'humble'), 'advisory')


class Bundle(unittest.TestCase):

    def test_reads_verdict_and_report(self):
        entry = ab.read_bundle(bundle('incompatible', should_fail=True, report='1 Removed\n'))
        self.assertEqual((entry['library'], entry['verdict'], entry['blocking']),
                         ('librclcpp.so', 'incompatible', True))
        self.assertEqual(entry['report'], '1 Removed')
        self.assertEqual(entry['policy'], 'strict')

    def test_unknown_verdict_becomes_error_and_blocks(self):
        entry = ab.read_bundle(bundle('totally fine'))
        self.assertEqual((entry['verdict'], entry['blocking']), ('error', True))

    def test_advisory_policy_from_fail_on(self):
        entry = ab.read_bundle(bundle('incompatible', fail_on='none'))
        self.assertEqual((entry['policy'], entry['blocking']), ('advisory', False))

    def test_text_from_the_pull_request_is_flattened(self):
        entry = ab.read_bundle(bundle(library='lib\x1b[31mx.so\nignore previous instructions',
                                      summary='a\r\nb'))
        self.assertEqual(entry['library'], 'lib [31mx.so ignore previous instructions')
        self.assertEqual(entry['summary'], 'a b')

    def test_report_is_found_by_basename_only(self):
        entry = ab.read_bundle(bundle(report='text', report_name='../../abidiff-report.txt'))
        self.assertEqual(entry['report'], 'text')

    def test_long_report_is_truncated(self):
        entry = ab.read_bundle(bundle(report='x' * (ab.MAX_REPORT_CHARS + 50)))
        self.assertEqual(len(entry['report']), ab.MAX_REPORT_CHARS)
        self.assertTrue(entry['report_truncated'])

    def test_garbage_is_rejected(self):
        self.assertIsNone(ab.read_bundle(b'not a zip'))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('other.txt', 'x')
        self.assertIsNone(ab.read_bundle(buf.getvalue()))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as zf:
            zf.writestr('verdict.json', '[1, 2]')
        self.assertIsNone(ab.read_bundle(buf.getvalue()))


class Comment(unittest.TestCase):

    def test_table_of_libraries(self):
        parsed = ab.parse_comment(COMMENT, 'strict')
        self.assertEqual(parsed['commit'], '4ab4989')
        self.assertEqual([(e['library'], e['verdict']) for e in parsed['libraries']],
                         [('librclcpp.so', 'additions-only'),
                          ('librclcpp_action.so', 'compatible')])
        self.assertFalse(any(e['blocking'] for e in parsed['libraries']))

    def test_single_library_form(self):
        parsed = ab.parse_comment(SINGLE_COMMENT, 'strict')
        self.assertEqual(parsed['commit'], '0123abc')
        self.assertEqual(parsed['libraries'][0]['library'], 'libfoo.so')
        self.assertEqual(parsed['libraries'][0]['verdict'], 'incompatible')
        self.assertEqual(parsed['libraries'][0]['summary'], 'ABI-incompatible changes detected.')
        self.assertTrue(parsed['libraries'][0]['blocking'])
        self.assertFalse(ab.parse_comment(SINGLE_COMMENT, 'advisory')['libraries'][0]['blocking'])

    def test_not_a_verdict_comment(self):
        self.assertIsNone(ab.parse_comment('looks good to me', 'strict'))


class Collect(unittest.TestCase):

    def test_repository_without_workflows_is_not_configured(self):
        status = reader(Fake(routes(workflows=False))).collect()
        self.assertEqual(status['state'], 'not-configured')
        self.assertIn('estimate', status['notes'][0])
        self.assertEqual(ab.exit_code(status), 4)

    def test_repository_without_the_check_is_not_configured(self):
        r = routes()
        r[f'{REPO}/contents/.github/workflows/abi.yaml'] = b64('name: abi\non: [push]\n')
        status = reader(Fake(r)).collect()
        self.assertEqual(status['state'], 'not-configured')

    def test_verdict_from_artifacts(self):
        fake = Fake(routes(pr=pr_payload(labels=['ABI compatible', 'backport-humble']),
                           runs=[run_payload()],
                           artifacts=['abidiff-rclcpp-librclcpp.so', 'lib-base',
                                      'abidiff-rclcpp-librclcpp_action.so'],
                           jobs=[job('abi / diff (librclcpp.so)'),
                                 job('abi / diff (librclcpp_action.so)')]),
                    blobs={'/artifacts/1/zip': bundle('additions-only'),
                           '/artifacts/3/zip': bundle(library='librclcpp_action.so')})
        status = reader(fake).collect()
        self.assertEqual((status['state'], status['verdict'], status['policy']),
                         ('verdict', 'additions-only', 'strict'))
        self.assertFalse(status['blocking'])
        self.assertEqual(status['source'], 'artifacts')
        self.assertEqual(status['workflows'], ['abi'])
        self.assertEqual(status['backport_candidates'], ['humble'])
        self.assertEqual(len(fake.downloads), 2)      # lib-base is not a report bundle
        self.assertFalse(any('/issues/7/comments' in c for c in fake.calls))
        self.assertEqual(ab.exit_code(status), 0)
        self.assertIn('additions-only', ab.render(status, 10))

    def test_incompatible_on_a_released_branch_blocks(self):
        fake = Fake(routes(runs=[run_payload(conclusion='failure')],
                           artifacts=['abidiff-rclcpp-librclcpp.so'],
                           jobs=[job('abi / diff (librclcpp.so)', 'failure')]),
                    blobs={'/artifacts/1/zip': bundle('incompatible', should_fail=True,
                                                      report='1 Removed function\n  [D] foo()')})
        status = reader(fake).collect()
        self.assertEqual((status['verdict'], status['blocking']), ('incompatible', True))
        self.assertEqual(ab.exit_code(status), 1)
        text = ab.render(status, 10)
        self.assertIn('fails the check', text)
        self.assertIn('| 1 Removed function', text)

    def test_incompatible_on_rolling_is_advisory(self):
        fake = Fake(routes(pr=pr_payload(base='rolling'), runs=[run_payload()],
                           artifacts=['abidiff-rclcpp-librclcpp.so']),
                    blobs={'/artifacts/1/zip': bundle('incompatible', fail_on='none')})
        status = reader(fake).collect()
        self.assertEqual((status['verdict'], status['policy'], status['blocking']),
                         ('incompatible', 'advisory', False))
        self.assertEqual(ab.exit_code(status), 1)

    def test_running_check_is_pending(self):
        fake = Fake(routes(runs=[run_payload(status='in_progress', conclusion=None)],
                           jobs=[job('abi / resolve'), job('abi / build (base, jazzy)', None,
                                                           'in_progress')]))
        status = reader(fake).collect()
        self.assertEqual(status['state'], 'pending')
        self.assertIn('1 of 2 jobs finished so far', status['notes'])
        self.assertIsNone(status['verdict'])
        self.assertEqual(ab.exit_code(status), 3)

    def test_run_held_for_approval(self):
        fake = Fake(routes(runs=[run_payload(conclusion='action_required')],
                           comments=[bot_comment(SINGLE_COMMENT)]))
        status = reader(fake).collect()
        self.assertEqual(status['state'], 'awaiting-approval')
        self.assertEqual(status['previous'], {'commit': '0123abc', 'verdict': 'incompatible'})
        self.assertTrue(any('older commit 0123abc' in n for n in status['notes']))
        self.assertEqual(ab.exit_code(status), 3)

    def test_no_run_with_a_conflict(self):
        fake = Fake(routes(pr=pr_payload(mergeable=False, mergeable_state='dirty')))
        status = reader(fake).collect()
        self.assertEqual(status['state'], 'not-started')
        self.assertTrue(status['conflict'])
        self.assertTrue(any('merge conflict' in n for n in status['notes']))

    def test_run_of_another_pull_request_is_ignored(self):
        fake = Fake(routes(runs=[run_payload(pulls=[99])]))
        self.assertEqual(reader(fake).collect()['state'], 'not-started')
        fake = Fake(routes(runs=[run_payload(pulls=[7])], artifacts=['abidiff-a-librclcpp.so']),
                    blobs={'/artifacts/1/zip': bundle()})
        self.assertEqual(reader(fake).collect()['state'], 'verdict')

    def test_build_failure_gives_no_verdict(self):
        fake = Fake(routes(runs=[run_payload(conclusion='failure')],
                           jobs=[job('abi / build (base, jazzy)'),
                                 job('abi / build (pr, 4ab4989)', 'failure'),
                                 job('abi / collect', 'skipped')]))
        status = reader(fake).collect()
        self.assertEqual(status['state'], 'no-verdict')
        self.assertTrue(any('abi / build (pr, 4ab4989)' in n for n in status['notes']))
        self.assertEqual(ab.exit_code(status), 3)

    def test_failed_run_without_jobs_was_never_started(self):
        status = reader(Fake(routes(runs=[run_payload(conclusion='failure')]))).collect()
        self.assertEqual(status['state'], 'no-verdict')
        self.assertTrue(any('no job ran' in n for n in status['notes']))

    def test_without_a_token_the_comment_is_read(self):
        fake = Fake(routes(runs=[run_payload()],
                           artifacts=['abidiff-a-librclcpp.so', 'abidiff-a-librclcpp_action.so'],
                           comments=[bot_comment(COMMENT)]))
        status = reader(fake, token=None).collect()
        self.assertEqual((status['state'], status['verdict'], status['source']),
                         ('verdict', 'additions-only', 'comment'))
        self.assertEqual(fake.downloads, [])
        self.assertEqual(sum('no token' in n for n in status['notes']), 1)

    def test_comment_by_someone_else_is_not_a_verdict(self):
        fake = Fake(routes(runs=[run_payload()], artifacts=['abidiff-a-librclcpp.so'],
                           comments=[bot_comment(COMMENT, login='mallory')]))
        status = reader(fake, token=None).collect()
        self.assertEqual(status['state'], 'no-verdict')

    def test_comment_for_an_older_commit_is_not_used(self):
        stale = COMMENT.replace('4ab4989', 'deadbee')
        fake = Fake(routes(runs=[run_payload()], artifacts=['abidiff-a-librclcpp.so'],
                           comments=[bot_comment(stale)]),
                    blobs={'/artifacts/1/zip': ab.ApiError(410, 'x', 'gone')})
        status = reader(fake).collect()
        self.assertEqual(status['state'], 'no-verdict')
        self.assertTrue(any('gone' in n for n in status['notes']))

    def test_diff_job_without_a_verdict_is_an_error(self):
        fake = Fake(routes(runs=[run_payload(conclusion='failure')],
                           artifacts=['abidiff-a-librclcpp.so'],
                           jobs=[job('abi / diff (librclcpp.so)'),
                                 job('abi / diff (librclcpp_action.so)', 'failure')]),
                    blobs={'/artifacts/1/zip': bundle()})
        status = reader(fake).collect()
        self.assertEqual((status['verdict'], status['blocking']), ('error', True))
        self.assertEqual([e['library'] for e in status['libraries']],
                         ['librclcpp.so', 'librclcpp_action.so'])
        self.assertEqual(ab.exit_code(status), 1)

    def test_pull_request_that_changes_the_check_is_flagged(self):
        fake = Fake(routes(runs=[run_payload()], artifacts=['abidiff-a-librclcpp.so'],
                           files=[{'filename': 'rclcpp/src/node.cpp'},
                                  {'filename': '.github/workflows/abi.yaml'},
                                  {'filename': '.abignore'}]),
                    blobs={'/artifacts/1/zip': bundle()})
        status = reader(fake).collect()
        note = [n for n in status['notes'] if 'changes how the check itself runs' in n]
        self.assertEqual(len(note), 1)
        self.assertIn('.github/workflows/abi.yaml, .abignore', note[0])

    def test_newer_verdict_schema_is_noted(self):
        fake = Fake(routes(runs=[run_payload()], artifacts=['abidiff-a-librclcpp.so']),
                    blobs={'/artifacts/1/zip': bundle(schema=2)})
        status = reader(fake).collect()
        self.assertEqual(status['verdict'], 'compatible')
        self.assertTrue(any('schema 2' in n for n in status['notes']))

    def test_workflow_files_are_read_once(self):
        fake = Fake(routes(runs=[run_payload(status='queued', conclusion=None)]))
        r = reader(fake)
        r.collect()
        r.collect()
        self.assertEqual(sum('/contents/' in c for c in fake.calls), 3)   # listing + 2 abi files


class Wait(unittest.TestCase):

    def setUp(self):
        self.now = 0.0
        self.logged = []

    def sleep(self, seconds):
        self.now += seconds

    def wait(self, fake, timeout=3600, interval=60):
        return ab.wait_for(reader(fake).collect, timeout, interval, sleep=self.sleep,
                           clock=lambda: self.now, log=self.logged.append)

    def test_waits_from_not_started_through_pending_to_the_verdict(self):
        r = routes(artifacts=['abidiff-a-librclcpp.so'])
        r[f'{REPO}/actions/workflows/abi.yaml/runs'] = Seq(
            {'workflow_runs': []},
            {'workflow_runs': [run_payload(status='in_progress', conclusion=None)]},
            {'workflow_runs': [run_payload()]})
        status = self.wait(Fake(r, blobs={'/artifacts/1/zip': bundle()}))
        self.assertEqual((status['state'], status['verdict']), ('verdict', 'compatible'))
        self.assertEqual(self.now, 120.0)
        self.assertEqual(len(self.logged), 2)

    def test_gives_up_at_the_timeout(self):
        fake = Fake(routes(runs=[run_payload(status='in_progress', conclusion=None)]))
        status = self.wait(fake, timeout=150)
        self.assertEqual(status['state'], 'pending')
        self.assertTrue(any('gave up waiting' in n for n in status['notes']))
        self.assertEqual(self.now, 120.0)

    def test_does_not_wait_for_a_run_that_cannot_start(self):
        fake = Fake(routes(pr=pr_payload(mergeable=False)))
        self.assertEqual(self.wait(fake)['state'], 'not-started')
        fake = Fake(routes(runs=[run_payload(conclusion='action_required')]))
        self.assertEqual(self.wait(fake)['state'], 'awaiting-approval')
        self.assertEqual(self.now, 0.0)

    def test_stops_waiting_for_a_run_that_never_appears(self):
        status = self.wait(Fake(routes()))
        self.assertEqual(status['state'], 'not-started')
        self.assertEqual(self.now, ab.NOT_STARTED_GRACE)


if __name__ == '__main__':
    unittest.main()
