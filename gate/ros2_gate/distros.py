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

"""G8: ROS 2 distributions and their end of life, from ``policy/distributions.json``.

A distribution is active until its ``eol`` date has passed. The file keeps the distributions
that are past it, so the gate can recognize their branches and stop work that targets one
before any of that work is done.
"""

from __future__ import annotations

import datetime
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from . import gitinfo
from .profile import Profile, policy_dir

GATE = 'G8'
MODES = ('allow', 'confirm', 'deny')


@dataclass(frozen=True)
class Distribution:
    name: str
    eol: Optional[datetime.date] = None  # None: no end of life, as for rolling

    def end_of_life(self, day: datetime.date) -> bool:
        """True from the day after the ``eol`` date."""
        return self.eol is not None and self.eol < day


def today() -> datetime.date:
    """The current date; ``ROS2_GATE_TODAY`` in ISO format replaces it, for tests."""
    value = os.environ.get('ROS2_GATE_TODAY')
    if value:
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            pass
    return datetime.date.today()


def _date(value) -> Optional[datetime.date]:
    try:
        return datetime.date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def load(directory: Optional[Path] = None) -> List[Distribution]:
    """Every distribution in the policy file; an unreadable file gives none, so nothing blocks."""
    path = (directory or policy_dir()) / 'distributions.json'
    try:
        entries = json.loads(path.read_text(encoding='utf-8')).get('distributions', [])
    except (OSError, ValueError, AttributeError):
        return []
    result = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get('name'), str):
            result.append(Distribution(entry['name'].lower(), _date(entry.get('eol'))))
    return result


def find(name: str, distributions: Iterable[Distribution]) -> Optional[Distribution]:
    wanted = name.lower()
    return next((d for d in distributions if d.name == wanted), None)


def active_names(distributions: Iterable[Distribution], day: datetime.date) -> List[str]:
    return [d.name for d in distributions if not d.end_of_life(day)]


def mode(profile: Profile) -> str:
    """What the profile does with an end-of-life target: ``allow``, ``confirm``, or ``deny``.

    A profile without the rule allows it, so profiles written before G8 keep working; an
    unknown value means ``deny``.
    """
    value = profile.rule('branching.eol_target')
    if value is None:
        return 'allow'
    return value if value in MODES else 'deny'


def remote_names(cwd: Optional[str] = None) -> Optional[List[str]]:
    """The remotes of the repository in ``cwd``, or None when that cannot be known."""
    try:
        if not gitinfo.is_repository(cwd):
            return None
        return [name for name, _ in gitinfo.remotes(cwd)]
    except (gitinfo.GitError, OSError):
        return None


def branch_name(ref: str, remotes: Optional[Iterable[str]] = None) -> Optional[str]:
    """The branch a ref names when it can be a distribution branch, else None.

    ``kilted``, ``upstream/kilted``, ``refs/heads/kilted`` and ``refs/remotes/upstream/kilted``
    give ``kilted``. A topic branch such as ``backport/kilted/fix`` gives None, and so does
    ``fix/kilted`` when ``remotes`` is known and ``fix`` is not one of them.
    """
    parts = ref.strip().split('/')
    if len(parts) == 1:
        return parts[0] or None
    if parts[:2] == ['refs', 'heads']:
        return parts[2] if len(parts) == 3 else None
    if parts[:2] == ['refs', 'remotes']:
        return parts[3] if len(parts) == 4 else None
    if len(parts) == 2 and (remotes is None or parts[0] in set(remotes)):
        return parts[1] or None
    return None


def end_of_life_target(ref: str, remotes: Optional[Iterable[str]] = None,
                       day: Optional[datetime.date] = None,
                       directory: Optional[Path] = None
                       ) -> Optional[Tuple[Distribution, List[str]]]:
    """``(distribution, active names)`` when ``ref`` names an end-of-life distribution branch."""
    branch = branch_name(ref, remotes)
    if branch is None:
        return None
    day = day or today()
    known = load(directory)
    found = find(branch, known)
    if found is None or not found.end_of_life(day):
        return None
    return found, active_names(known, day)


def describe(found: Distribution, active: List[str]) -> str:
    text = f'ROS 2 {found.name} reached end of life on {found.eol.isoformat()}'
    if active:
        text += '; the active distributions are ' + ', '.join(active)
    return text


def env_note(day: Optional[datetime.date] = None, directory: Optional[Path] = None) -> str:
    """``; ROS_DISTRO=<name>`` for the session-start line, with a warning when it is end of life."""
    name = os.environ.get('ROS_DISTRO')
    if not name:
        return ''
    note = f'; ROS_DISTRO={name}'
    found = find(name, load(directory))
    if found is not None and found.end_of_life(day or today()):
        note += f', which is end of life since {found.eol.isoformat()}'
    return note
