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

"""The receipt: a commit trailer that names the ros2-gate version and the profile of the
session that made the commit (design section 6.7).

    Checked-by: ros2-gate:0.4.1 [osra-ros2]

A receipt is a claim by the contributor, not a signature: everything that could sign runs on
the contributor's machine. ``check-commit`` and ``check-range`` hold a commit to its receipt,
and their run in the CI of the target repository is what a maintainer can trust.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import __version__
from .findings import Report
from .profile import Profile

GATE = 'G1'
KEY = 'checked-by'
TOOL = 'ros2-gate'
MODES = ('recommended', 'off')

# A Checked-by trailer is ours when it names the tool; one that names a person or another
# tool belongs to somebody else and is left alone.
_OURS_RE = re.compile(r'^ros2-gate(?:[:\s\[]|$)', re.I)
_VALUE_RE = re.compile(r'^ros2-gate:(?P<version>\d+(?:\.\d+)*(?:[-+][0-9A-Za-z.]+)?)'
                       r'\s+\[(?P<profile>[A-Za-z0-9][\w.-]*)\]$')


@dataclass
class Receipt:
    version: str
    profile: str


def mode(profile: Profile) -> str:
    """``recommended`` when the kit writes a receipt under this profile, else ``off``.

    A profile without the rule, or with a value that is not known, is read as ``off``. There
    is no ``required``: a receipt can be typed by hand, so requiring it would stop only the
    contributors who do not use the kit.
    """
    value = profile.rule('receipt.commit_trailer', 'off')
    return value if value in MODES else 'off'


def line(profile: Profile, version: str = __version__) -> str:
    """The trailer line for a commit made under ``profile`` with this version of the gate."""
    return f'Checked-by: {TOOL}:{version} [{profile.id}]'


def parse(value: str) -> Optional[Receipt]:
    """The receipt in a trailer value, or None when the value does not have the format."""
    m = _VALUE_RE.match(value.strip())
    return Receipt(m.group('version'), m.group('profile')) if m else None


def find(trailers: List[Tuple[str, str]]) -> Tuple[List[Receipt], List[str]]:
    """The receipts among ``(key, value)`` trailers, and the values that name ros2-gate
    without having the format."""
    receipts: List[Receipt] = []
    malformed: List[str] = []
    for key, value in trailers:
        if key != KEY or not _OURS_RE.match(value.strip()):
            continue
        found = parse(value)
        if found is None:
            malformed.append(value)
        else:
            receipts.append(found)
    return receipts, malformed


def check(trailers: List[Tuple[str, str]], profile: Profile, failed: bool,
          subject: Optional[str] = None) -> Report:
    """Hold a commit to its receipt.

    ``failed`` says that the commit already fails the other checks of G1 under ``profile``.
    """
    report = Report()
    receipts, malformed = find(trailers)
    for value in malformed:
        report.error(
            GATE, f'malformed ros2-gate receipt "Checked-by: {value}"',
            fix=f'use the line that "ros2-gate receipt" prints, for example "{line(profile)}"',
            subject=subject)
    for found in receipts:
        if found.profile != profile.id:
            report.warning(
                GATE,
                f'the receipt says this commit was made under profile {found.profile}, and '
                f'this check runs under {profile.id}; the gates of that session enforced the '
                f'rules of {found.profile} only',
                fix='when the commit was made in a fork, add the upstream remote there, so '
                    f'that the kit finds {profile.id} (git remote add upstream <url>)',
                subject=subject)
        elif failed:
            report.warning(
                GATE,
                f'the receipt says ros2-gate {found.version} checked this commit under '
                f'{found.profile}, and the same check fails here; the trailer was added '
                f'without the gates running, or the rules changed after {found.version}',
                subject=subject)
    return report
