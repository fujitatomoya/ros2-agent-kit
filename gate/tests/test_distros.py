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

"""G8 data: the distributions, their end of life, and the refs that name a distribution."""

import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers
from ros2_gate import distros, profile as profile_mod

DAY = datetime.date(2026, 12, 9)


class PolicyFile(unittest.TestCase):
    """The shipped policy/distributions.json, which the CI matrix reads as well."""

    def setUp(self):
        path = profile_mod.DEFAULT_POLICY_DIR / 'distributions.json'
        self.data = json.loads(path.read_text(encoding='utf-8'))

    def test_names_are_unique_and_dates_are_iso(self):
        names = [entry['name'] for entry in self.data['distributions']]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn('rolling', names)
        for entry in self.data['distributions']:
            self.assertEqual(entry['name'], entry['name'].lower())
            if entry['eol'] is not None:
                datetime.date.fromisoformat(entry['eol'])
        datetime.date.fromisoformat(self.data['verified'])

    def test_entries_active_when_verified_carry_what_the_matrix_needs(self):
        for entry in self.data['distributions']:
            if entry['eol'] is None or entry['eol'] >= self.data['verified']:
                for key in ('ubuntu', 'python', 'image_verified'):
                    self.assertIn(key, entry, entry['name'])

    def test_every_entry_is_loaded(self):
        loaded = [d.name for d in distros.load()]
        self.assertEqual(loaded, [entry['name'] for entry in self.data['distributions']])


class EndOfLife(unittest.TestCase):

    def test_active_until_the_eol_date_has_passed(self):
        kilted = distros.find('kilted', distros.load())
        self.assertEqual(kilted.eol, datetime.date(2026, 11, 30))
        self.assertFalse(kilted.end_of_life(datetime.date(2026, 11, 30)))
        self.assertTrue(kilted.end_of_life(datetime.date(2026, 12, 1)))
        rolling = distros.find('Rolling', distros.load())
        self.assertFalse(rolling.end_of_life(datetime.date(2099, 1, 1)))

    def test_active_names_follow_the_date(self):
        known = distros.load()
        self.assertEqual(distros.active_names(known, DAY),
                         ['humble', 'jazzy', 'lyrical', 'rolling'])
        self.assertEqual(distros.active_names(known, datetime.date(2026, 11, 30)),
                         ['humble', 'jazzy', 'kilted', 'lyrical', 'rolling'])
        self.assertEqual(distros.active_names(known, datetime.date(2027, 6, 1)),
                         ['jazzy', 'lyrical', 'rolling'])

    def test_refs_that_name_an_end_of_life_distribution(self):
        for ref in ('kilted', 'Kilted', 'upstream/kilted', 'origin/iron', 'refs/heads/kilted',
                    'refs/remotes/upstream/foxy'):
            hit = distros.end_of_life_target(ref, day=DAY)
            self.assertIsNotNone(hit, ref)
            self.assertEqual(hit[1], ['humble', 'jazzy', 'lyrical', 'rolling'], ref)
        self.assertEqual(distros.end_of_life_target('upstream/kilted', ['upstream'], DAY)[0].name,
                         'kilted')

    def test_refs_that_do_not(self):
        for ref in ('rolling', 'jazzy', 'upstream/humble', 'main', 'HEAD', 'abc1234', '',
                    'kilted-fix', 'backport/kilted/fix', 'refs/heads/fix/kilted',
                    'refs/tags/kilted'):
            self.assertIsNone(distros.end_of_life_target(ref, day=DAY), ref)
        # With the remotes known, a topic branch that ends in the name is not a distro branch.
        self.assertIsNone(distros.end_of_life_target('fix/kilted', ['origin', 'upstream'], DAY))
        self.assertIsNone(distros.end_of_life_target('fix/kilted', [], DAY))

    def test_describe_names_the_date_and_the_alternatives(self):
        text = distros.describe(*distros.end_of_life_target('kilted', day=DAY))
        self.assertIn('kilted reached end of life on 2026-11-30', text)
        self.assertIn('humble, jazzy, lyrical, rolling', text)

    def test_unreadable_policy_blocks_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(distros.load(Path(tmp)), [])
            self.assertIsNone(distros.end_of_life_target('kilted', day=DAY, directory=Path(tmp)))
            Path(tmp, 'distributions.json').write_text('not json')
            self.assertEqual(distros.load(Path(tmp)), [])
            Path(tmp, 'distributions.json').write_text(json.dumps(
                {'distributions': [{'name': 'kilted', 'eol': 'soon'}, {'eol': '2020-01-01'}, 7]}))
            # A date that cannot be read counts as no end of life.
            self.assertEqual(distros.load(Path(tmp)), [distros.Distribution('kilted', None)])


class Mode(unittest.TestCase):

    def test_shipped_profiles(self):
        self.assertEqual(distros.mode(helpers.load_profile('osra-ros2')), 'deny')
        self.assertEqual(distros.mode(helpers.load_profile('app')), 'confirm')
        self.assertEqual(distros.mode(helpers.load_profile('generic-dco')), 'confirm')

    def test_missing_rule_allows_and_unknown_value_denies(self):
        def prof(**branching):
            return profile_mod.Profile('custom', {'rules': {'branching': branching}})
        self.assertEqual(distros.mode(prof()), 'allow')
        self.assertEqual(distros.mode(profile_mod.Profile('custom', {})), 'allow')
        self.assertEqual(distros.mode(prof(eol_target='allow')), 'allow')
        self.assertEqual(distros.mode(prof(eol_target='confrim')), 'deny')


class Environment(unittest.TestCase):

    def test_today_can_be_fixed(self):
        with mock.patch.dict(os.environ, {'ROS2_GATE_TODAY': '2030-01-02'}):
            self.assertEqual(distros.today(), datetime.date(2030, 1, 2))
        with mock.patch.dict(os.environ, {'ROS2_GATE_TODAY': 'tomorrow'}):
            self.assertEqual(distros.today(), datetime.date.today())

    def test_session_note(self):
        with mock.patch.dict(os.environ, {'ROS_DISTRO': 'kilted'}):
            self.assertEqual(distros.env_note(DAY),
                             '; ROS_DISTRO=kilted, which is end of life since 2026-11-30')
            self.assertEqual(distros.env_note(datetime.date(2026, 11, 1)), '; ROS_DISTRO=kilted')
        with mock.patch.dict(os.environ, {'ROS_DISTRO': 'jazzy'}):
            self.assertEqual(distros.env_note(DAY), '; ROS_DISTRO=jazzy')
        with mock.patch.dict(os.environ):
            os.environ.pop('ROS_DISTRO', None)
            self.assertEqual(distros.env_note(DAY), '')


if __name__ == '__main__':
    unittest.main()
