"""Turn environment variables into system clients, and refuse half-finished configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping

from .systems.atlassian import Atlassian
from .systems.google import GoogleWorkspace
from .systems.okta import Okta
from .systems.slack import Slack

# Order matters: identity provider first, so SSO access to every app ends immediately.
SYSTEM_KEYS = ["okta", "google", "slack", "atlassian"]

REQUIRED = {
    "okta": ["OKTA_ORG_URL", "OKTA_API_TOKEN"],
    "google": ["GOOGLE_CREDENTIALS_FILE", "GOOGLE_ADMIN_EMAIL"],
    "slack": ["SLACK_SCIM_TOKEN"],
    "atlassian": ["ATLASSIAN_ORG_ID", "ATLASSIAN_API_KEY"],
}
SECRETS = ["OKTA_API_TOKEN", "SLACK_SCIM_TOKEN", "ATLASSIAN_API_KEY"]


class ConfigError(ValueError):
    pass


def status(key: str, env: Mapping[str, str] = os.environ) -> str:
    """'ready', 'missing' (nothing set) or 'partial' (some variables set, some not)."""
    present = [var for var in REQUIRED[key] if env.get(var, "").strip()]
    if len(present) == len(REQUIRED[key]):
        return "ready"
    return "partial" if present else "missing"


def missing_vars(key: str, env: Mapping[str, str] = os.environ) -> list[str]:
    return [var for var in REQUIRED[key] if not env.get(var, "").strip()]


def secret_values(env: Mapping[str, str] = os.environ) -> list[str]:
    return [env[name].strip() for name in SECRETS if env.get(name, "").strip()]


def clean(env: Mapping[str, str], name: str) -> str:
    """Strip stray spaces and line endings, then refuse anything that still isn't a clean value.

    A token ending in a Windows line ending (\\r) would otherwise end up inside an error
    message, and from there in the terminal and the audit log.
    """
    value = env[name].strip()
    if any(ch.isspace() or not ch.isprintable() for ch in value):
        raise ConfigError(f"{name} contains spaces or control characters (check the .env line endings)")
    return value


def build_systems(selected: list[str], env: Mapping[str, str] = os.environ) -> list:
    builders = {
        "okta": lambda: Okta(https(clean(env, "OKTA_ORG_URL")), clean(env, "OKTA_API_TOKEN")),
        "google": lambda: GoogleWorkspace.from_service_account(
            env["GOOGLE_CREDENTIALS_FILE"].strip(), clean(env, "GOOGLE_ADMIN_EMAIL")
        ),
        "slack": lambda: Slack(clean(env, "SLACK_SCIM_TOKEN")),
        "atlassian": lambda: Atlassian(clean(env, "ATLASSIAN_ORG_ID"), clean(env, "ATLASSIAN_API_KEY")),
    }
    return [builders[key]() for key in SYSTEM_KEYS if key in selected]


def https(url: str) -> str:
    if not url.startswith("https://"):
        raise ConfigError("OKTA_ORG_URL must start with https://")
    return url
