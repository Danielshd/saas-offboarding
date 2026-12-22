"""offboard user@company.com [--transfer-to manager@company.com] [--execute]"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from .config import SYSTEM_KEYS, ConfigError, build_systems, missing_vars, secret_values, status
from .runner import AuditLog, build_plan, execute
from .steps import Person, Problem, check_email, redact

SYMBOLS = {"done": "OK  ", "failed": "FAIL", "info": "--  ", "error": "FAIL"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="offboard",
        description="Offboard a person across Okta, Google Workspace, Slack, Atlassian and GitHub.",
    )
    p.add_argument("email", help="the person's work email")
    p.add_argument("--transfer-to", metavar="EMAIL", help="who receives their Google Drive files")
    p.add_argument(
        "--only",
        metavar="SYSTEMS",
        help=f"comma-separated subset of: {','.join(SYSTEM_KEYS)}",
    )
    p.add_argument("--execute", action="store_true", help="make the changes (default: show the plan)")
    p.add_argument(
        "--confirm",
        metavar="EMAIL",
        help="non-interactive confirmation for automation (must equal the email)",
    )
    p.add_argument("--audit-dir", type=Path, default=Path("audit"), help="where audit logs are written")
    return p


def choose_systems(args, parser) -> list:
    """Build the configured systems. Configuration mistakes stop the run (exit 2) instead of
    quietly offboarding fewer systems than you think."""
    explicit = args.only is not None
    selected = [k.strip() for k in args.only.split(",") if k.strip()] if explicit else list(SYSTEM_KEYS)
    if explicit and not selected:
        parser.error("--only needs at least one system")
    unknown = set(selected) - set(SYSTEM_KEYS)
    if unknown:
        parser.error(f"unknown system(s): {', '.join(sorted(unknown))}")

    ready = []
    for key in selected:
        state = status(key)
        if state == "partial":
            raise ConfigError(f"{key} is only partly configured; missing {', '.join(missing_vars(key))}")
        if state == "missing" and explicit:
            raise ConfigError(f"{key} was requested with --only but is not configured")
        if state == "missing":
            print(f"--   {key}: not configured, skipped")
        else:
            ready.append(key)
    if not ready:
        raise ConfigError("no system is configured; set the variables from .env.example")
    return build_systems(ready)


def main(argv=None, systems=None, ask: Callable[[str], str] = input) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        person = Person(check_email(args.email), check_email(args.transfer_to) if args.transfer_to else None)
    except ValueError as exc:
        parser.error(str(exc))

    secrets = secret_values()
    if systems is None:
        try:
            systems = choose_systems(args, parser)
        except (ConfigError, OSError) as exc:
            print(f"Configuration error: {redact(str(exc), secrets)}", file=sys.stderr)
            return 2

    plan = build_plan(person, systems)
    print(f"\nOffboarding plan for {person.email}:")
    for step in plan:
        mark = "FAIL" if isinstance(step, Problem) else ("DO  " if step.is_action else "--  ")
        print(f"  [{mark}] {step.system}: {redact(step.description, secrets)}")

    actions = [s for s in plan if s.is_action]
    problems = any(isinstance(s, Problem) for s in plan)
    if not args.execute:
        print(f"\nDRY RUN: {len(actions)} action(s) planned, nothing changed. Add --execute to run them.")
        return 1 if problems else 0

    if actions:
        typed = args.confirm if args.confirm is not None else ask(f"\nType {person.email} to confirm: ")
        if typed.strip().lower() != person.email.lower():
            print("Confirmation did not match. Nothing was changed.")
            return 2

    audit = AuditLog(args.audit_dir, person, secrets)
    results = execute(person, plan, audit)  # with no actions this still records what was found
    print("\nResults:" if actions else "\nNothing to do.")
    for r in results:
        line = f"  [{SYMBOLS[r.status]}] {r.system}: {redact(r.description, secrets)}"
        print(line + (f"  ({redact(r.error, secrets)})" if r.error and r.status == "failed" else ""))
    failed = [r for r in results if r.status in ("failed", "error")]
    print(f"\n{len(results) - len(failed)} of {len(results)} steps OK. Audit log: {audit.path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
