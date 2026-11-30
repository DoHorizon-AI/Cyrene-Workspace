"""Verify private operator workflow mounts, identity pins, and approval file integrity.

中文：验证 owner 工作流的私有挂载、身份与审批文件摘要，不执行任务或供应商调用。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
preflight = importlib.import_module("preflight")

OWNER = "11111111-1111-4111-8111-111111111111"
WORKSPACE = "22222222-2222-4222-8222-222222222222"
TENANT = "33333333-3333-4333-8333-333333333333"
PREFIX = "/run/teams-authorization/"


def _fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Create synthetic mounted files; UID/read-bit checks have separate coverage."""

    monkeypatch.setattr(preflight, "_validate_runtime_config_file", lambda *_args: None)
    projection = {
        "schemaVersion": 1,
        "workspaceId": WORKSPACE,
        "issuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
        "subjects": [OWNER],
    }
    (tmp_path / "teams-actor-subjects.json").write_text(json.dumps(projection))
    plan = {"stageAuthorization": {"contentSha256": "a" * 64}, "resources": []}
    raw = json.dumps(plan).encode()
    (tmp_path / "operator-workflow-plan.json").write_bytes(raw)
    document = {
        "schemaVersion": 1,
        "logicalTaskId": "fixture-workflow",
        "workspaceId": WORKSPACE,
        "organizationId": TENANT,
        "owner": {"issuer": projection["issuer"], "subject": OWNER, "tenantId": TENANT},
        "actorProjectionFile": PREFIX + "teams-actor-subjects.json",
        "approvedPlanFile": PREFIX + "operator-workflow-plan.json",
        "approvedPlanSha256": "a" * 64,
        "approvedPlanFileSha256": hashlib.sha256(raw).hexdigest(),
        "authTokenEnv": "CYRENE_OPERATOR_WORKFLOW_TOKEN",
        "hmacKeyEnv": "CYRENE_OPERATOR_WORKFLOW_HMAC_KEY",
    }
    (tmp_path / "operator-workflow-config.json").write_text(json.dumps(document))
    return {
        "services": {
            "navigator": {
                "environment": {
                    "CYRENE_OPERATOR_WORKFLOW_CONFIG_FILE": PREFIX
                    + "operator-workflow-config.json",
                    "CYRENE_WORKSPACE_ID": WORKSPACE,
                    "CYRENE_ORGANIZATION_ID": TENANT,
                    "TEAMS_TENANT_ID": TENANT,
                    "CYRENE_OPERATOR_WORKFLOW_SECRET_FILE_MAP": (
                        "CYRENE_OPERATOR_WORKFLOW_TOKEN=/run/secrets/operator-workflow-token,"
                        "CYRENE_OPERATOR_WORKFLOW_HMAC_KEY=/run/secrets/operator-workflow-hmac-key"
                    ),
                },
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(tmp_path),
                        "target": "/run/teams-authorization",
                        "read_only": True,
                    },
                ],
                "secrets": [
                    {"source": name}
                    for name in ("operator-workflow-token", "operator-workflow-hmac-key")
                ],
            },
            "directory-operator": {
                "environment": {"CYRENE_WORKSPACE_DIRECTORY_OPERATOR_ID": OWNER}
            },
        }
    }


def test_operator_overlay_preserves_session_and_teams_secret_loading() -> None:
    """Enabling operator transport must not discard normal task transport credentials."""

    path = Path(__file__).resolve().parents[1] / "compose.operator-workflow.yaml"
    overlay = yaml.safe_load(path.read_text())
    environment = overlay["services"]["navigator"]["environment"]
    assert "CYRENE_SECRET_FILE_MAP" not in environment
    mapping = environment["CYRENE_OPERATOR_WORKFLOW_SECRET_FILE_MAP"]
    names = {item.split("=", 1)[0] for item in mapping.split(",")}
    assert names == {
        "CYRENE_OPERATOR_WORKFLOW_TOKEN",
        "CYRENE_OPERATOR_WORKFLOW_HMAC_KEY",
    }
    assert set(overlay["services"]) == {"navigator"}


def test_disabled_operator_transport_needs_no_private_operator_files(tmp_path: Path) -> None:
    preflight._validate_operator_workflow({"services": {}}, tmp_path)


def test_operator_transport_pins_distinct_file_and_content_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _fixture(tmp_path, monkeypatch)
    preflight._validate_operator_workflow(config, tmp_path)
    plan = tmp_path / "operator-workflow-plan.json"
    plan.write_bytes(plan.read_bytes() + b" ")
    with pytest.raises(preflight.PreflightError, match="file digest"):
        preflight._validate_operator_workflow(config, tmp_path)


def test_operator_owner_projection_is_reread_before_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _fixture(tmp_path, monkeypatch)
    preflight._validate_operator_workflow(config, tmp_path)
    path = tmp_path / "teams-actor-subjects.json"
    projection = json.loads(path.read_text())
    projection["subjects"] = []
    path.write_text(json.dumps(projection))
    with pytest.raises(preflight.PreflightError, match="verified Directory owner"):
        preflight._validate_operator_workflow(config, tmp_path)


def test_operator_secrets_cannot_leak_to_another_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _fixture(tmp_path, monkeypatch)
    config["services"]["exchange"] = {"secrets": [{"source": "operator-workflow-token"}]}
    with pytest.raises(preflight.PreflightError, match="only into Navigator"):
        preflight._validate_operator_workflow(config, tmp_path)


def test_operator_transport_requires_read_only_mount_and_matching_organization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _fixture(tmp_path, monkeypatch)
    navigator = config["services"]["navigator"]
    navigator["volumes"][0]["read_only"] = False
    with pytest.raises(preflight.PreflightError, match="read-only configuration"):
        preflight._validate_operator_workflow(config, tmp_path)
    navigator["volumes"][0]["read_only"] = True
    navigator["environment"]["CYRENE_ORGANIZATION_ID"] = OWNER
    with pytest.raises(preflight.PreflightError, match="verified Directory owner"):
        preflight._validate_operator_workflow(config, tmp_path)
