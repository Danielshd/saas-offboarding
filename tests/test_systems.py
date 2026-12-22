import json
from unittest.mock import MagicMock

import httplib2
import httpx
import pytest
import respx
from googleapiclient.errors import HttpError

from offboard.steps import OffboardError, Person, Problem
from offboard.systems.atlassian import API_URL, Atlassian
from offboard.systems.github import API_URL as GH_API
from offboard.systems.github import GitHub
from offboard.systems.google import SCOPES, GoogleWorkspace
from offboard.systems.okta import Okta
from offboard.systems.slack import SCIM_URL, Slack

OKTA = "https://acme.okta.com"
DANA = Person("dana@example.com", transfer_to="boss@example.com")


def descriptions(steps):
    return [(s.description, s.is_action) for s in steps]


# --- Okta ------------------------------------------------------------------------------


@respx.mock
def test_okta_active_user_gets_sessions_revoked_then_suspended():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "ACTIVE"})
    )
    revoke = respx.delete(f"{OKTA}/api/v1/users/00u1/sessions", params={"oauthTokens": "true"}).mock(
        return_value=httpx.Response(204)
    )
    suspend = respx.post(f"{OKTA}/api/v1/users/00u1/lifecycle/suspend").mock(
        return_value=httpx.Response(200, json={})
    )
    steps = Okta(OKTA, "t").plan(DANA)
    assert descriptions(steps) == [
        ("Revoke all sessions and OAuth tokens", True),
        ("Suspend user (reversible; keeps apps assigned)", True),
    ]
    for step in steps:
        step.run()
    assert revoke.called and suspend.called


@respx.mock
def test_okta_already_suspended_only_revokes_sessions():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "SUSPENDED"})
    )
    steps = Okta(OKTA, "t").plan(DANA)
    assert descriptions(steps) == [
        ("Revoke all sessions and OAuth tokens", True),
        ("Already suspended", False),
    ]


@respx.mock
def test_okta_locked_out_user_is_deactivated_instead():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "LOCKED_OUT"})
    )
    steps = Okta(OKTA, "t").plan(DANA)
    assert steps[1].description == "Deactivate user (status LOCKED_OUT cannot be suspended)"


@respx.mock
def test_okta_missing_and_deprovisioned_users_need_nothing():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(return_value=httpx.Response(404))
    assert descriptions(Okta(OKTA, "t").plan(DANA)) == [("No Okta user with this login", False)]


@respx.mock
def test_okta_failed_action_raises_with_status_not_token():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "ACTIVE"})
    )
    respx.delete(f"{OKTA}/api/v1/users/00u1/sessions").mock(return_value=httpx.Response(403))
    step = Okta(OKTA, "secret-token").plan(DANA)[0]
    with pytest.raises(OffboardError) as err:
        step.run()
    assert "HTTP 403" in str(err.value) and "secret-token" not in str(err.value)


# --- Slack -----------------------------------------------------------------------------


@respx.mock
def test_slack_active_user_is_deactivated():
    lookup = respx.get(f"{SCIM_URL}/Users").mock(
        return_value=httpx.Response(
            200,
            json={"Resources": [{"id": "U123", "active": True, "emails": [{"value": "Dana@example.com"}]}]},
        )
    )
    deactivate = respx.delete(f"{SCIM_URL}/Users/U123").mock(return_value=httpx.Response(204))
    [step] = Slack("t").plan(DANA)
    assert lookup.calls[0].request.url.params["filter"] == 'email eq "dana@example.com"'
    step.run()
    assert deactivate.called


@respx.mock
def test_slack_inactive_or_missing_user_needs_nothing():
    respx.get(f"{SCIM_URL}/Users").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "Resources": [{"id": "U1", "active": False, "emails": [{"value": "dana@example.com"}]}]
                },
            ),
            httpx.Response(200, json={"Resources": []}),
        ]
    )
    assert descriptions(Slack("t").plan(DANA)) == [("Already deactivated", False)]
    assert descriptions(Slack("t").plan(DANA)) == [("No Slack account with this email", False)]


# --- Atlassian -------------------------------------------------------------------------


@respx.mock
def test_atlassian_pages_through_accounts_and_disables():
    users = f"{API_URL}/admin/v1/orgs/org1/users"
    respx.get(users, params={"cursor": "page2"}).mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"account_id": "a2", "email": "Dana@Example.com", "account_status": "active"}]},
        )
    )
    respx.get(users).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [{"account_id": "a1", "email": "other@example.com", "account_status": "active"}],
                "links": {"next": "page2"},
            },
        )
    )
    disable = respx.post(f"{API_URL}/users/a2/manage/lifecycle/disable").mock(
        return_value=httpx.Response(204)
    )
    [step] = Atlassian("org1", "key").plan(DANA)
    step.run()
    assert disable.called


@respx.mock
def test_atlassian_explains_scim_managed_accounts():
    respx.get(f"{API_URL}/admin/v1/orgs/org1/users").mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"account_id": "a1", "email": "dana@example.com", "account_status": "active"}]},
        )
    )
    respx.post(f"{API_URL}/users/a1/manage/lifecycle/disable").mock(return_value=httpx.Response(403))
    [step] = Atlassian("org1", "key").plan(DANA)
    with pytest.raises(OffboardError, match="identity"):
        step.run()


@respx.mock
def test_atlassian_inactive_account_needs_nothing():
    respx.get(f"{API_URL}/admin/v1/orgs/org1/users").mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"account_id": "a1", "email": "dana@example.com", "account_status": "inactive"}]},
        )
    )
    assert descriptions(Atlassian("org1", "key").plan(DANA)) == [("Already inactive", False)]


# --- Google Workspace ------------------------------------------------------------------


def google(users: dict, existing=()):
    """Fake Directory + Data Transfer services. `users` maps email -> user dict (missing = 404)."""
    directory, transfer = MagicMock(), MagicMock()

    def get_user(userKey, fields):  # same keyword name the Google client uses
        request = MagicMock()
        if userKey in users:
            request.execute.return_value = users[userKey]
        else:
            request.execute.side_effect = HttpError(httplib2.Response({"status": 404}), b"{}")
        return request

    directory.users.return_value.get.side_effect = get_user
    transfer.applications.return_value.list.return_value.execute.return_value = {
        "applications": [{"id": "55656082996", "name": "Drive and Docs"}, {"id": "1", "name": "Calendar"}]
    }
    transfer.transfers.return_value.list.return_value.execute.return_value = {"dataTransfers": existing}
    return GoogleWorkspace(directory, transfer), directory, transfer


def test_google_signs_out_suspends_and_transfers():
    gw, directory, transfer = google(
        {"dana@example.com": {"id": "111", "suspended": False}, "boss@example.com": {"id": "222"}}
    )
    steps = gw.plan(DANA)
    assert descriptions(steps) == [
        ("Sign out of all devices and browsers", True),
        ("Suspend account (mail and files are kept)", True),
        ("Transfer Drive files to boss@example.com", True),
    ]
    for step in steps:
        step.run()
    directory.users.return_value.signOut.assert_called_once_with(userKey="dana@example.com")
    directory.users.return_value.update.assert_called_once_with(
        userKey="dana@example.com", body={"suspended": True}
    )
    body = transfer.transfers.return_value.insert.call_args.kwargs["body"]
    assert body["oldOwnerUserId"] == "111" and body["newOwnerUserId"] == "222"
    assert body["applicationDataTransfers"][0]["applicationId"] == "55656082996"


def test_google_already_suspended_and_no_transfer_target():
    gw, *_ = google({"dana@example.com": {"id": "111", "suspended": True}})
    steps = gw.plan(Person("dana@example.com"))
    assert descriptions(steps)[1:] == [
        ("Already suspended", False),
        ("No --transfer-to given: Drive files stay with the account", False),
    ]


def test_google_missing_accounts():
    gw, *_ = google({"dana@example.com": {"id": "111", "suspended": False}})
    assert gw.plan(DANA)[-1].description == "Cannot transfer files: boss@example.com not found"
    gw, *_ = google({})
    assert descriptions(gw.plan(DANA)) == [("No Google account with this email", False)]


@respx.mock
def test_okta_deactivate_path_calls_the_lifecycle_endpoint():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "PASSWORD_EXPIRED"})
    )
    deactivate = respx.post(f"{OKTA}/api/v1/users/00u1/lifecycle/deactivate").mock(
        return_value=httpx.Response(200, json={})
    )
    Okta(OKTA, "t").plan(DANA)[1].run()
    assert deactivate.called


@respx.mock
def test_okta_unknown_status_needs_a_person():
    respx.get(f"{OKTA}/api/v1/users/dana@example.com").mock(
        return_value=httpx.Response(200, json={"id": "00u1", "status": "SOMETHING_NEW"})
    )
    assert isinstance(Okta(OKTA, "t").plan(DANA)[1], Problem)


@respx.mock
def test_slack_never_touches_an_account_with_a_different_email():
    respx.get(f"{SCIM_URL}/Users").mock(
        return_value=httpx.Response(
            200, json={"Resources": [{"id": "U9", "active": True, "emails": [{"value": "dan@example.com"}]}]}
        )
    )
    deactivate = respx.delete(f"{SCIM_URL}/Users/U9")
    [step] = Slack("t").plan(DANA)
    assert isinstance(step, Problem)
    assert not deactivate.called


@respx.mock
def test_atlassian_unexpected_status_is_a_problem():
    respx.get(f"{API_URL}/admin/v1/orgs/org1/users").mock(
        return_value=httpx.Response(200, json={"data": [{"account_id": "a1", "email": "dana@example.com"}]})
    )
    assert isinstance(Atlassian("org1", "key").plan(DANA)[0], Problem)


def test_google_requests_the_sign_out_scope():
    assert "https://www.googleapis.com/auth/admin.directory.user.security" in SCOPES


def test_google_unknown_transfer_target_is_a_failure_not_info():
    gw, *_ = google({"dana@example.com": {"id": "111", "suspended": False}})
    assert isinstance(gw.plan(DANA)[-1], Problem)


def test_google_does_not_submit_a_second_drive_transfer():
    existing = [{"applicationDataTransfers": [{"applicationId": "55656082996"}]}]
    gw, _, transfer = google(
        {"dana@example.com": {"id": "111", "suspended": True}, "boss@example.com": {"id": "222"}}, existing
    )
    steps = gw.plan(DANA)
    assert descriptions(steps)[-1] == ("Drive transfer already requested", False)
    transfer.transfers.return_value.list.assert_called_with(oldOwnerUserId="111")


# --- GitHub ----------------------------------------------------------------------------

GH_ORG = "acme"


def github_identities(*nodes, sso=True):
    provider = {"externalIdentities": {"nodes": list(nodes)}} if sso else None
    return httpx.Response(200, json={"data": {"organization": {"samlIdentityProvider": provider}}})


def identity(email, login="dana-gh"):
    return {"samlIdentity": {"nameId": email}, "user": {"login": login} if login else None}


@respx.mock
def test_github_member_found_through_sso_is_removed_from_the_org():
    graphql = respx.post(f"{GH_API}/graphql").mock(
        return_value=github_identities(identity("Dana@Example.com"))
    )
    respx.get(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(
        return_value=httpx.Response(200, json={"role": "member", "state": "active"})
    )
    remove = respx.delete(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(return_value=httpx.Response(204))
    steps = GitHub(GH_ORG, "t").plan(DANA)
    assert descriptions(steps) == [
        ("Remove dana-gh from acme (ends team and private repository access)", True)
    ]
    steps[0].run()
    assert remove.called
    variables = json.loads(graphql.calls[0].request.content)["variables"]
    assert variables == {"org": "acme", "email": "dana@example.com"}


@respx.mock
def test_github_owner_is_labelled_in_the_plan():
    respx.post(f"{GH_API}/graphql").mock(return_value=github_identities(identity("dana@example.com")))
    respx.get(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(
        return_value=httpx.Response(200, json={"role": "admin", "state": "active"})
    )
    steps = GitHub(GH_ORG, "t").plan(DANA)
    assert "(organization owner)" in steps[0].description


@respx.mock
def test_github_without_sso_is_a_problem_not_a_guess():
    respx.post(f"{GH_API}/graphql").mock(return_value=github_identities(sso=False))
    steps = GitHub(GH_ORG, "t").plan(DANA)
    assert isinstance(steps[0], Problem)
    assert "SAML SSO is not enabled" in steps[0].description


@respx.mock
def test_github_loose_or_duplicate_matches_are_not_touched():
    respx.post(f"{GH_API}/graphql").mock(return_value=github_identities(identity("dana.other@example.com")))
    assert isinstance(GitHub(GH_ORG, "t").plan(DANA)[0], Problem)

    respx.post(f"{GH_API}/graphql").mock(
        return_value=github_identities(identity("dana@example.com", "a"), identity("dana@example.com", "b"))
    )
    assert isinstance(GitHub(GH_ORG, "t").plan(DANA)[0], Problem)


@respx.mock
def test_github_no_identity_unlinked_identity_and_non_member_need_nothing():
    route = respx.post(f"{GH_API}/graphql")
    route.mock(return_value=github_identities())
    assert descriptions(GitHub(GH_ORG, "t").plan(DANA)) == [
        ("No GitHub account linked to this email through SSO", False)
    ]

    route.mock(return_value=github_identities(identity("dana@example.com", login=None)))
    assert not GitHub(GH_ORG, "t").plan(DANA)[0].is_action

    route.mock(return_value=github_identities(identity("dana@example.com")))
    respx.get(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(return_value=httpx.Response(404))
    assert descriptions(GitHub(GH_ORG, "t").plan(DANA)) == [("dana-gh is not a member of acme", False)]


@respx.mock
def test_github_graphql_errors_and_unknown_org_raise():
    respx.post(f"{GH_API}/graphql").mock(
        return_value=httpx.Response(200, json={"errors": [{"message": "Resource not accessible"}]})
    )
    with pytest.raises(OffboardError, match="Resource not accessible"):
        GitHub(GH_ORG, "t").plan(DANA)

    respx.post(f"{GH_API}/graphql").mock(
        return_value=httpx.Response(200, json={"data": {"organization": None}})
    )
    with pytest.raises(OffboardError, match="not found"):
        GitHub(GH_ORG, "t").plan(DANA)


@respx.mock
def test_github_failed_removal_raises():
    respx.post(f"{GH_API}/graphql").mock(return_value=github_identities(identity("dana@example.com")))
    respx.get(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(
        return_value=httpx.Response(200, json={"role": "member"})
    )
    respx.delete(f"{GH_API}/orgs/acme/memberships/dana-gh").mock(return_value=httpx.Response(403))
    step = GitHub(GH_ORG, "t").plan(DANA)[0]
    with pytest.raises(OffboardError, match="HTTP 403"):
        step.run()
