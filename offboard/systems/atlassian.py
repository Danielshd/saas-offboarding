"""Atlassian (Jira, Confluence): deactivate the managed account through the organization API."""

from __future__ import annotations

import httpx

from ..steps import OffboardError, Person, Problem, Step

API_URL = "https://api.atlassian.com"
MAX_PAGES = 1000  # safety stop if the API keeps returning a "next" cursor


class Atlassian:
    name = "Atlassian"

    def __init__(self, org_id: str, api_key: str, http: httpx.Client | None = None):
        self.org_id = org_id
        self._http = http or httpx.Client(
            base_url=API_URL,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=httpx.Timeout(30.0, connect=5.0),
        )

    def plan(self, person: Person) -> list[Step]:
        account = self._find(person.email)
        if account is None:
            return [Step(self.name, "No managed Atlassian account with this email")]
        state = account.get("account_status")
        if state in ("inactive", "closed"):
            return [Step(self.name, f"Already {state}")]
        if state != "active":
            return [Problem(self.name, f"Unexpected account status {state!r}: check it by hand")]
        account_id = account["account_id"]
        return [
            Step(
                self.name,
                "Deactivate account (frees the license, content is kept)",
                lambda: self._disable(account_id),
            )
        ]

    def _find(self, email: str) -> dict | None:
        """Page through the organization's managed accounts and match the email."""
        params: dict = {}
        for _ in range(MAX_PAGES):
            response = self._http.get(f"/admin/v1/orgs/{self.org_id}/users", params=params)
            if response.is_error:
                raise OffboardError(f"Atlassian user lookup: HTTP {response.status_code}")
            body = response.json()
            for account in body.get("data", []):
                if (account.get("email") or "").lower() == email.lower():
                    return account
            cursor = (body.get("links") or {}).get("next")
            if not cursor:
                return None
            params = {"cursor": cursor}
        raise OffboardError(f"Atlassian user lookup stopped after {MAX_PAGES} pages")

    def _disable(self, account_id: str) -> None:
        response = self._http.post(
            f"/users/{account_id}/manage/lifecycle/disable",
            json={"message": "Account deactivated as part of offboarding"},
        )
        if response.status_code == 403:
            raise OffboardError(
                "Atlassian refused (HTTP 403). The account is probably synced from your identity "
                "provider (SCIM); deactivating it there removes it here too."
            )
        if response.is_error:
            raise OffboardError(f"Atlassian deactivate: HTTP {response.status_code}")
