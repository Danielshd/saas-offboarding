import json

import pytest

from offboard.cli import main
from offboard.config import build_systems, status
from offboard.runner import AuditLog, build_plan, execute
from offboard.steps import Person, Step, check_email

DANA = Person("dana@example.com")


class FakeSystem:
    """Records which actions ran; can be told to fail planning or one action."""

    def __init__(self, name, actions=("Do thing",), fail_action=None, fail_plan=False, info=None):
        self.name = name
        self.actions = actions
        self.fail_action = fail_action
        self.fail_plan = fail_plan
        self.info = info
        self.ran: list[str] = []

    def plan(self, person):
        if self.fail_plan:
            raise RuntimeError("API unreachable")
        steps = [Step(self.name, a, self._runner(a)) for a in self.actions]
        if self.info:
            steps.append(Step(self.name, self.info))
        return steps

    def _runner(self, description):
        def run():
            if description == self.fail_action:
                raise RuntimeError("HTTP 500")
            self.ran.append(description)

        return run


def test_check_email_rejects_paths_and_filters():
    assert check_email(" dana@example.com ") == "dana@example.com"
    for bad in ("../admin", 'dana@example.com" or "1', "dana"):
        with pytest.raises(ValueError):
            check_email(bad)


def test_one_unreadable_system_does_not_block_the_others():
    okta, slack = FakeSystem("Okta", fail_plan=True), FakeSystem("Slack")
    plan = build_plan(DANA, [okta, slack])
    assert [(s.system, s.is_action) for s in plan] == [("Okta", False), ("Slack", True)]
    assert "API unreachable" in plan[0].description


def test_execute_continues_after_a_failure_and_audits_everything(tmp_path):
    okta = FakeSystem("Okta", actions=("Revoke", "Suspend"), fail_action="Revoke")
    slack = FakeSystem("Slack", actions=("Deactivate",), info="note")
    audit = AuditLog(tmp_path, DANA)
    results = execute(DANA, build_plan(DANA, [okta, slack]), audit)

    assert [r.status for r in results] == ["failed", "done", "done", "info"]
    assert okta.ran == ["Suspend"] and slack.ran == ["Deactivate"]
    lines = [json.loads(line) for line in audit.path.read_text().splitlines()]
    assert lines[0]["status"] == "failed" and lines[0]["error"] == "HTTP 500"
    assert {line["person"] for line in lines} == {"dana@example.com"}


def run(argv, systems, answer=""):
    return main(argv, systems=systems, ask=lambda _prompt: answer)


def test_dry_run_changes_nothing(capsys):
    okta = FakeSystem("Okta")
    assert run(["dana@example.com"], [okta]) == 0
    assert okta.ran == []
    assert "DRY RUN: 1 action(s) planned" in capsys.readouterr().out


def test_execute_needs_the_typed_email(tmp_path, capsys):
    okta = FakeSystem("Okta")
    assert run(["dana@example.com", "--execute", "--audit-dir", str(tmp_path)], [okta], answer="yes") == 2
    assert okta.ran == []
    assert "Nothing was changed" in capsys.readouterr().out


def test_execute_with_confirmation(tmp_path, capsys):
    okta, slack = FakeSystem("Okta"), FakeSystem("Slack")
    argv = ["dana@example.com", "--execute", "--audit-dir", str(tmp_path)]
    assert run(argv, [okta, slack], answer="DANA@example.com") == 0
    assert okta.ran == ["Do thing"] and slack.ran == ["Do thing"]
    assert "2 of 2 steps OK" in capsys.readouterr().out


def test_confirm_flag_for_automation_and_failure_exit_code(tmp_path):
    okta = FakeSystem("Okta", fail_action="Do thing")
    argv = ["dana@example.com", "--execute", "--confirm", "dana@example.com", "--audit-dir", str(tmp_path)]
    assert run(argv, [okta]) == 1


def test_nothing_to_do_still_writes_the_audit_log(tmp_path, capsys):
    done = FakeSystem("Okta", actions=(), info="Already suspended")
    assert run(["dana@example.com", "--execute", "--audit-dir", str(tmp_path)], [done]) == 0
    assert "Nothing to do" in capsys.readouterr().out
    [log] = list(tmp_path.iterdir())
    assert '"status": "info"' in log.read_text()


ALL_VARS = [
    "OKTA_ORG_URL",
    "OKTA_API_TOKEN",
    "GOOGLE_CREDENTIALS_FILE",
    "GOOGLE_ADMIN_EMAIL",
    "SLACK_SCIM_TOKEN",
    "ATLASSIAN_ORG_ID",
    "ATLASSIAN_API_KEY",
    "GITHUB_ORG",
    "GITHUB_TOKEN",
]


@pytest.fixture
def clean_env(monkeypatch):
    for var in ALL_VARS:
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_nothing_configured_is_an_error_not_success(clean_env, capsys):
    assert main(["dana@example.com", "--execute", "--confirm", "dana@example.com"]) == 2
    assert "no system is configured" in capsys.readouterr().err


def test_requested_system_must_be_configured(clean_env, capsys):
    clean_env.setenv("SLACK_SCIM_TOKEN", "xoxp-test-token")
    assert main(["dana@example.com", "--only", "okta,slack"]) == 2
    assert "okta was requested with --only" in capsys.readouterr().err


def test_partly_configured_system_is_an_error(clean_env, capsys):
    clean_env.setenv("OKTA_ORG_URL", "https://acme.okta.com")
    assert main(["dana@example.com"]) == 2
    assert "missing OKTA_API_TOKEN" in capsys.readouterr().err


def test_empty_only_is_a_usage_error():
    with pytest.raises(SystemExit):
        main(["dana@example.com", "--only", ""])


def test_tokens_are_redacted_from_output_and_audit_log(clean_env, tmp_path, capsys):
    clean_env.setenv("OKTA_API_TOKEN", "00SECRETOKTATOKEN")

    class Leaky:
        name = "Okta"

        def plan(self, person):
            def run():
                raise RuntimeError("Illegal header value b'SSWS 00SECRETOKTATOKEN'")

            return [Step(self.name, "Suspend", run)]

    argv = ["dana@example.com", "--execute", "--confirm", "dana@example.com", "--audit-dir", str(tmp_path)]
    assert main(argv, systems=[Leaky()]) == 1
    audit = next(tmp_path.iterdir()).read_text()
    out = capsys.readouterr().out
    assert "00SECRETOKTATOKEN" not in out and "00SECRETOKTATOKEN" not in audit
    assert "SSWS ***" in audit


def test_tokens_with_windows_line_endings_are_cleaned():
    from offboard.config import ConfigError, clean

    assert clean({"T": "abc123\r\n"}, "T") == "abc123"
    with pytest.raises(ConfigError, match="control characters"):
        clean({"T": "abc 123"}, "T")


def test_unknown_system_is_a_usage_error():
    with pytest.raises(SystemExit):
        main(["dana@example.com", "--only", "okta,jira"])


def test_configured_and_build_systems():
    env = {"OKTA_ORG_URL": "https://acme.okta.com", "OKTA_API_TOKEN": "t", "SLACK_SCIM_TOKEN": "s"}
    assert [status(k, env) for k in ("okta", "google", "slack")] == ["ready", "missing", "ready"]
    assert status("atlassian", {"ATLASSIAN_ORG_ID": "o"}) == "partial"
    assert [s.name for s in build_systems(["slack", "okta"], env)] == ["Okta", "Slack"]  # fixed order
    with pytest.raises(ValueError, match="https"):
        build_systems(["okta"], {"OKTA_ORG_URL": "http://acme.okta.com", "OKTA_API_TOKEN": "t"})


def test_github_config_is_built_last_and_org_name_is_checked():
    env = {"GITHUB_ORG": "acme-corp", "GITHUB_TOKEN": "ghp_test", "SLACK_SCIM_TOKEN": "s"}
    assert [s.name for s in build_systems(["github", "slack"], env)] == ["Slack", "GitHub"]
    with pytest.raises(ValueError, match="GITHUB_ORG"):
        build_systems(["github"], {"GITHUB_ORG": "acme/../users", "GITHUB_TOKEN": "t"})


def test_dry_run_reports_unreadable_systems_with_exit_code_1():
    assert run(["dana@example.com"], [FakeSystem("Okta", fail_plan=True)]) == 1
