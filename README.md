# saas-offboarding

[![CI](https://github.com/Danielshd/saas-offboarding/actions/workflows/ci.yml/badge.svg)](https://github.com/Danielshd/saas-offboarding/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-blue)
![License](https://img.shields.io/badge/license-MIT-green)

A command-line tool that **offboards a person across Okta, Google Workspace, Slack, Atlassian and GitHub** in one go. It shows the plan first, asks you to type the person's email to confirm, keeps going if one system fails, and writes every step to an audit log.

```bash
offboard dana@company.com --transfer-to manager@company.com             # plan only
offboard dana@company.com --transfer-to manager@company.com --execute   # do it
```

## Why I built it

Offboarding is one of the most security-critical IT processes: a person who left must lose access everywhere, quickly, and you must be able to prove it later. It is also easy to get wrong when it is done by hand or by a fragile workflow.

I reviewed an existing no-code offboarding workflow and found ten defects, three of them critical. The patterns behind them were always the same:

- a step that **silently did nothing** (wrong ID, user already changed),
- one failed step that **stopped every step after it**, leaving access open,
- **no record** of what actually happened.

This tool is built around fixing exactly those three problems: it plans from the real current state, never stops early, and logs everything.

## What it does

| System | Steps | Notes |
| --- | --- | --- |
| **Okta** | Revoke all sessions and OAuth tokens → suspend | Runs first: ending the identity-provider session cuts SSO access to every app at once. Users Okta can't suspend (locked out, password expired, in recovery, staged, provisioned) are deactivated instead; any other status is flagged for a person. |
| **Google Workspace** | Sign out of all devices → suspend → transfer Drive files to the manager | Suspending keeps mail and files for handover and legal hold. Uses the Admin SDK Data Transfer API. |
| **Slack** | Deactivate the account (SCIM API) | Messages are kept. Needs a Business+ or Enterprise plan. The account Slack returns must have the person's email, or nothing is touched. |
| **Atlassian** | Deactivate the managed account (Jira, Confluence) | Frees the license, keeps content. Explains the 403 you get when the account is synced from your identity provider. |
| **GitHub** | Remove from the organization | The GitHub username is not the work email, so the account is found through the organization's SAML SSO identity (NameID = work email). Removal ends team and private repository access; the personal account stays, and an owner can reinstate the person within three months. Without SAML SSO the step is flagged for a person instead of guessing. |

Systems without credentials are skipped and say so. `--only okta,slack` limits the run. Configuration mistakes stop the run instead of quietly offboarding fewer systems: nothing configured, a system named in `--only` without credentials, or a half-configured system (for example a URL without a token) all exit with code `2`.

## Example

```text
$ offboard dana@example.com --transfer-to boss@example.com --execute

Offboarding plan for dana@example.com:
  [DO  ] Okta: Revoke all sessions and OAuth tokens
  [DO  ] Okta: Suspend user (reversible; keeps apps assigned)
  [DO  ] Google Workspace: Sign out of all devices and browsers
  [DO  ] Google Workspace: Suspend account (mail and files are kept)
  [DO  ] Google Workspace: Transfer Drive files to boss@example.com
  [DO  ] Slack: Deactivate account (messages are kept)
  [--  ] Atlassian: Already inactive

Type dana@example.com to confirm: dana@example.com

Results:
  [OK  ] Okta: Revoke all sessions and OAuth tokens
  [OK  ] Okta: Suspend user (reversible; keeps apps assigned)
  [OK  ] Google Workspace: Sign out of all devices and browsers
  [OK  ] Google Workspace: Suspend account (mail and files are kept)
  [OK  ] Google Workspace: Transfer Drive files to boss@example.com
  [FAIL] Slack: Deactivate account (messages are kept)  (Slack SCIM DELETE: HTTP 403)
  [--  ] Atlassian: Already inactive

6 of 7 steps OK. Audit log: audit/offboard-dana@example.com-20261126T101500Z.jsonl
```

Slack failed, but everything after it still ran, the exit code is `1` and the failure is in the audit log, so it can't be missed. Running the same command again is safe: account changes already done show as `--` (already suspended, already deactivated, Drive transfer already requested); signing out and revoking sessions simply run again, which is harmless.

Audit log (one JSON line per step):

```json
{"time": "2026-11-26T10:15:02+00:00", "person": "dana@example.com", "system": "Okta", "step": "Suspend user (reversible; keeps apps assigned)", "status": "done"}
{"time": "2026-11-26T10:15:04+00:00", "person": "dana@example.com", "system": "Slack", "step": "Deactivate account (messages are kept)", "status": "failed", "error": "Slack SCIM DELETE: HTTP 403"}
```

## How it works

```mermaid
flowchart LR
    A["offboard EMAIL"] --> B["Plan<br/>each system reads the<br/>current state"]
    B --> C{"--execute and<br/>typed email matches?"}
    C -- no --> D["Show plan, change nothing"]
    C -- yes --> E["Execute every action in order<br/>Okta → Google → Slack → Atlassian → GitHub"]
    E --> F["Audit log (JSONL)<br/>+ summary + exit code"]
```

The core idea is **plan, then execute**:

1. **Plan.** Every system has a `plan(person)` method that reads the person's *current* state and returns a list of `Step`s. A step is either an action (with a `run` function) or information ("Already suspended"). Because the plan is based on real state, nothing is done twice and nothing silently fails on a missing account.
2. **Confirm.** You see the full plan. Executing requires `--execute` *and* typing the email (or `--confirm EMAIL` for automation).
3. **Execute.** Actions run in a fixed order. If one fails, the error is recorded and **the next action still runs**: when someone leaves, closing the remaining access matters more than stopping early.
4. **Report.** Each step goes to the audit log as it happens; the exit code is `1` if anything failed.

Adding a system means adding one class with a `name` and a `plan()` method; the runner, confirmation and audit log stay the same.

## Safety by design

| Principle | How |
| --- | --- |
| Look before you change | Dry run by default; the plan shows every action, and problems (unknown status, manager not found) as `FAIL`. |
| No accidental runs | `--execute` plus typing the exact email. |
| Reversible first | Suspend, don't delete. Deleting accounts is a separate, later decision (legal hold, handover). |
| Never stop half-way | A failure is recorded and the remaining systems still run. |
| Idempotent | Re-running skips account changes that are already done and never submits a second Drive transfer. |
| Provable | JSONL audit log per run, also when there was nothing to do. Token values are stripped of stray line endings and redacted from all output and the audit log. |
| Safe input | The email is validated before it goes into API paths and SCIM filters. |
| Encrypted only | The Okta URL must be `https://`. |

## Tech stack and why

| Technology | Why I chose it |
| --- | --- |
| **Python 3.11+** | Readable by admins; one small class per system. |
| **httpx** | Okta, Slack SCIM, Atlassian and GitHub are plain HTTP APIs (GitHub: one GraphQL query for the SSO identity, REST for membership); httpx gives timeouts and a clean client per system. |
| **google-api-python-client + google-auth** | Google's official clients for the Admin SDK (Directory and Data Transfer), with a service account using domain-wide delegation. |
| **dataclasses** | `Person`, `Step` and `Result` are simple, typed records that are easy to print, test and log. |
| **pytest + respx + unittest.mock** | respx fakes the REST APIs; `MagicMock` fakes Google's client. Tests cover every system's decisions and the runner's "continue on failure" rule, with no real accounts. |
| **ruff** | Lint and format with security (bandit) rules. |
| **GitHub Actions** | Tests on Python 3.11, 3.12 and 3.13. |

## Setup

```bash
git clone https://github.com/Danielshd/saas-offboarding.git
cd saas-offboarding
python -m venv .venv && source .venv/bin/activate
pip install .
cp .env.example .env   # fill in the systems you use, then: set -a; source .env; set +a
```

Least-privilege credentials for each system:

| System | Environment variables | Credential |
| --- | --- | --- |
| Okta | `OKTA_ORG_URL`, `OKTA_API_TOKEN` | API token of a service user with a custom admin role limited to reading users, clearing sessions and changing lifecycle (suspend/deactivate). |
| Google Workspace | `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_ADMIN_EMAIL` | Service account with domain-wide delegation for `admin.directory.user`, `admin.directory.user.security` (sign-out) and `admin.datatransfer`, acting as an admin with user-management and data-transfer privileges. |
| Slack | `SLACK_SCIM_TOKEN` | A token with the `admin` scope from an org owner or admin (SCIM API). |
| Atlassian | `ATLASSIAN_ORG_ID`, `ATLASSIAN_API_KEY` | Organization API key from admin.atlassian.com. |
| GitHub | `GITHUB_ORG`, `GITHUB_TOKEN` | Token of an organization owner: fine-grained with *Organization → Members: read and write*, or classic with `admin:org`. Reading SSO identities needs an owner. |

## Usage

```text
offboard EMAIL [--transfer-to EMAIL] [--only okta,google,slack,atlassian,github]
               [--execute] [--confirm EMAIL] [--audit-dir DIR]
```

Exit codes: `0` everything OK (or a clean dry run), `1` a step failed, a system could not be read or the plan has a problem, `2` confirmation mismatch or configuration error.

## Run the tests

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check .
pytest -q
```

## Project structure

```
offboard/
├── cli.py            # flags, plan display, confirmation, results
├── runner.py         # build_plan, execute (continue on failure), AuditLog
├── steps.py          # Person, Step, email validation
├── config.py         # which systems are configured, fixed order
└── systems/
    ├── okta.py
    ├── google.py
    ├── slack.py
    ├── atlassian.py
    └── github.py
tests/
```

## Limitations and next steps

- Covers five systems; Zoom and an MDM (wipe or lock the laptop) are natural next steps.
- GitHub matching needs SAML SSO with the work email as NameID. Organizations without SSO need a manual check of the member list.
- Starts from an email; triggering it from the HR system's termination event would remove the manual step.
- A "day 30" mode to deactivate or delete accounts after the retention period.
- Returning the laptop: link to an asset inventory (see [it-asset-inventory](https://github.com/Danielshd/it-asset-inventory)) to open a hardware return task.

## License

[MIT](LICENSE)
