"""GitHub: find the person's account through the organization's SAML SSO identities, then remove
them from the organization. Removal also drops every team membership and private repository access.

A GitHub username is not the work email, so the SSO identity (NameID = work email) is the
reliable link between the two. Without SAML SSO there is no safe way to match, and the step
becomes a problem for a person to check by hand.
"""

from __future__ import annotations

from urllib.parse import quote

import httpx

from ..steps import OffboardError, Person, Problem, Step

API_URL = "https://api.github.com"

IDENTITY_QUERY = """
query($org: String!, $email: String!) {
  organization(login: $org) {
    samlIdentityProvider {
      externalIdentities(first: 2, userName: $email) {
        nodes { samlIdentity { nameId } user { login } }
      }
    }
  }
}
"""


class GitHub:
    name = "GitHub"

    def __init__(self, org: str, token: str, http: httpx.Client | None = None):
        self.org = org
        self._http = http or httpx.Client(
            base_url=API_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=httpx.Timeout(20.0, connect=5.0),
        )

    def plan(self, person: Person) -> list[Step]:
        provider = self._identity_provider(person)
        if provider is None:
            return [
                Problem(
                    self.name,
                    f"SAML SSO is not enabled on {self.org}, so the email cannot be matched "
                    "to a GitHub account; check the members by hand",
                )
            ]
        identities = (provider.get("externalIdentities") or {}).get("nodes") or []
        if not identities:
            return [Step(self.name, "No GitHub account linked to this email through SSO")]
        matches = [i for i in identities if nameid(i) == person.email.lower()]
        if len(matches) != 1:
            # Never remove someone else because a filter matched loosely.
            return [
                Problem(self.name, "SSO identities do not match this email exactly once; not touching them")
            ]
        user = matches[0].get("user")
        if not user:
            return [Step(self.name, "SSO identity exists but is not linked to a GitHub account")]

        login = user["login"]
        path = f"/orgs/{quote(self.org)}/memberships/{quote(login)}"
        membership = self._http.get(path)
        if membership.status_code == 404:
            return [Step(self.name, f"{login} is not a member of {self.org}")]
        check(membership)
        owner = " (organization owner)" if membership.json().get("role") == "admin" else ""
        return [
            Step(
                self.name,
                f"Remove {login}{owner} from {self.org} (ends team and private repository access)",
                lambda: check(self._http.delete(path)),
            )
        ]

    def _identity_provider(self, person: Person) -> dict | None:
        response = self._http.post(
            "/graphql",
            json={"query": IDENTITY_QUERY, "variables": {"org": self.org, "email": person.email}},
        )
        check(response)
        body = response.json()
        if body.get("errors"):
            raise OffboardError(f"GitHub GraphQL: {body['errors'][0].get('message', 'query failed')}")
        org = (body.get("data") or {}).get("organization")
        if org is None:
            raise OffboardError(f"GitHub organization {self.org} not found or not visible to this token")
        return org.get("samlIdentityProvider")


def nameid(identity: dict) -> str:
    return ((identity.get("samlIdentity") or {}).get("nameId") or "").lower()


def check(response: httpx.Response) -> None:
    if response.is_error:
        raise OffboardError(f"GitHub {response.request.method}: HTTP {response.status_code}")
