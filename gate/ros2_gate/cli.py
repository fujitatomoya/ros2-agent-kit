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

"""Command-line entry point.

Exit codes: 0 pass or allow, 1 fail or block, 2 usage or runtime error, and 3 when ``guard``
finds a command that the human must confirm first.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import List, Optional

from . import (__version__, body, claims as claims_mod, commit, distros, docs,
               doctor as doctor_mod, environment, evidence, gitinfo, guard, lint,
               merged as merged_mod, prebuild, profile as profile_mod, receipt, size,
               verification, weburl)
from .findings import Report

PASS, FAIL, USAGE, CONFIRM = 0, 1, 2, 3

_BODY_TEMPLATE_HINT_RE = re.compile(r'<!--\s*ros2-gate:\s*template\s*=\s*([\w.-]+)\s*-->')


def repo_root(cwd: Optional[str]) -> Optional[Path]:
    return Path(gitinfo.toplevel(cwd)) if gitinfo.is_repository(cwd) else None


def github_org(prof: profile_mod.Profile, cwd: Optional[str]) -> Optional[str]:
    """``ros2`` from ``github.com/ros2/rclcpp``, preferring the matched remote."""
    urls = [prof.matched_remote] if prof.matched_remote else []
    if not urls and gitinfo.is_repository(cwd):
        urls = [gitinfo.normalize_remote(u) for _, u in gitinfo.remotes(cwd)]
    for url in urls:
        parts = url.split('/')
        if len(parts) >= 3 and parts[0].endswith('github.com'):
            return parts[1]
    return None


def _emit(report: Report, as_json: bool) -> int:
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(report.format_text())
    return PASS if report.ok else FAIL


def cmd_profile(args, prof, cwd) -> int:
    if args.short:
        print(f'ros2-gate: {prof.summary()}{distros.env_note()}')
        return PASS
    if args.json:
        print(json.dumps({'id': prof.id, 'reason': prof.reason,
                          'matched_remote': prof.matched_remote, 'description': prof.description,
                          'sources': prof.sources, 'rules': prof.data.get('rules', {})}, indent=2))
        return PASS
    print(f'profile: {prof.id}')
    print(f'reason: {prof.reason}')
    if prof.description:
        print(f'description: {prof.description}')
    sources = profile_mod.load_sources()
    for sid in prof.sources:
        src = sources.get(sid, {})
        print(f"source: {sid} {src.get('url', '')} (verified {src.get('verified', '?')})")
    print('rules:')
    print(json.dumps(prof.data.get('rules', {}), indent=2))
    return PASS


def cmd_check_commit(args, prof, cwd, identities) -> int:
    if args.message_file:
        report = commit.check_message_file(args.message_file, prof, identities, cwd)
    else:
        report = commit.check_commit(args.ref, prof, identities, cwd)
    return _emit(report, args.json)


def cmd_check_range(args, prof, cwd, identities) -> int:
    report = commit.check_range(prof, identities, base=args.base, head=args.head, cwd=cwd)
    return _emit(report, args.json)


def cmd_receipt(args, prof) -> int:
    """The trailer the ``commit`` skill adds, or nothing where the profile asks for none."""
    mode = receipt.mode(prof)
    trailer = receipt.line(prof) if mode != 'off' else None
    if trailer and not receipt.find(commit.parse_trailers('subject\n\n' + trailer))[0]:
        print(f'receipt: profile id "{prof.id}" does not fit into a receipt', file=sys.stderr)
        return USAGE
    if args.json:
        print(json.dumps({'profile': prof.id, 'version': __version__, 'mode': mode,
                          'trailer': trailer}))
    elif trailer:
        print(trailer)
    else:
        print(f'ros2-gate: profile {prof.id} asks for no receipt on the commit',
              file=sys.stderr)
    return PASS


def cmd_check_push(args, prof, cwd, identities) -> int:
    """G2 on demand, for a human and for a program that pushes in place of ``git push``."""
    return _emit(guard.check_push(prof, identities, cwd, base=args.base), args.json)


def cmd_check_prebuild(args, prof, cwd) -> int:
    """The reading list for a change somebody else wrote, before it is built or tested."""
    if args.head != 'HEAD' and not args.base:
        print('check-prebuild: --head needs --base, the branch the change is measured against',
              file=sys.stderr)
        return USAGE
    result = prebuild.inspect(prof, cwd, base=args.base, head=args.head)
    if result.base is None and args.base:
        print(f'check-prebuild: {args.base} and {args.head} have no common commit',
              file=sys.stderr)
        return USAGE
    print(json.dumps(result.to_dict(), indent=2) if args.json else prebuild.describe(result))
    return PASS


def _read(path: str) -> str:
    """The text of a file, or of standard input for ``-``, so a caller needs no file."""
    if path == '-':
        return sys.stdin.read()
    with open(path, encoding='utf-8', errors='replace') as fh:
        return fh.read()


def cmd_check_pr_body(args, prof, cwd) -> int:
    text = _read(args.file)
    template_text = None
    if args.template:
        template_text = _read(args.template)
    else:
        found = body.find_pr_template(repo_root(cwd), github_org(prof, cwd))
        if found:
            template_text = found.read_text(encoding='utf-8', errors='replace')
    report = body.check_pr_body(text, template_text, prof, issue=args.issue, final=not args.draft)
    return _emit(report, args.json)


def cmd_check_issue_body(args, prof, cwd) -> int:
    text = _read(args.file)
    name = args.template
    if not name:
        m = _BODY_TEMPLATE_HINT_RE.search(text)
        name = m.group(1) if m else 'bug_report'
    path = Path(name) if os.sep in name or name.endswith(('.yml', '.yaml', '.md')) and Path(name).is_file() else None
    if path is None:
        path = body.find_issue_template(repo_root(cwd), name, github_org(prof, cwd))
    report = Report()
    if path is None or not path.is_file():
        report.error(body.GATE, f'issue template "{name}" not found locally or in the cache',
                     fix='pass --template <path> or run tools/fetch_templates.py <org>')
        return _emit(report, args.json)
    template_text = path.read_text(encoding='utf-8', errors='replace')
    if path.suffix == '.md':
        report = body.check_issue_body_markdown(text, template_text, prof)
    else:
        report = body.check_issue_body(text, body.parse_issue_form(template_text), prof,
                                       final=not args.draft)
    return _emit(report, args.json)


def cmd_run(args, cwd) -> int:
    words = list(args.command)
    if words and words[0] == '--':
        words = words[1:]
    if not words:
        print('run: no command given', file=sys.stderr)
        return USAGE
    code = evidence.run_and_record(words, cwd, verification.declared_commands(cwd))
    print(f'ros2-gate: recorded "{" ".join(words)}" with exit code {code}', file=sys.stderr)
    return code


def cmd_evidence(args, cwd) -> int:
    if args.prune:
        kept, dropped = evidence.prune(cwd)
        if args.json:
            print(json.dumps({'kept': kept, 'dropped': dropped}))
        else:
            print(f'dropped {dropped} entries whose commit is no longer the tip of a local '
                  f'branch; kept {kept}')
        return PASS
    current = evidence.tree_hash(cwd)
    entries = evidence.read_entries(cwd) if args.all else evidence.matching_entries(cwd, current)
    if args.json:
        print(json.dumps({'tree': current, 'entries': entries}, indent=2))
        return PASS
    if not entries:
        print('no evidence for the current tree' if not args.all else 'the ledger is empty')
        return PASS
    for e in entries:
        print(evidence.format_entry(e, current=e.get('tree') == current))
    return PASS


def _verify_plan(args, prof, cwd) -> Optional[dict]:
    """Everything ``verify-plan`` reports, or None when ``--environment`` names nothing."""
    plan = verification.plan(cwd, prof)
    envs, notes = environment.inspect(plan, containers=not args.no_containers)
    chosen = environment.choose(envs, args.environment)
    if args.environment and chosen is None:
        names = ', '.join(env.name for env in envs)
        print(f'verify-plan: no environment called "{args.environment}"; found: {names}',
              file=sys.stderr)
        return None
    # Without a ready environment the commands are shown for the host, to run once it is set up.
    target = chosen or next(env for env in envs if env.type == 'host')
    required = verification.required_kinds(prof, plan)
    have = evidence.successful_kinds(cwd)
    gate = shlex.join(['python3', str(profile_mod.KIT_ROOT / 'gate' / 'ros2-gate')])
    here = Path.cwd().resolve()
    if here != plan.top and plan.top not in here.parents:
        # Printed for another repository: the command has to say which one it records for.
        gate += ' ' + shlex.join(['--cwd', str(plan.top)])
    commands = []
    for method in plan.methods:
        argv = environment.compose(target, method, plan)
        commands.append({'kind': method.kind, 'source': method.source, 'argv': argv,
                         'run': f'{gate} run -- {shlex.join(argv)}', 'note': method.note})
    workspace = None
    if plan.workspace is not None:
        workspace = {'path': str(plan.workspace), 'built': plan.workspace_built,
                     'python': plan.workspace_python, 'underlays': plan.workspace_underlays}
    return {
        'repository': str(plan.top), 'kind': plan.kind, 'reason': plan.reason,
        'packages': [pkg.to_dict() for pkg in plan.packages],
        'changed_packages': plan.changed_packages, 'workspace': workspace,
        'profile': prof.id, 'profile_requires': verification.profile_kinds(prof),
        'applicable': plan.applicable(), 'not_applicable': plan.not_applicable,
        'required': required,
        'evidence': {kind: entry.get('command') for kind, entry in have.items()},
        'missing': [kind for kind in required if kind not in have],
        'environments': [env.to_dict() for env in envs],
        'environment': target.name, 'environment_ready': target.ready,
        'commands': commands, 'ci': plan.ci, 'container_files': plan.container_files,
        'notes': plan.notes + notes,
    }


def _format_verify_plan(data: dict) -> str:
    def words(items, last: str = ', ') -> str:
        return last.join(items) if items else 'nothing'

    lines = [f"repository: {data['repository']}",
             f"kind: {data['kind']} ({data['reason']})"]
    if data['packages']:
        names = [pkg['name'] for pkg in data['packages']]
        changed = data['changed_packages']
        lines.append(f'packages: {words(names)}')
        lines.append(f'changed on this branch: {words(changed)}' if changed
                     else 'changed on this branch: none found, so every package is selected')
    workspace = data['workspace']
    if workspace:
        state = 'not built; the repository root is used' if not workspace['built'] else (
            'built' + (f" for {words(workspace['python'])}" if workspace['python'] else '')
            + (f" on {words(workspace['underlays'])}" if workspace['underlays'] else ''))
        lines.append(f"workspace: {workspace['path']} ({state})")
    lines.append(f"profile {data['profile']} asks for "
                 f"{words(data['profile_requires'], ' and ')} before a push; this repository "
                 f"can produce {words(data['applicable'])}"
                 + (f" and declares {words(data['not_applicable'])} as not applicable"
                    if data['not_applicable'] else ''))
    lines.append(f"G2 requires: {words(data['required'])}")
    if data['required']:
        lines.append('evidence for the current tree: ' + ', '.join(
            f"{kind} {'missing' if kind in data['missing'] else 'recorded'}"
            for kind in data['required']))
    unknown = [kind for kind in data['required'] if kind not in data['applicable']]
    if unknown:
        lines.append(f'no {" or ".join(unknown)} command is known for this repository, so the '
                     f'human pushes, or commits a {verification.DECLARATION} such as '
                     '{"verification": {"build": null, "test": ["./run_tests.sh"]}}')
    lines += ['', 'environments:']
    for env in data['environments']:
        detail = f" ({env['engine']}, image {env['image']})" if env.get('container') else ''
        mark = '  <- used below' if data['commands'] and env['name'] == data['environment'] \
            else ''
        lines.append(f"  {env['name']}{detail}: {'ready' if env['ready'] else 'not ready'}{mark}")
        lines += [f'    - {fact}' for fact in env['facts']]
        lines += [f'    - problem: {problem}' for problem in env['problems']]
    if data['commands']:
        ready = '' if data['environment_ready'] else ', once it is set up'
        lines += ['', f"commands, in {data['environment']}{ready}:"]
        for command in data['commands']:
            source = '' if command['source'] == 'detected' else f" ({command['source']})"
            lines.append(f"  {command['kind']}{source}: {command['run']}")
            if command['note']:
                lines.append(f"      note: {command['note']}")
    if data['ci']:
        lines += ['', 'what the CI workflows run (hints; read a command before running it):']
        lines += [f"  [{words(item['kinds'])}] {item['file']}: {item['command']}"
                  for item in data['ci']]
    if data['container_files']:
        lines += ['', f"container definitions in the repository: {words(data['container_files'])}"]
    if data['notes']:
        lines += ['', 'notes:'] + [f'  - {note}' for note in data['notes']]
    return '\n'.join(lines)


def cmd_verify_plan(args, prof, cwd) -> int:
    data = _verify_plan(args, prof, cwd)
    if data is None:
        return USAGE
    print(json.dumps(data, indent=2) if args.json else _format_verify_plan(data))
    return PASS


def _docs_impact(args, prof, cwd) -> dict:
    """Everything ``docs-impact`` reports; the search is recorded when it covered every place."""
    found = docs.impact(cwd, prof, base=args.base)
    wanted = docs.official(prof, str(found.top))
    data = {
        'repository': str(found.top), 'profile': prof.id, 'base': found.base_label,
        'base_commit': found.base,
        'surfaces': [s.to_dict() for s in found.surfaces], 'summary': found.summary(),
        'names': [n.to_dict() for n in found.names], 'documents': found.documents,
        'in_repository': None, 'official': None, 'recorded': False, 'notes': list(found.notes),
    }
    if wanted is None and args.docs:
        data['notes'].append(f'profile {prof.id} names no official documentation repository '
                             'for this repository, so --docs is not used')
    if not found.surfaces:
        return data
    data['in_repository'] = docs.search_repository(found)
    searched = None
    if wanted is not None:
        checkout, how = docs.find_checkout(found.top, wanted, args.docs)
        if checkout is None:
            data['official'] = {'repository': wanted.slug, 'searched': False, 'note': how}
        else:
            searched = docs.search_official(found, wanted, checkout, args.docs_ref)
            data['official'] = dict(searched, searched=True, found_by=how)
            data['notes'] += searched['notes']
    if docs.is_complete(wanted, searched) and not args.no_record:
        argv = ['ros2-gate', 'docs-impact']
        if args.base:
            argv += ['--base', args.base]
        if searched is not None:
            argv += ['--docs', searched['checkout'], '--docs-ref', searched['ref']]
        docs.record(found, data['in_repository'], searched, argv)
        data['recorded'] = True
    return data


def _format_docs_impact(data: dict) -> str:
    def numbers(lines: List[int]) -> str:
        shown = ', '.join(str(n) for n in lines[:6])
        more = f' and {len(lines) - 6} more' if len(lines) > 6 else ''
        return f"line{'s' if len(lines) > 1 else ''} {shown}{more}"

    def pages(result: dict) -> List[str]:
        out = []
        for page in result['pages'][:30]:
            mark = ' (changed on this branch)' if page.get('changed') else ''
            hits = '; '.join(f'{name} ({numbers(lines)})' for name, lines in page['names'].items())
            out.append(f"  {page['path']}{mark}: {hits}")
        if len(result['pages']) > 30:
            out.append(f"  and {len(result['pages']) - 30} more pages; --json lists them all")
        if not result['pages']:
            out.append('  no page mentions a changed name')
        if result['common']:
            out.append('  on too many pages to point at one: ' + ', '.join(
                f'{name} ({count} pages)' for name, count in result['common'].items()))
        return out

    base = data['base'] if data['base_commit'] == data['base'] \
        else f"{data['base']} at {data['base_commit'][:10]}"
    lines = [f"repository: {data['repository']} (profile {data['profile']})",
             f'compared with: {base}, plus uncommitted changes']
    if not data['surfaces']:
        lines += ['no user-facing change found on this branch: it touches no public header, '
                  'interface definition, command, command-line option, parameter, environment '
                  'variable, launch file, or public Python name, and adds no deprecation',
                  'a change in behavior behind unchanged names does not show here; whether '
                  'the documentation describes that behavior is for you and the human to judge']
    else:
        lines.append('user-facing changes on this branch:')
        for s in data['surfaces']:
            where = '' if s['name'] in (s['path'], f"{s['path']}:{s['line']}") \
                else f", {s['path']}" + (f":{s['line']}" if s['line'] else '')
            lines.append(f"  {s['kind']}: {s['name']} ({s['change']}{where})")
        for change in ('removed', 'changed'):
            names = [n['text'] for n in data['names'] if n['change'] == change and n['searched']]
            if names:
                lines.append(f"names searched, {change}: {', '.join(names)}")
        added = [n['text'] for n in data['names'] if not n['searched']]
        if added:
            lines.append(f"new names, on no page yet and not searched: {', '.join(added)}")
    lines.append('documentation changed on this branch: '
                 + (', '.join(data['documents']) or 'none'))
    if data['in_repository'] is not None:
        lines += ['in this repository:'] + pages(data['in_repository'])
    official = data['official']
    if official is not None and not official['searched']:
        lines.append(f"official documentation, {official['repository']}: not searched; "
                     f"{official['note']}")
    elif official is not None:
        fetched = f", fetched {official['fetched']}" if official.get('fetched') else ''
        lines.append(f"official documentation, {official['repository']} at {official['ref']} "
                     f"({official['commit']} of {official['date']}{fetched}) in "
                     f"{official['checkout']}:")
        lines += pages(official)
        if official['release_notes']:
            lines.append('  release notes of the next distribution: '
                         + ', '.join(official['release_notes']))
    if data['recorded']:
        lines.append('recorded in the evidence ledger for the current tree')
    elif data['surfaces']:
        lines.append('not recorded: ' + ('--no-record was given' if official is None
                                         or official['searched'] else
                                         'the official documentation was not searched'))
    if data['notes']:
        lines += ['notes:'] + [f'  - {note}' for note in data['notes']]
    if data['surfaces']:
        named = any(result and result.get('pages')
                    for result in (data['in_repository'], official))
        lines.append('next: read each page at the lines given against the diff, and tell the '
                     'human what no longer holds, and what is new and described nowhere'
                     if named else
                     'next: no page has to be read for a name; tell the human what is new and '
                     'described nowhere, and think of behavior that changed behind the names '
                     'that stayed')
    return '\n'.join(lines)


def cmd_docs_impact(args, prof, cwd) -> int:
    """G10 on demand: what the branch changes for a user, and the pages that mention it."""
    data = _docs_impact(args, prof, cwd)
    print(json.dumps(data, indent=2) if args.json else _format_docs_impact(data))
    return PASS


def cmd_check_claims(args, cwd) -> int:
    text = _read(args.file) if args.file else sys.stdin.read()
    return _emit(claims_mod.check_claims(text, cwd), args.json)


def cmd_lint_file(args, cwd) -> int:
    report = Report()
    for path in args.files:
        report.extend(lint.lint_file(path, cwd))
    if not report.findings:
        report.info(lint.GATE, 'no findings')
    return _emit(report, args.json)


def cmd_doctor(args, prof, cwd, identities) -> int:
    return _emit(doctor_mod.doctor(prof, identities, github_org(prof, cwd), cwd), args.json)


def cmd_install_hooks(args, cwd) -> int:
    return _emit(doctor_mod.install_hooks(cwd, force=args.force), args.json)


def cmd_check_target(args, prof, cwd) -> int:
    """G8 on demand: is this branch the branch of a distribution past its end of life?"""
    report = Report()
    day = distros.today()
    known = distros.load()
    remotes = distros.remote_names(cwd) if '/' in args.branch else None
    found = distros.find(distros.branch_name(args.branch, remotes) or '', known)
    if found is None:
        report.info(distros.GATE, f'{args.branch} is not the branch of a ROS 2 distribution; '
                                  'nothing to check')
    elif not found.end_of_life(day):
        until = f' until {found.eol.isoformat()}' if found.eol else ''
        report.info(distros.GATE, f'ROS 2 {found.name} is active{until}')
    else:
        mode = distros.mode(prof)
        active = distros.active_names(known, day)
        level = {'deny': 'error', 'confirm': 'warning'}.get(mode, 'info')
        fix = {'deny': 'stop before any work is done and tell the human; upstream takes no '
                       'more changes for it',
               'confirm': 'ask the human to confirm that work on it is intended before doing '
                          'any'}.get(mode)
        report.add(level, distros.GATE, distros.describe(found, active), fix=fix,
                   subject=args.branch)
    return _emit(report, args.json)


def _format_size(m: size.Measurement, found: size.Limits) -> List[str]:
    lines = [f'base: {m.base_ref} at {m.base[:10]}; measured: {m.target}',
             f'changed: {m.lines} lines ({m.added} added, {m.removed} removed) in '
             f'{len(m.files)} files']
    kinds = m.by_kind()
    if kinds:
        lines.append('  by kind: ' + ', '.join(f'{kind} {n}' for kind, n in kinds.items()))
    packages = m.by_package()
    if packages:
        lines.append('  by package, in the order they build: '
                     + ', '.join(f'{name} {n}' for name, n in packages))
    if m.moved or m.skipped:
        lines.append(f'  not counted: {m.moved} files moved without a change, '
                     f'{len(m.skipped)} generated, vendored, or binary files')
    numbers = [f'a split is suggested from {found.advise} lines' if found.advise else '',
               f'a pull request has a limit of {found.limit} lines' if found.limit else '']
    lines.append(f'limits ({found.source}): ' + (', '.join(n for n in numbers if n) or 'none'))
    return lines


def cmd_check_size(args, prof, cwd) -> int:
    """G9 on demand: how large is the change of this branch, and where can it be split?"""
    measured = size.measure(prof, cwd, base=args.base, target=args.head or size.WORKTREE)
    if measured is None:
        report = Report()
        report.warning(size.GATE, 'cannot determine a base branch, so nothing is measured',
                       fix='pass --base <ref>')
        return _emit(report, args.json)
    found = size.limits(prof, cwd, measured.base)
    report = size.report(measured, found)
    if args.json:
        print(json.dumps(dict(report.to_dict(), measurement=measured.to_dict(),
                              limits={'pull_request': found.mode, 'advise_lines': found.advise,
                                      'limit_lines': found.limit, 'source': found.source}),
                         indent=2))
        return PASS if report.ok else FAIL
    print('\n'.join(_format_size(measured, found)))
    return _emit(report, False)


def cmd_merged_branches(args, prof, cwd) -> int:
    """Local topic branches whose work is already in a base branch, from local refs only."""
    found = merged_mod.inspect(prof, cwd)
    shown = found if args.all else [b for b in found
                                    if b.state in (merged_mod.MERGED, merged_mod.GONE)]
    if args.json:
        print(json.dumps({'branches': [b.to_dict() for b in shown]}, indent=2))
        return PASS
    if not shown:
        print('no local branch is left over from merged work, as far as the local refs show')
        return PASS
    for branch in shown:
        print(merged_mod.describe(branch))
    return PASS


def cmd_distributions(args) -> int:
    day = distros.today()
    known = distros.load()
    if args.json:
        print(json.dumps({'today': day.isoformat(), 'distributions': [
            {'name': d.name, 'eol': d.eol.isoformat() if d.eol else None,
             'active': not d.end_of_life(day)} for d in known]}, indent=2))
        return PASS
    for d in known:
        if d.end_of_life(day):
            print(f'{d.name}: end of life since {d.eol.isoformat()}')
        else:
            print(f'{d.name}: active' + (f' until {d.eol.isoformat()}' if d.eol else ''))
    return PASS


def cmd_pr_url(args, prof, cwd) -> int:
    """The link that opens GitHub's pull request form for the current branch."""
    link = weburl.build(prof, cwd, repo=args.repo, base=args.base, head=args.head,
                        title=args.title, body_file=args.body_file)
    if args.json:
        print(json.dumps(link.to_dict(), indent=2))
        return PASS
    print(link.url)
    carried = ('the title and the description' if link.title and link.body_included else
               'the description' if link.body_included else
               'the title' if link.title else 'no title and no description')
    print(f'ros2-gate: a pull request from {link.head} into {link.base} of {link.repository}, '
          f'with {carried} filled in; the human reads it in the browser and presses '
          '"Create pull request", once the branch is pushed', file=sys.stderr)
    if link.note:
        print(f'ros2-gate: {link.note}', file=sys.stderr)
    return PASS


def cmd_guard(args, prof, cwd, identities) -> int:
    words = list(args.command)
    if words and words[0] == '--':
        words = words[1:]
    command = ' '.join(words).strip()
    if not command:
        print('guard: no command given', file=sys.stderr)
        return USAGE
    decision = guard.guard(command, prof, identities, cwd)
    if args.json:
        print(json.dumps(decision.to_dict()))
    elif decision.allowed:
        print('allow')
    else:
        print(f'{decision.decision} ({decision.gate}): {decision.reason}')
        if decision.web_url:
            print(f'link: {decision.web_url}')
    if decision.advice and not args.json:
        print(f'note ({decision.advice_gate or decision.gate}, advisory): {decision.advice}')
    if decision.allowed:
        return PASS
    return CONFIRM if decision.needs_confirmation else FAIL


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='ros2-gate', description=__doc__)
    p.add_argument('--version', action='version', version=f'ros2-gate {__version__}')
    p.add_argument('--cwd', help='repository directory (default: current directory)')
    p.add_argument('--profile', help='force a profile id instead of detecting it')
    p.add_argument('--json', action='store_true', help='machine-readable output')
    sub = p.add_subparsers(dest='cmd', required=True)

    sp = sub.add_parser('profile', help='detect the policy profile and print the active rules')
    sp.add_argument('--short', action='store_true', help='one line, for session-start context')

    sp = sub.add_parser('check-commit', help='validate one commit (G1)')
    sp.add_argument('ref', nargs='?', default='HEAD')
    sp.add_argument('--message-file', help='check a commit-msg hook file instead of a commit')

    sp = sub.add_parser('check-range', help='validate every commit since the merge base (G1)')
    sp.add_argument('--base', help='base ref (default: merge base with the target branch)')
    sp.add_argument('--head', default='HEAD')

    sub.add_parser('receipt', help='print the Checked-by trailer for a commit made in this '
                                   'session, or nothing where the profile asks for none')

    sp = sub.add_parser('check-push', help='say whether the branch may be pushed: every commit '
                                           'since the merge base, and the evidence for the '
                                           'current tree (G2)')
    sp.add_argument('--base', help='base ref (default: merge base with the target branch)')

    sp = sub.add_parser('check-prebuild', help="list what to read in somebody else's change "
                                               'before building or testing it: the files that '
                                               'run in a build or a test or steer automation, '
                                               'and the added lines that download, start a '
                                               'program, or touch credentials')
    sp.add_argument('--base', help='the branch the change is measured against, for example '
                                   'upstream/rolling (default: the target of the profile)')
    sp.add_argument('--head', default='HEAD',
                    help='the change, for example FETCH_HEAD before it is checked out')

    sp = sub.add_parser('check-pr-body', help='validate a PR body file against the template (G4)')
    sp.add_argument('file', help='the body file, or - for standard input')
    sp.add_argument('--template', help='template file (default: discovered)')
    sp.add_argument('--issue', type=int, help='issue number the PR must reference')
    sp.add_argument('--draft', action='store_true',
                    help='sections the human writes may still be empty (warnings, not errors)')

    sp = sub.add_parser('check-issue-body', help='validate an issue body file against a form (G4)')
    sp.add_argument('file', help='the body file, or - for standard input')
    sp.add_argument('--template', help='issue template name (bug_report) or path')
    sp.add_argument('--draft', action='store_true',
                    help='sections the human writes may still be empty (warnings, not errors)')

    sp = sub.add_parser('run', help='run a build, lint, or test command and record it as evidence')
    sp.add_argument('command', nargs=argparse.REMAINDER, help='the command, after --')

    sp = sub.add_parser('evidence', help='print the evidence recorded for the current tree')
    sp.add_argument('--all', action='store_true', help='print every entry, stale ones marked')
    sp.add_argument('--prune', action='store_true',
                    help='drop the entries whose commit is no longer the tip of a local branch')

    sp = sub.add_parser('verify-plan', help='say how this repository is verified on this '
                                            'machine: its kind, the environments that can '
                                            'run the build and the tests, and the commands')
    sp.add_argument('--environment', metavar='NAME',
                    help='compose the commands for this environment instead of the first '
                         'ready one, for example host or a container name')
    sp.add_argument('--no-containers', action='store_true',
                    help='do not ask docker or podman for running containers')

    sp = sub.add_parser('docs-impact', help='list what this branch changes for a user, and the '
                                            'documentation pages that mention it, in the '
                                            'repository and in the official documentation of '
                                            'the profile (G10); a complete search is written '
                                            'to the evidence ledger')
    sp.add_argument('--docs', metavar='DIR',
                    help='a checkout of the official documentation repository (default: '
                         f'${docs.ENV_CHECKOUT}, then a directory of that name next to this '
                         'repository or its workspace)')
    sp.add_argument('--docs-ref', metavar='REF',
                    help='the ref of that checkout to search (default: the remote branch of '
                         'the distribution this branch is based on, else of the target branch)')
    sp.add_argument('--base', metavar='REF',
                    help='compare with this ref instead of the nearest target or distribution '
                         'branch')
    sp.add_argument('--no-record', action='store_true',
                    help='do not write the search to the evidence ledger')

    sp = sub.add_parser('check-claims', help='find verification claims without evidence (G7)')
    sp.add_argument('file', nargs='?', help='text file to scan (default: stdin)')

    sp = sub.add_parser('lint-file', help='fast style check on edited files (G6, advisory)')
    sp.add_argument('files', nargs='+')

    sub.add_parser('doctor', help='report the prerequisites of the kit in this environment')

    sp = sub.add_parser('install-hooks', help='install tier C git hooks (commit-msg, pre-push)')
    sp.add_argument('--force', action='store_true', help='replace existing foreign hooks')

    sp = sub.add_parser('check-target', help='say whether a branch belongs to a distribution '
                                             'that is past its end of life (G8)')
    sp.add_argument('branch', help='a branch or a ref, for example kilted or upstream/kilted')

    sp = sub.add_parser('check-size', help='measure the change of this branch against its '
                                           'base, and say where it can be split when it is '
                                           'too large to review (G9)')
    sp.add_argument('--base', help='base ref (default: the target branch of the profile, then '
                                   'the default branch)')
    sp.add_argument('--head', help='measure the commits up to this ref instead of the working '
                                   'tree')

    sub.add_parser('distributions', help='list the ROS 2 distributions as active or end of life')

    sp = sub.add_parser('merged-branches', help='list the local branches whose work is already '
                                                'in a base branch, from local refs only')
    sp.add_argument('--all', action='store_true',
                    help='also list the branches that still hold work of their own')

    sp = sub.add_parser('pr-url', help="print the link that opens GitHub's pull request form "
                                       'for the current branch with the title and the body '
                                       'filled in, for the human to review and submit')
    sp.add_argument('--repo', help='the repository the pull request goes to, as '
                                   '<owner>/<repository> (default: from the remotes)')
    sp.add_argument('--base', help='base branch (default: the target of the profile, else the '
                                   'default branch of the remote)')
    sp.add_argument('--head', help='the branch of the change, as <branch> or <owner>:<branch> '
                                   '(default: where the current branch is pushed)')
    sp.add_argument('--title', help='the title the human wrote')
    sp.add_argument('--body-file', help='the description the human wrote (default: '
                                        f'{weburl.DEFAULT_BODY} when it exists)')

    sp = sub.add_parser('guard', help='decide whether a shell command is allowed, blocked, or '
                                      'needs the human to confirm it (G1, G2, G3, G8, G9)')
    sp.add_argument('command', nargs=argparse.REMAINDER, help='the command, after --')
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cwd = args.cwd
    try:
        prof = profile_mod.detect(cwd, override=args.profile)
        identities = profile_mod.load_identities()
        if args.cmd == 'profile':
            return cmd_profile(args, prof, cwd)
        if args.cmd == 'check-commit':
            return cmd_check_commit(args, prof, cwd, identities)
        if args.cmd == 'check-range':
            return cmd_check_range(args, prof, cwd, identities)
        if args.cmd == 'receipt':
            return cmd_receipt(args, prof)
        if args.cmd == 'check-push':
            return cmd_check_push(args, prof, cwd, identities)
        if args.cmd == 'check-prebuild':
            return cmd_check_prebuild(args, prof, cwd)
        if args.cmd == 'check-pr-body':
            return cmd_check_pr_body(args, prof, cwd)
        if args.cmd == 'check-issue-body':
            return cmd_check_issue_body(args, prof, cwd)
        if args.cmd == 'check-target':
            return cmd_check_target(args, prof, cwd)
        if args.cmd == 'check-size':
            return cmd_check_size(args, prof, cwd)
        if args.cmd == 'distributions':
            return cmd_distributions(args)
        if args.cmd == 'merged-branches':
            return cmd_merged_branches(args, prof, cwd)
        if args.cmd == 'pr-url':
            return cmd_pr_url(args, prof, cwd)
        if args.cmd == 'guard':
            return cmd_guard(args, prof, cwd, identities)
        if args.cmd == 'run':
            return cmd_run(args, cwd)
        if args.cmd == 'evidence':
            return cmd_evidence(args, cwd)
        if args.cmd == 'verify-plan':
            return cmd_verify_plan(args, prof, cwd)
        if args.cmd == 'docs-impact':
            return cmd_docs_impact(args, prof, cwd)
        if args.cmd == 'check-claims':
            return cmd_check_claims(args, cwd)
        if args.cmd == 'lint-file':
            return cmd_lint_file(args, cwd)
        if args.cmd == 'doctor':
            return cmd_doctor(args, prof, cwd, identities)
        if args.cmd == 'install-hooks':
            return cmd_install_hooks(args, cwd)
    except (gitinfo.GitError, OSError, KeyError, ValueError) as exc:
        print(f'ros2-gate: {exc}', file=sys.stderr)
        return USAGE
    return USAGE
