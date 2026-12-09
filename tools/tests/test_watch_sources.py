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

"""Unit tests with recorded response shapes; no network."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import watch_sources as ws  # noqa: E402

PAGE = 'https://docs.ros.org/en/rolling/The-ROS2-Project/Contributing/Developer-Guide.html'
BLOB = ('https://github.com/ros2/ros2_documentation/blob/rolling/'
        'source/The-ROS2-Project/Contributing/Developer-Guide.rst')
CONTENTS = ('https://api.github.com/repos/ros2/ros2_documentation/contents/'
            'source/The-ROS2-Project/Contributing/Developer-Guide.rst?ref=rolling')
REPO = 'https://github.com/ros2/.github'


class FakeFetch:
    """Routes URLs to recorded responses and records the calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, token=None, accept='text/html'):
        self.calls.append((url, token, accept))
        body = self.routes[url]
        return body if isinstance(body, bytes) else json.dumps(body).encode()


def html_page(article: str, versions: str) -> bytes:
    return (f'<html><head><title>t</title></head><body><nav>Releases {versions}</nav>'
            f'<div itemprop="articleBody"><p>{article}</p></div></body></html>').encode()


class CurrentHashTest(unittest.TestCase):

    def hash_of(self, url, routes, token='tok'):
        fake = FakeFetch(routes)
        with mock.patch.object(ws, 'fetch', fake):
            return ws.current_hash(url, token), fake.calls

    def test_file_url_gives_the_blob_sha_on_that_branch(self):
        got, calls = self.hash_of(BLOB, {CONTENTS: {'type': 'file', 'sha': 'abc123'}})
        self.assertEqual(got, 'blob:abc123')
        self.assertEqual(calls, [(CONTENTS, 'tok', 'application/vnd.github+json')])

    def test_file_url_path_is_quoted(self):
        url = 'https://github.com/o/r/blob/main/docs/a b.md'
        api = 'https://api.github.com/repos/o/r/contents/docs/a%20b.md?ref=main'
        got, _ = self.hash_of(url, {api: {'type': 'file', 'sha': 'f00'}})
        self.assertEqual(got, 'blob:f00')

    def test_file_url_that_names_a_directory_is_an_error(self):
        url = 'https://github.com/o/r/blob/main/docs'
        api = 'https://api.github.com/repos/o/r/contents/docs?ref=main'
        with self.assertRaises(ValueError):
            self.hash_of(url, {api: [{'type': 'file', 'sha': 'f00', 'path': 'docs/a.md'}]})

    def test_repository_url_gives_the_default_branch_tree_sha(self):
        routes = {
            'https://api.github.com/repos/ros2/.github': {'default_branch': 'rolling'},
            'https://api.github.com/repos/ros2/.github/commits/rolling':
                {'commit': {'tree': {'sha': 'tree1'}}},
        }
        got, calls = self.hash_of(REPO, routes)
        self.assertEqual(got, 'tree:tree1')
        self.assertEqual(len(calls), 2)

    def test_discourse_topic_ignores_counters_outside_the_first_post(self):
        url = 'https://discourse.openrobotics.org/t/some-topic/123'
        api = 'https://discourse.openrobotics.org/t/123.json'

        def topic(views):
            return {'title': 'Policy', 'views': views,
                    'post_stream': {'posts': [{'cooked': '<p>Disclose the tool.</p>'}]}}

        first, _ = self.hash_of(url, {api: topic(10)})
        second, _ = self.hash_of(url, {api: topic(99)})
        self.assertTrue(first.startswith('post:'))
        self.assertEqual(first, second)

    def test_page_hash_ignores_markup_and_whitespace(self):
        # Each tag becomes a space, so the two differ only in markup and whitespace.
        a, _ = self.hash_of(PAGE, {PAGE: b'<p>Sign  off\n <b>every</b> commit.</p>'})
        b, _ = self.hash_of(PAGE, {PAGE: b'<div>Sign off every commit.</div>'})
        self.assertTrue(a.startswith('text:'))
        self.assertEqual(a, b)

    def test_page_hash_changes_with_the_site_navigation(self):
        # The reason a rendered documentation page is watched through its source file:
        # the article is the same, and only the version list around it differs.
        before, _ = self.hash_of(PAGE, {PAGE: html_page('Sign off every commit.', 'Kilted')})
        after, _ = self.hash_of(PAGE, {PAGE: html_page('Sign off every commit.', 'Kilted (EOL)')})
        self.assertNotEqual(before, after)


class MainTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sources = Path(tmp.name) / 'sources.json'
        sources = {
            'guide': {'title': 'guide', 'url': PAGE, 'verified': '2026-11-25',
                      'sha256': 'blob:old', 'watch_url': BLOB},
            'templates': {'title': 'templates', 'url': REPO,
                          'verified': '2026-11-25', 'sha256': 'tree:same'},
        }
        self.sources.write_text(json.dumps({'sources': sources}), encoding='utf-8')

    def run_main(self, hashes, *argv):
        seen = []

        def fake_hash(url, token=None):
            seen.append(url)
            value = hashes[url]
            if isinstance(value, Exception):
                raise value
            return value

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ws, 'SOURCES', self.sources), \
                mock.patch.object(ws, 'get_token', lambda: None), \
                mock.patch.object(ws, 'current_hash', fake_hash), \
                mock.patch.object(sys, 'argv', ['watch_sources.py', *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ws.main()
        return code, out.getvalue(), err.getvalue(), seen

    def test_watch_url_is_fetched_instead_of_the_page(self):
        code, out, _, seen = self.run_main({BLOB: 'blob:old', REPO: 'tree:same'})
        self.assertEqual(code, 0)
        self.assertIn(BLOB, seen)
        self.assertNotIn(PAGE, seen)
        self.assertIn('no source changed', out)

    def test_change_names_the_page_and_the_watched_file(self):
        hashes = {BLOB: 'blob:new', REPO: 'tree:same'}
        code, out, _, _ = self.run_main(hashes, '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['changed'], [{
            'id': 'guide', 'url': PAGE, 'watched': BLOB, 'stored': 'blob:old',
            'current': 'blob:new', 'verified': '2026-11-25'}])
        code, out, _, _ = self.run_main(hashes)
        self.assertEqual(code, 1)
        self.assertIn(f'changed: guide {PAGE} (last verified 2026-11-25), watched at {BLOB}', out)

    def test_change_without_watch_url_names_only_the_url(self):
        code, out, _, _ = self.run_main({BLOB: 'blob:old', REPO: 'tree:new'})
        self.assertEqual(code, 1)
        self.assertIn(f'changed: templates {REPO} (last verified 2026-11-25)\n', out)
        self.assertNotIn('watched at', out)

    def test_fetch_error_is_reported_and_fails(self):
        hashes = {BLOB: ValueError('not a file'), REPO: 'tree:same'}
        code, out, _, _ = self.run_main(hashes, '--json')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)['errors'], [
            {'id': 'guide', 'url': PAGE, 'watched': BLOB, 'error': 'not a file'}])
        code, _, err, _ = self.run_main(hashes)
        self.assertEqual(code, 1)
        self.assertIn(f'error: guide {PAGE}: not a file, watched at {BLOB}', err)

    def test_update_stores_the_current_hashes(self):
        hashes = {BLOB: 'blob:new', REPO: 'tree:same'}
        code, out, _, _ = self.run_main(hashes, '--update')
        self.assertEqual(code, 0)
        self.assertIn('stored hashes for 2 source(s)', out)
        stored = json.loads(self.sources.read_text(encoding='utf-8'))['sources']
        self.assertEqual(stored['guide']['sha256'], 'blob:new')
        self.assertEqual(stored['guide']['watch_url'], BLOB)
        self.assertNotEqual(stored['guide']['verified'], '2026-11-25')
        code, out, _, _ = self.run_main(hashes)
        self.assertEqual(code, 0)
        self.assertIn('no source changed', out)


if __name__ == '__main__':
    unittest.main()
