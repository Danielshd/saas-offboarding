"""Okta: end every session first (cuts SSO access to all apps), then suspend."""

from __future__ import annotations

from urllib.parse import quote

import httpx

from ..steps import OffboardError, Person, Problem, Step

SUSPENDABLE = {"ACTIVE"}  # Okta only allows suspending ACTIVE users
DONE = {"SUSPENDED", "DEPROVISIONED"}
# Statuses Okta cannot suspend. Deactivating is the only way to block them; note that it can
# also unassign apps that Okta provisions, so it is used only for these known cases.
DEACTIVATE_INSTEAD = {"LOCKED_OUT", "PASSWORD_EXPIRED", "RECOVERY", "STAGED", "PROVISIONED"}


class Okta:
    name = "Okta"

    def __init__(self, org_url: str, api_token: str, http: httpx.Client | None = None):
        self._http = http or httpx.Client(
            base_url=org_url.rstrip("/"),
            headers={"Authorization": f"SSWS {api_token}", "Accept": "application/json"},
            timeout=httpx.Timeout(20.0, connect=5.0),
        )

    def plan(self, person: Person) -> list[Step]:
        response = self._http.get(f"/api/v1/users/{quote(person.email, safe='@.')}")
        if response.status_code == 404:
            return [Step(self.name, "No Okta user with this login")]
        raise_for_status(response)
        user = response.json()
        user_id, status = user["id"], user["status"]

        if status == "DEPROVISIONED":
            return [Step(self.name, "Already deactivated")]
        steps = [
            Step(
                self.name,
                "Revoke all sessions and OAuth tokens",
                lambda: self._call("DELETE", f"/api/v1/users/{user_id}/sessions", {"oauthTokens": "true"}),
            )
        ]
        if status in SUSPENDABLE:
            steps.append(
                Step(
                    self.name,
                    "Suspend user (reversible; keeps apps assigned)",
                    lambda: self._call("POST", f"/api/v1/users/{user_id}/lifecycle/suspend"),
                )
            )
        elif status in DONE:
            steps.append(Step(self.name, f"Already {status.lower()}"))
        elif status in DEACTIVATE_INSTEAD:
            steps.append(
                Step(
                    self.name,
                    f"Deactivate user (status {status} cannot be suspended)",
                    lambda: self._call("POST", f"/api/v1/users/{user_id}/lifecycle/deactivate"),
                )
            )
        else:
            steps.append(Problem(self.name, f"Unknown Okta status {status}: block the user by hand"))
        return steps

    def _call(self, method: str, path: str, params: dict | None = None) -> None:
        raise_for_status(self._http.request(method, path, params=params))


def raise_for_status(response: httpx.Response) -> None:
    if response.is_error:
        raise OffboardError(
            f"Okta {response.request.method} {response.request.url.path}: HTTP {response.status_code}"
        )
