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

"""Recorded hook payloads for the Claude Code / Codex adapter."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from tests import helpers

from ros2_gate import docs, evidence

ADAPTER = helpers.GATE_DIR.parent / 'adapters' / 'claude_codex_hook.py'


def run_hook(payload: dict, env=None):
    merged = dict(os.environ)
    # Start from a neutral harness: the tests may themselves run inside Claude Code or Codex.
    for name in ('ROS2_GATE_PROFILE', 'CLAUDE_PROJECT_DIR', 'PLUGIN_ROOT'):
        merged.pop(name, None)
    if env:
        merged.update(env)
    proc = subprocess.run([sys.executable, str(ADAPTER)], input=json.dumps(payload),
                          capture_output=True, text=True, env=merged)
    return proc.returncode, proc.stdout, proc.stderr


def payload(event, repo, **extra):
    base = {'session_id': 'abc', 'transcript_path': '/tmp/t.jsonl', 'cwd': repo,
            'hook_event_name': event, 'permission_mode': 'default'}
    base.update(extra)
    return base


class Adapter(unittest.TestCase):

    def setUp(self):
        self.repo = helpers.new_repo(remote='git@github.com:ros2/rclcpp.git')
        Path(self.repo, '.github').mkdir()
        shutil.copy(helpers.FIXTURES / 'ros2_PULL_REQUEST_TEMPLATE.md',
                    Path(self.repo, '.github', 'PULL_REQUEST_TEMPLATE.md'))

    def test_session_start_prints_profile(self):
        code, out, err = run_hook(payload('SessionStart', self.repo, source='startup'))
        self.assertEqual(code, 0, err)
        self.assertIn('profile osra-ros2', out)

    def test_session_start_says_when_the_distribution_is_end_of_life(self):
        day = {'ROS2_GATE_TODAY': '2026-12-09'}
        code, out, err = run_hook(payload('SessionStart', self.repo, source='startup'),
                                  env=dict(day, ROS_DISTRO='kilted'))
        self.assertEqual(code, 0, err)
        self.assertIn('ROS_DISTRO=kilted, which is end of life since 2026-11-30', out)
        code, out, err = run_hook(payload('SessionStart', self.repo, source='startup'),
                                  env=dict(day, ROS_DISTRO='jazzy'))
        self.assertIn('ROS_DISTRO=jazzy', out)
        self.assertNotIn('end of life', out)

    def test_session_start_names_branches_left_over_from_merged_work(self):
        code, out, err = run_hook(payload('SessionStart', self.repo, source='startup'))
        self.assertNotIn('Left over', out)
        helpers.commit(self.repo, 'base', signoff=True)
        helpers.git(self.repo, 'switch', '-q', '-c', 'fix-lifetime')
        helpers.commit(self.repo, 'fix', signoff=True)
        helpers.git(self.repo, 'switch', '-q', 'rolling')
        helpers.git(self.repo, 'merge', '-q', '--no-ff', '-m', 'Merge pull request #1',
                    'fix-lifetime')
        helpers.git(self.repo, 'update-ref', 'refs/remotes/origin/rolling', 'refs/heads/rolling')
        code, out, err = run_hook(payload('SessionStart', self.repo, source='startup'))
        self.assertEqual(code, 0, err)
        self.assertIn('profile osra-ros2', out)
        self.assertIn('Left over from earlier work: the work of 1 local branch is already in '
                      'its base branch (fix-lifetime)', out)
        self.assertIn('pr-cleanup', out)

    def gh(self, command, **extra):
        return payload('PreToolUse', self.repo, tool_name='Bash',
                       tool_input={'command': command}, tool_use_id='t1', **extra)

    def test_pre_tool_use_blocks_work_on_an_end_of_life_distribution(self):
        day = {'ROS2_GATE_TODAY': '2026-12-09', 'CLAUDE_PROJECT_DIR': self.repo}
        for command in ('git switch -c fix origin/kilted', 'gh pr create --base kilted --fill'):
            code, out, err = run_hook(self.gh(command), env=day)
            self.assertEqual(code, 2, command)
            self.assertIn('ros2-gate G8 blocked', err, command)
            self.assertIn('kilted reached end of life on 2026-11-30', err, command)
            self.assertEqual(out, '', command)
        code, out, err = run_hook(self.gh('git switch -c fix origin/rolling'), env=day)
        self.assertEqual(code, 0, err)

    def test_pre_tool_use_asks_before_gh_pr_create_in_claude_code(self):
        code, out, err = run_hook(self.gh('gh pr create --fill'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertEqual(code, 0, err)
        decision = json.loads(out)['hookSpecificOutput']
        self.assertEqual(decision['hookEventName'], 'PreToolUse')
        self.assertEqual(decision['permissionDecision'], 'ask')
        self.assertIn('G3', decision['permissionDecisionReason'])
        self.assertIn('confirm', decision['permissionDecisionReason'])

    def test_pre_tool_use_blocks_gh_pr_create_where_no_prompt_is_possible(self):
        cases = {
            'unknown harness': (self.gh('gh pr create --fill'), None),
            'codex payload': (self.gh('gh pr create --fill', turn_id='turn-1'),
                              {'CLAUDE_PROJECT_DIR': self.repo}),
            'codex environment': (self.gh('gh pr create --fill'),
                                  {'CLAUDE_PROJECT_DIR': self.repo, 'PLUGIN_ROOT': '/x'}),
            'bypass mode': (self.gh('gh pr create --fill', permission_mode='bypassPermissions'),
                            {'CLAUDE_PROJECT_DIR': self.repo}),
        }
        for name, (p, env) in cases.items():
            code, out, err = run_hook(p, env=env)
            self.assertEqual(code, 2, name)
            self.assertEqual(out.strip(), '', name)
            self.assertIn('G3', err, name)
            self.assertIn('let them run it', err, name)

    def test_the_fallback_carries_the_link_to_the_pull_request_form(self):
        helpers.commit(self.repo, 'base', signoff=True)
        helpers.git(self.repo, 'checkout', '-q', '-b', 'topic')
        command = 'gh pr create --title "Fix it" --base rolling'
        code, out, err = run_hook(self.gh(command))
        self.assertEqual(code, 2)
        self.assertIn('let them run it', err)
        self.assertIn('https://github.com/ros2/rclcpp/compare/rolling...topic?quick_pull=1'
                      '&title=Fix%20it', err)
        # Where the prompt is shown, the human confirms the command and needs no link.
        code, out, err = run_hook(self.gh(command), env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertEqual(code, 0, err)
        self.assertNotIn('compare', out)

    def test_pre_tool_use_blocks_comments_even_in_claude_code(self):
        code, out, err = run_hook(self.gh('gh pr comment 1 -b done'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertEqual(code, 2)
        self.assertEqual(out.strip(), '')
        self.assertIn('G3', err)
        self.assertIn('blocked', err)

    def test_pre_tool_use_blocks_unsigned_commit(self):
        p = payload('PreToolUse', self.repo, tool_name='Bash',
                    tool_input={'command': 'git commit -m "x"'}, tool_use_id='t1')
        code, out, err = run_hook(p)
        self.assertEqual(code, 2)
        self.assertIn('G1', err)

    def test_pre_tool_use_allows_signed_commit(self):
        p = payload('PreToolUse', self.repo, tool_name='Bash',
                    tool_input={'command': 'git commit -s -m "x"'}, tool_use_id='t1')
        code, out, err = run_hook(p)
        self.assertEqual(code, 0, err)

    def large_change(self, lines):
        """A topic branch with staged and committed changes of this many lines each."""
        helpers.commit(self.repo, 'base', signoff=True)
        helpers.git(self.repo, 'switch', '-q', '-c', 'topic')
        for name in ('committed.cpp', 'staged.cpp'):
            Path(self.repo, name).write_text('int x;\n' * lines)
            helpers.git(self.repo, 'add', name)
            if name == 'committed.cpp':
                helpers.git(self.repo, 'commit', '-q', '-s', '-m', 'grow')

    def test_pre_tool_use_adds_a_note_to_the_commit_that_passes_a_size(self):
        self.large_change(300)      # 300 lines committed, 600 with the staged file: past 500
        for env in ({'CLAUDE_PROJECT_DIR': self.repo}, {'PLUGIN_ROOT': '/x'}):
            code, out, err = run_hook(self.gh('git commit -s -m "more"'), env=env)
            self.assertEqual(code, 0, err)
            output = json.loads(out)['hookSpecificOutput']
            # Context only: a permission decision here would skip or force the prompt.
            self.assertEqual(sorted(output), ['additionalContext', 'hookEventName'])
            self.assertIn('ros2-gate G9 (advisory): with this commit the branch is 600 lines',
                          output['additionalContext'])
            self.assertIn('pr-split', output['additionalContext'])
            self.assertTrue(output['additionalContext'].endswith('the steps.'),
                            output['additionalContext'])
        code, out, err = run_hook(self.gh('git commit -m "unsigned"'))
        self.assertEqual((code, out), (2, ''))
        self.assertIn('G1', err)

    def test_pre_tool_use_asks_before_a_pull_request_over_the_size_limit(self):
        self.large_change(600)      # 600 lines committed: under the limit of 1000
        code, out, err = run_hook(self.gh('gh pr create --fill'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertNotIn('G9', json.loads(out)['hookSpecificOutput']['permissionDecisionReason'])
        helpers.git(self.repo, 'commit', '-q', '-s', '-m', 'grow again')    # 1200 lines
        code, out, err = run_hook(self.gh('gh pr create --fill'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertEqual(code, 0, err)
        decision = json.loads(out)['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'ask')
        self.assertIn('ros2-gate G9, G3: this pull request is 1200 lines in 2 files against '
                      'rolling, over the 1000 lines', decision['permissionDecisionReason'])
        code, out, err = run_hook(self.gh('gh pr create --fill', turn_id='turn-1'))
        self.assertEqual((code, out), (2, ''))
        self.assertIn('ros2-gate G9, G3 needs the human to confirm', err)

    def test_pre_tool_use_ignores_other_tools(self):
        p = payload('PreToolUse', self.repo, tool_name='Read',
                    tool_input={'file_path': '/etc/hosts'}, tool_use_id='t1')
        self.assertEqual(run_hook(p)[0], 0)

    def test_post_tool_use_checks_pr_body(self):
        pr_body = Path(self.repo, 'PR_BODY.md')
        pr_body.write_text((helpers.FIXTURES / 'ros2_PULL_REQUEST_TEMPLATE.md').read_text())
        p = payload('PostToolUse', self.repo, tool_name='Write',
                    tool_input={'file_path': str(pr_body), 'content': ''}, tool_response={},
                    tool_use_id='t1')
        code, out, err = run_hook(p)
        self.assertEqual(code, 2)
        self.assertIn('G4', err)
        self.assertIn('Description', err)

    def test_post_tool_use_ignores_other_files(self):
        other = Path(self.repo, 'notes.md')
        other.write_text('hi')
        p = payload('PostToolUse', self.repo, tool_name='Write',
                    tool_input={'file_path': str(other)}, tool_response={}, tool_use_id='t1')
        self.assertEqual(run_hook(p)[0], 0)

    def test_garbage_payload_allows(self):
        proc = subprocess.run([sys.executable, str(ADAPTER)], input='not json',
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)


class DocumentationNote(unittest.TestCase):
    """G10: a note at the moments a pull request takes shape; it never changes a decision."""

    def setUp(self):
        self.repo = helpers.public_header_change()

    def bash(self, command, **extra):
        return payload('PreToolUse', self.repo, tool_name='Bash',
                       tool_input={'command': command}, tool_use_id='t1', **extra)

    def write_pr_body(self):
        pr_body = Path(self.repo, 'PR_BODY.md')
        pr_body.write_text(helpers.draft_pr_body())
        return payload('PostToolUse', self.repo, tool_name='Write',
                       tool_input={'file_path': str(pr_body), 'content': ''}, tool_response={},
                       tool_use_id='t1')

    def record_search(self):
        found = docs.impact(self.repo, helpers.load_profile('osra-ros2'))
        docs.record(found, docs.search_repository(found),
                    {'repository': 'ros2/ros2_documentation', 'ref': 'origin/rolling',
                     'commit': 'abc1234', 'pages': []}, ['ros2-gate', 'docs-impact'])

    def test_the_human_and_the_agent_both_learn_of_it_at_gh_pr_create(self):
        code, out, err = run_hook(self.bash('gh pr create --fill'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        self.assertEqual(code, 0, err)
        decision = json.loads(out)['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'ask')
        self.assertIn('G3', decision['permissionDecisionReason'])
        self.assertIn('also, G10 (advisory): this branch changes what users of the package see '
                      '(1 public header)', decision['permissionDecisionReason'])
        self.assertIn('ros2-gate G10 (advisory)', decision['additionalContext'])
        self.assertIn('docs-impact', decision['additionalContext'])

    def test_the_note_is_part_of_the_message_where_no_prompt_is_possible(self):
        code, out, err = run_hook(self.bash('gh pr create --fill'))
        self.assertEqual(code, 2)
        self.assertEqual(out.strip(), '')
        self.assertIn('G3', err)
        self.assertIn('ros2-gate G10 (advisory)', err)
        self.assertIn('docs-sync', err)

    def test_an_allowed_push_gets_context_and_no_permission_decision(self):
        code, out, err = run_hook(self.bash('git push -u origin feature'))
        self.assertEqual(code, 2)
        self.assertIn('G2', err)
        self.assertNotIn('G10', err)
        evidence.run_and_record(['sh', '-c', 'true # colcon build'], self.repo)
        evidence.run_and_record(['sh', '-c', 'true # colcon test'], self.repo)
        for env in (None, {'CLAUDE_PROJECT_DIR': self.repo}, {'PLUGIN_ROOT': '/x'}):
            code, out, err = run_hook(self.bash('git push -u origin feature'), env=env)
            self.assertEqual(code, 0, err)
            output = json.loads(out)['hookSpecificOutput']
            self.assertEqual(set(output), {'hookEventName', 'additionalContext'})
            self.assertEqual(output['hookEventName'], 'PreToolUse')
            self.assertTrue(output['additionalContext'].startswith('ros2-gate G10 (advisory): '))

    def test_the_note_when_the_pull_request_text_is_written(self):
        code, out, err = run_hook(self.write_pr_body())
        self.assertEqual(code, 0, err)
        output = json.loads(out)['hookSpecificOutput']
        self.assertEqual(output['hookEventName'], 'PostToolUse')
        self.assertIn('ros2-gate G10 (advisory)', output['additionalContext'])
        self.assertIn('github.com/ros2/ros2_documentation', output['additionalContext'])

    def test_silence_once_the_search_is_recorded(self):
        p = self.write_pr_body()
        self.record_search()
        self.assertEqual(run_hook(p), (0, '', ''))
        code, out, err = run_hook(self.bash('gh pr create --fill'),
                                  env={'CLAUDE_PROJECT_DIR': self.repo})
        decision = json.loads(out)['hookSpecificOutput']
        self.assertNotIn('G10', decision['permissionDecisionReason'])
        self.assertNotIn('additionalContext', decision)

    def test_silence_without_a_change_for_a_user(self):
        helpers.git(self.repo, 'checkout', '-q', 'rolling')
        self.assertEqual(run_hook(self.write_pr_body()), (0, '', ''))


if __name__ == '__main__':
    unittest.main()
