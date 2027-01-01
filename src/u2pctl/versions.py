"""Ultimate firmware version strings: ``3.11``, ``3.14d``, ``3.0beta7``, ``v3.16-6-ga7c16e895``."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_VERSION = re.compile(
    r"""^v?(?P<major>\d+)\.(?P<minor>\d+)
        (?:(?P<pre>alpha|beta|rc)(?P<pre_n>\d*)|(?P<letter>[a-z]))?
        (?:-(?P<commits>\d+)-g(?P<hash>[0-9a-f]+))?$""",
    re.VERBOSE | re.IGNORECASE,
)
_PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2}
_RELEASE_RANK = 3


@dataclass(frozen=True, order=True)
class FirmwareVersion:
    """A parsed firmware version. Ordering follows the upstream release sequence."""

    order: tuple[int, int, int, int, str, int] = field(init=False, repr=False)
    major: int = field(compare=False)
    minor: int = field(compare=False)
    letter: str = field(default="", compare=False)
    pre: str = field(default="", compare=False)
    pre_number: int = field(default=0, compare=False)
    commits: int = field(default=0, compare=False)
    commit_hash: str = field(default="", compare=False)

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

    def __post_init__(self) -> None:
        rank = _PRE_RANK[self.pre] if self.pre else _RELEASE_RANK
        key = (self.major, self.minor, rank, self.pre_number, self.letter, self.commits)
        object.__setattr__(self, "order", key)

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}"
        text += f"{self.pre}{self.pre_number or ''}" if self.pre else self.letter
        if self.commit_hash:
            text += f"-{self.commits}-g{self.commit_hash}"
        return text
