"""Plan across all systems, then execute every action, writing each result to an audit log."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .steps import Person, Problem, Step, redact


@dataclass
class Result:
    system: str
    description: str
    status: str  # done | failed | info | error
    error: str | None = None


def build_plan(person: Person, systems: list) -> list[Step]:
    """Ask every system what it would do. A system that can't be read doesn't stop the others."""
    plan: list[Step] = []
    for system in systems:
        try:
            plan.extend(system.plan(person))
        except Exception as exc:  # one broken system must not block offboarding
            plan.append(Problem(system.name, f"Could not read current state: {exc or type(exc).__name__}"))
    return plan


def execute(person: Person, plan: list[Step], audit: AuditLog) -> list[Result]:
    """Run every action in order. A failure is recorded and the next action still runs:
    when someone leaves, revoking the remaining access matters more than stopping early."""
    results = []
    for step in plan:
        if isinstance(step, Problem):
            result = Result(step.system, step.description, "error", step.description)
        elif not step.is_action:
            result = Result(step.system, step.description, "info")
        else:
            try:
                step.run()
                result = Result(step.system, step.description, "done")
            except Exception as exc:  # record and continue with the next system
                result = Result(step.system, step.description, "failed", str(exc) or type(exc).__name__)
        audit.write(person, result)
        results.append(result)
    return results


class AuditLog:
    """One JSON line per step: when, who, which system, what, and the outcome. No secrets."""

    def __init__(self, folder: Path, person: Person, secrets: list[str] | None = None):
        self.secrets = secrets or []
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.path = folder / f"offboard-{person.email}-{stamp}.jsonl"

    def write(self, person: Person, result: Result) -> None:
        entry = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "person": person.email,
            "system": result.system,
            "step": redact(result.description, self.secrets),
            "status": result.status,
        }
        if result.error:
            entry["error"] = redact(result.error, self.secrets)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
