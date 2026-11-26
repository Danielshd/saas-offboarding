"""Slack: deactivate the account through the SCIM API (needs a Business+ or Enterprise plan)."""

from __future__ import annotations

import httpx

from ..steps import OffboardError, Person, Problem, Step

SCIM_URL = "https://api.slack.com/scim/v1"


class Slack:
    name = "Slack"

    def __init__(self, scim_token: str, http: httpx.Client | None = None):
        self._http = http or httpx.Client(
            base_url=SCIM_URL,
            headers={"Authorization": f"Bearer {scim_token}", "Accept": "application/json"},
            timeout=httpx.Timeout(20.0, connect=5.0),
        )

    def plan(self, person: Person) -> list[Step]:
        response = self._http.get("/Users", params={"filter": f'email eq "{person.email}"'})
        check(response)
        users = response.json().get("Resources", [])
        if not users:
            return [Step(self.name, "No Slack account with this email")]
        user = users[0]
        if person.email.lower() not in account_emails(user):
            # Never deactivate someone else because a filter matched loosely.
            return [Problem(self.name, "Slack returned an account with a different email; not touching it")]
        if not user.get("active", True):
            return [Step(self.name, "Already deactivated")]
        return [
            Step(
                self.name,
                "Deactivate account (messages are kept)",
                lambda: check(self._http.delete(f"/Users/{user['id']}")),
            )
        ]


def account_emails(user: dict) -> set[str]:
    emails = {(e.get("value") or "").lower() for e in user.get("emails", [])}
    return emails | {(user.get("userName") or "").lower()}


def check(response: httpx.Response) -> None:
    if response.is_error:
        raise OffboardError(f"Slack SCIM {response.request.method}: HTTP {response.status_code}")
