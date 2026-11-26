"""Google Workspace: sign out everywhere, suspend, and hand Drive files to the manager."""

from __future__ import annotations

from googleapiclient.errors import HttpError

from ..steps import Person, Problem, Step

SCOPES = [
    "https://www.googleapis.com/auth/admin.directory.user",
    "https://www.googleapis.com/auth/admin.directory.user.security",  # needed by users.signOut
    "https://www.googleapis.com/auth/admin.datatransfer",
]
DRIVE_APP_NAME = "Drive and Docs"


class GoogleWorkspace:
    name = "Google Workspace"

    def __init__(self, directory, transfer):
        self._dir = directory  # Admin SDK Directory API
        self._transfer = transfer  # Admin SDK Data Transfer API

    @classmethod
    def from_service_account(cls, credentials_file: str, admin_email: str) -> GoogleWorkspace:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            credentials_file, scopes=SCOPES, subject=admin_email
        )
        return cls(
            build("admin", "directory_v1", credentials=creds, cache_discovery=False),
            build("admin", "datatransfer_v1", credentials=creds, cache_discovery=False),
        )

    def plan(self, person: Person) -> list[Step]:
        user = self._get_user(person.email)
        if user is None:
            return [Step(self.name, "No Google account with this email")]

        steps = [
            Step(
                self.name,
                "Sign out of all devices and browsers",
                lambda: self._dir.users().signOut(userKey=person.email).execute(),
            )
        ]
        if user.get("suspended"):
            steps.append(Step(self.name, "Already suspended"))
        else:
            steps.append(
                Step(
                    self.name,
                    "Suspend account (mail and files are kept)",
                    lambda: (
                        self._dir.users().update(userKey=person.email, body={"suspended": True}).execute()
                    ),
                )
            )

        if not person.transfer_to:
            steps.append(Step(self.name, "No --transfer-to given: Drive files stay with the account"))
            return steps
        new_owner = self._get_user(person.transfer_to)
        if new_owner is None:
            # A typo in the manager's address must not look like success.
            steps.append(Problem(self.name, f"Cannot transfer files: {person.transfer_to} not found"))
            return steps
        drive_app = self._drive_app_id()
        if self._transfer_exists(user["id"], drive_app):
            steps.append(Step(self.name, "Drive transfer already requested"))
            return steps
        steps.append(
            Step(
                self.name,
                f"Transfer Drive files to {person.transfer_to}",
                lambda: self._transfer_drive(user["id"], new_owner["id"], drive_app),
            )
        )
        return steps

    def _get_user(self, email: str) -> dict | None:
        try:
            return self._dir.users().get(userKey=email, fields="id,primaryEmail,suspended").execute()
        except HttpError as exc:
            if exc.status_code == 404:
                return None
            raise

    def _drive_app_id(self) -> str:
        apps = self._transfer.applications().list().execute().get("applications", [])
        drive = next((a for a in apps if a.get("name") == DRIVE_APP_NAME), None)
        if drive is None:
            raise RuntimeError("Drive was not found in the Data Transfer applications list")
        return str(drive["id"])

    def _transfer_exists(self, old_owner_id: str, drive_app_id: str) -> bool:
        """So a re-run doesn't submit the same Drive transfer twice."""
        response = self._transfer.transfers().list(oldOwnerUserId=old_owner_id).execute()
        return any(
            str(app.get("applicationId")) == drive_app_id
            for transfer in response.get("dataTransfers", [])
            for app in transfer.get("applicationDataTransfers", [])
        )

    def _transfer_drive(self, old_owner_id: str, new_owner_id: str, drive_app_id: str) -> dict:
        body = {
            "oldOwnerUserId": old_owner_id,
            "newOwnerUserId": new_owner_id,
            "applicationDataTransfers": [
                {
                    "applicationId": drive_app_id,
                    # Transfer both private files and files shared with others.
                    "applicationTransferParams": [{"key": "PRIVACY_LEVEL", "value": ["PRIVATE", "SHARED"]}],
                }
            ],
        }
        return self._transfer.transfers().insert(body=body).execute()
