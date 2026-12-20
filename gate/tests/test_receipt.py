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

import argparse
import contextlib
import io
import json
import unittest

from tests import helpers
from ros2_gate import __version__, cli, commit, profile as profile_mod, receipt
from ros2_gate.findings import ERROR, WARNING

OSRA = helpers.load_profile('osra-ros2')
DCO = helpers.load_profile('generic-dco')
APP = helpers.load_profile('app')
IDS = helpers.identities()
NAME, EMAIL = helpers.HUMAN
SIGNOFF = f'Signed-off-by: {NAME} <{EMAIL}>'


def message(*trailers):
    return 'Fix executor lifetime\n\n' + '\n'.join(trailers) + '\n'


def by_level(report, level):
    return [f.message for f in report.findings if f.level == level]


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class Line(unittest.TestCase):

    def test_names_the_tool_the_version_and_the_profile(self):
        self.assertEqual(receipt.line(OSRA, '1.2.3'), 'Checked-by: ros2-gate:1.2.3 [osra-ros2]')

    def test_the_line_parses_back(self):
        for prof in (OSRA, DCO, APP):
            trailers = commit.parse_trailers(message(receipt.line(prof)))
            found, malformed = receipt.find(trailers)
            self.assertEqual(found, [receipt.Receipt(__version__, prof.id)])
            self.assertEqual(malformed, [])


class Mode(unittest.TestCase):

    def test_shipped_profiles(self):
        self.assertEqual(receipt.mode(OSRA), 'recommended')
        self.assertEqual(receipt.mode(DCO), 'recommended')
        self.assertEqual(receipt.mode(APP), 'off')

    def test_a_profile_without_the_rule_is_off(self):
        self.assertEqual(receipt.mode(profile_mod.Profile('old', {'rules': {}})), 'off')

    def test_an_unknown_value_is_off_and_there_is_no_required(self):
        for value in ('required', 'on', True, None):
            prof = profile_mod.Profile('odd', {'rules': {'receipt': {'commit_trailer': value}}})
            self.assertEqual(receipt.mode(prof), 'off', value)


class Find(unittest.TestCase):

    def test_a_person_or_another_tool_is_left_alone(self):
        trailers = commit.parse_trailers(message(
            'Checked-by: Jane Developer <jane@example.com>', 'Checked-by: checkpatch',
            'Checked-by: ros2-gateway:1.0 [x]', 'Reviewed-by: ros2-gate:0.4.1 [osra-ros2]'))
        self.assertEqual(receipt.find(trailers), ([], []))

    def test_malformed_values(self):
        for value in ('ros2-gate', 'ros2-gate:0.4.1', 'ros2-gate:0.4.1 osra-ros2',
                      'ros2-gate:latest [osra-ros2]', 'ros2-gate 0.4.1 [osra-ros2]',
                      'ros2-gate:0.4.1 [osra ros2]', 'ros2-gate:0.4.1 []'):
            found, malformed = receipt.find([('checked-by', value)])
            self.assertEqual((found, malformed), ([], [value]), value)

    def test_versions(self):
        for version in ('0.4.1', '1.0', '2', '0.5.0-rc.1', '0.5.0+local'):
            self.assertEqual(receipt.parse(f'ros2-gate:{version} [app]'),
                             receipt.Receipt(version, 'app'), version)


class CheckMessage(unittest.TestCase):

    def check(self, text, prof=OSRA):
        return commit.check_message(text, NAME, EMAIL, prof, IDS)

    def test_a_receipt_of_this_profile_adds_no_finding(self):
        with_receipt = self.check(message(receipt.line(OSRA), SIGNOFF))
        without = self.check(message(SIGNOFF))
        self.assertTrue(with_receipt.ok, with_receipt.format_text())
        self.assertEqual([f.to_dict() for f in with_receipt.findings],
                         [f.to_dict() for f in without.findings])

    def test_a_receipt_is_checked_where_the_profile_writes_none(self):
        self.assertTrue(self.check(message(receipt.line(APP)), APP).ok)
        report = self.check(message('Checked-by: ros2-gate'), APP)
        self.assertEqual(len(by_level(report, ERROR)), 1)

    def test_a_malformed_receipt_is_an_error_with_the_line_to_use(self):
        report = self.check(message('Checked-by: ros2-gate:0.4.1', SIGNOFF))
        self.assertFalse(report.ok)
        self.assertIn('malformed ros2-gate receipt', by_level(report, ERROR)[0])
        fix = next(f.fix for f in report.findings if f.level == ERROR)
        self.assertIn(receipt.line(OSRA), fix)

    def test_a_receipt_of_another_profile_is_a_warning(self):
        report = self.check(message(receipt.line(DCO), SIGNOFF))
        self.assertTrue(report.ok, report.format_text())
        warnings = by_level(report, WARNING)
        self.assertEqual(len(warnings), 1)
        self.assertIn('made under profile generic-dco', warnings[0])
        self.assertIn('runs under osra-ros2', warnings[0])

    def test_a_receipt_on_a_commit_that_fails_does_not_hold(self):
        report = self.check(message(receipt.line(OSRA, '0.4.1')))
        errors = by_level(report, ERROR)
        self.assertEqual(len(errors), 1)
        self.assertIn('missing Signed-off-by', errors[0])
        warnings = by_level(report, WARNING)
        self.assertEqual(len(warnings), 1)
        self.assertIn('the same check fails here', warnings[0])
        self.assertIn('ros2-gate 0.4.1', warnings[0])

    def test_a_failing_commit_of_another_profile_gets_the_profile_warning_only(self):
        report = self.check(message(receipt.line(APP)))
        self.assertFalse(report.ok)
        warnings = by_level(report, WARNING)
        self.assertEqual(len(warnings), 1)
        self.assertIn('made under profile app', warnings[0])

    def test_a_trailer_of_somebody_else_adds_no_finding(self):
        report = self.check(message('Checked-by: Jane Developer <jane@example.com>', SIGNOFF))
        self.assertTrue(report.ok, report.format_text())
        self.assertEqual(by_level(report, WARNING), [])


class CheckRange(unittest.TestCase):

    def test_the_range_counts_the_receipts(self):
        repo = helpers.new_repo()
        base = helpers.commit(repo, 'base', signoff=True)
        helpers.commit(repo, 'by hand', signoff=True)
        helpers.commit(repo, f'through the kit\n\n{receipt.line(OSRA)}', signoff=True)
        report = commit.check_range(OSRA, IDS, base=base, cwd=repo)
        self.assertTrue(report.ok, report.format_text())
        self.assertTrue(any('1 of 2 commit(s) carry a ros2-gate receipt' in f.message
                            for f in report.findings), report.format_text())

    def test_no_line_without_a_receipt(self):
        repo = helpers.new_repo()
        base = helpers.commit(repo, 'base', signoff=True)
        helpers.commit(repo, 'by hand', signoff=True)
        report = commit.check_range(OSRA, IDS, base=base, cwd=repo)
        self.assertFalse(any('receipt' in f.message for f in report.findings))

    def test_a_malformed_receipt_fails_the_range(self):
        repo = helpers.new_repo()
        base = helpers.commit(repo, 'base', signoff=True)
        helpers.commit(repo, 'typed by hand\n\nChecked-by: ros2-gate osra-ros2', signoff=True)
        report = commit.check_range(OSRA, IDS, base=base, cwd=repo)
        self.assertFalse(report.ok)
        self.assertFalse(any('carry a ros2-gate receipt' in f.message for f in report.findings))


class Cli(unittest.TestCase):

    def test_prints_the_trailer(self):
        code, out, _ = run_cli('--profile', 'osra-ros2', 'receipt')
        self.assertEqual(code, cli.PASS)
        self.assertEqual(out, f'Checked-by: ros2-gate:{__version__} [osra-ros2]\n')

    def test_prints_nothing_on_stdout_where_the_profile_asks_for_none(self):
        code, out, err = run_cli('--profile', 'app', 'receipt')
        self.assertEqual(code, cli.PASS)
        self.assertEqual(out, '')
        self.assertIn('asks for no receipt', err)

    def test_json(self):
        code, out, _ = run_cli('--profile', 'generic-dco', '--json', 'receipt')
        self.assertEqual(code, cli.PASS)
        self.assertEqual(json.loads(out), {
            'profile': 'generic-dco', 'version': __version__, 'mode': 'recommended',
            'trailer': f'Checked-by: ros2-gate:{__version__} [generic-dco]'})
        code, out, _ = run_cli('--profile', 'app', '--json', 'receipt')
        self.assertEqual(json.loads(out)['trailer'], None)

    def test_a_profile_id_that_cannot_be_written_is_refused(self):
        prof = profile_mod.Profile('my profile',
                                   {'rules': {'receipt': {'commit_trailer': 'recommended'}}})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.cmd_receipt(argparse.Namespace(json=False), prof)
        self.assertEqual(code, cli.USAGE)
        self.assertEqual(out.getvalue(), '')

    def test_check_commit_reads_the_receipt_of_a_commit(self):
        repo = helpers.new_repo()
        helpers.commit(repo, f'through the kit\n\n{receipt.line(DCO)}', signoff=True)
        code, out, _ = run_cli('--cwd', repo, '--profile', 'osra-ros2', 'check-commit')
        self.assertEqual(code, cli.PASS)
        self.assertIn('made under profile generic-dco', out)
        code, out, _ = run_cli('--cwd', repo, '--profile', 'generic-dco', 'check-commit')
        self.assertEqual(code, cli.PASS)
        self.assertNotIn('warning', out)


if __name__ == '__main__':
    unittest.main()
