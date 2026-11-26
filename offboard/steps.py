"""The building blocks: a Person to offboard and the Steps each system plans for them."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def check_email(value: str) -> str:
    """Emails end up in API paths and filters, so reject anything that isn't one."""
    value = value.strip()
    if not EMAIL.match(value):
        raise ValueError(f"Not a valid email address: {value!r}")
    return value


@dataclass(frozen=True)
class Person:
    email: str
    transfer_to: str | None = None  # who receives their files (usually the manager)


@dataclass
class Step:
    """One thing to do in one system.

    `run` is None for informational steps ("already suspended", "no account"),
    which are shown in the plan but need no action.
    """

    system: str
    description: str
    run: Callable[[], object] | None = None

    @property
    def is_action(self) -> bool:
        return self.run is not None


class Problem(Step):
    """Something found while planning that needs a person (shown as FAIL, counted as a failure)."""


class OffboardError(RuntimeError):
    """A system refused an action; the message explains what to do."""


def redact(text: str, secrets: list[str]) -> str:
    """Remove secret values from text before it is printed or written to the audit log."""
    for secret in secrets:
        if len(secret) >= 6:
            text = text.replace(secret, "***")
    return text
