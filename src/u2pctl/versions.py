"""Ultimate firmware version strings: ``3.11``, ``3.14d``, ``3.0beta7``, ``v3.16-6-ga7c16e895``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

_VERSION = re.compile(
    r"""^v?(?P<major>\d+)\.(?P<minor>\d+)
        (?:(?P<pre>alpha|beta|rc)(?P<pre_n>\d*)|(?P<letter>[a-z]))?
        (?:-(?P<commits>\d+)-g(?P<hash>[0-9a-f]+))?$""",
    re.VERBOSE | re.IGNORECASE,
)
_PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2}
_RELEASE_RANK = 3


@total_ordering
@dataclass(frozen=True)
class FirmwareVersion:
    """A parsed firmware version. Ordering follows the upstream release sequence."""

    major: int
    minor: int
    letter: str = ""
    pre: str = ""
    pre_number: int = 0
    commits: int = 0
    commit_hash: str = ""

    @classmethod
    def parse(cls, text: str) -> FirmwareVersion:
        match = _VERSION.match(text.strip())
        if not match:
            raise ValueError(f"not an Ultimate firmware version: {text!r}")
        return cls(
            major=int(match["major"]),
            minor=int(match["minor"]),
            letter=(match["letter"] or "").lower(),
            pre=(match["pre"] or "").lower(),
            pre_number=int(match["pre_n"] or 0),
            commits=int(match["commits"] or 0),
            commit_hash=(match["hash"] or "").lower(),
        )

    @classmethod
    def try_parse(cls, text: str) -> FirmwareVersion | None:
        try:
            return cls.parse(text)
        except ValueError:
            return None

    @property
    def release(self) -> FirmwareVersion:
        """The tagged release this build descends from."""
        return FirmwareVersion(self.major, self.minor, self.letter, self.pre, self.pre_number)

    def _key(self) -> tuple[int, int, int, int, str, int]:
        rank = _PRE_RANK[self.pre] if self.pre else _RELEASE_RANK
        return (self.major, self.minor, rank, self.pre_number, self.letter, self.commits)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, FirmwareVersion):
            return NotImplemented
        return self._key() < other._key()

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FirmwareVersion):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}"
        text += f"{self.pre}{self.pre_number or ''}" if self.pre else self.letter
        if self.commit_hash:
            text += f"-{self.commits}-g{self.commit_hash}"
        return text
