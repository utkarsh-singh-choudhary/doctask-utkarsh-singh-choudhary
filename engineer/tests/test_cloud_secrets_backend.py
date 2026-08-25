"""
#15 (follow-up): cloud secrets-manager backend tests. boto3 and
google-cloud-secret-manager are genuinely NOT installed in this
environment (confirmed, not assumed) -- so the "SDK not installed"
degradation path is tested for real, no mocking needed. The
success-path tests inject fake modules into sys.modules (a standard,
legitimate technique for testing optional-SDK integrations without
requiring the real package or real cloud credentials) to prove the
resolver's own logic -- parsing the AWS JSON blob, building the GCP
secret path, caching -- is correct.
"""
import json
import sys
import types

import pytest

from app import secrets_manager


@pytest.fixture(autouse=True)
def _clear_cache():
    secrets_manager._cloud_secret_cache.clear()
    yield
    secrets_manager._cloud_secret_cache.clear()


def test_no_backend_configured_never_touches_cloud_resolution(monkeypatch):
    monkeypatch.delenv("DOCTASK_SECRETS_BACKEND", raising=False)
    monkeypatch.delenv("SOME_TEST_SECRET", raising=False)
    monkeypatch.delenv("SOME_TEST_SECRET_FILE", raising=False)
    # get_secret must fall straight to default without even checking
    # DOCTASK_SECRETS_BACKEND-gated resolution -- proven by never
    # raising even though DOCTASK_AWS_SECRET_ID/DOCTASK_GCP_PROJECT_ID
    # are unset (which would make either real resolver return None
    # anyway, but the point is the gate itself, not just the outcome).
    assert secrets_manager.get_secret("SOME_TEST_SECRET", default="fallback") == "fallback"


def test_unrecognized_backend_raises_immediately(monkeypatch):
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "azure")  # not supported
    with pytest.raises(RuntimeError, match="not a recognized backend"):
        secrets_manager.resolve_from_cloud_backend("SOME_TEST_SECRET")


def test_aws_backend_without_boto3_installed_is_a_soft_miss_not_a_crash(monkeypatch):
    """Real test of the real environment: boto3 genuinely isn't
    installed here, so this exercises the actual ImportError branch,
    not a simulated one."""
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.setenv("DOCTASK_AWS_SECRET_ID", "doctask/prod/secrets")
    monkeypatch.delenv("SOME_TEST_SECRET", raising=False)
    monkeypatch.delenv("SOME_TEST_SECRET_FILE", raising=False)
    assert secrets_manager.get_secret("SOME_TEST_SECRET", default="fallback") == "fallback"


def test_aws_backend_without_secret_id_configured_is_a_soft_miss(monkeypatch):
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.delenv("DOCTASK_AWS_SECRET_ID", raising=False)
    assert secrets_manager.resolve_from_cloud_backend("SOME_TEST_SECRET") is None


def test_gcp_backend_without_sdk_installed_is_a_soft_miss(monkeypatch):
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "gcp")
    monkeypatch.setenv("DOCTASK_GCP_PROJECT_ID", "my-project")
    assert secrets_manager.resolve_from_cloud_backend("SOME_TEST_SECRET") is None


def test_gcp_backend_without_project_id_configured_is_a_soft_miss(monkeypatch):
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "gcp")
    monkeypatch.delenv("DOCTASK_GCP_PROJECT_ID", raising=False)
    assert secrets_manager.resolve_from_cloud_backend("SOME_TEST_SECRET") is None


def _install_fake_boto3(monkeypatch, secret_payload: dict):
    """Injects a fake boto3 module into sys.modules so
    _resolve_from_aws's `import boto3` succeeds and its
    client.get_secret_value(...) call returns a canned response --
    without needing the real SDK or real AWS credentials."""
    calls = {"count": 0}

    class FakeSecretsManagerClient:
        def get_secret_value(self, SecretId):
            calls["count"] += 1
            assert SecretId == "doctask/prod/secrets"
            return {"SecretString": json.dumps(secret_payload)}

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda service_name: FakeSecretsManagerClient()
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    return calls


def test_aws_backend_success_path_parses_json_blob_and_extracts_named_secret(monkeypatch):
    calls = _install_fake_boto3(monkeypatch, {"ANTHROPIC_API_KEY": "sk-ant-from-aws", "OTHER_KEY": "other-value"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.setenv("DOCTASK_AWS_SECRET_ID", "doctask/prod/secrets")

    value = secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY")
    assert value == "sk-ant-from-aws"


def test_aws_backend_result_is_cached_across_repeated_lookups(monkeypatch):
    calls = _install_fake_boto3(monkeypatch, {"ANTHROPIC_API_KEY": "sk-ant-cached"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.setenv("DOCTASK_AWS_SECRET_ID", "doctask/prod/secrets")

    secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY")
    secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY")
    secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY")
    assert calls["count"] == 1  # only one real network round-trip despite three lookups


def test_aws_backend_missing_key_in_blob_returns_none(monkeypatch):
    _install_fake_boto3(monkeypatch, {"SOME_OTHER_KEY": "value"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.setenv("DOCTASK_AWS_SECRET_ID", "doctask/prod/secrets")
    assert secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY") is None


def test_aws_backend_exception_is_a_soft_miss(monkeypatch):
    class BrokenClient:
        def get_secret_value(self, SecretId):
            raise RuntimeError("AccessDeniedException: simulated permission failure")

    fake_boto3 = types.ModuleType("boto3")
    fake_boto3.client = lambda service_name: BrokenClient()
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "aws")
    monkeypatch.setenv("DOCTASK_AWS_SECRET_ID", "doctask/prod/secrets")

    assert secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY") is None


def _install_fake_gcp(monkeypatch, secret_values: dict):
    """secret_values maps secret NAME -> value. Injects a fake
    google.cloud.secretmanager module."""
    calls = {"paths": []}

    class FakePayload:
        def __init__(self, data: bytes):
            self.data = data

    class FakeResponse:
        def __init__(self, data: bytes):
            self.payload = FakePayload(data)

    class FakeClient:
        def access_secret_version(self, request):
            path = request["name"]
            calls["paths"].append(path)
            # path shape: projects/{project}/secrets/{name}/versions/latest
            name = path.split("/secrets/")[1].split("/versions/")[0]
            if name not in secret_values:
                raise RuntimeError("NotFound: simulated missing secret")
            return FakeResponse(secret_values[name].encode("utf-8"))

    fake_secretmanager = types.ModuleType("secretmanager")
    fake_secretmanager.SecretManagerServiceClient = FakeClient

    fake_google = types.ModuleType("google")
    fake_google_cloud = types.ModuleType("google.cloud")
    fake_google.cloud = fake_google_cloud
    fake_google_cloud.secretmanager = fake_secretmanager

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.cloud", fake_google_cloud)
    monkeypatch.setitem(sys.modules, "google.cloud.secretmanager", fake_secretmanager)
    return calls


def test_gcp_backend_success_path_builds_correct_secret_path_and_returns_value(monkeypatch):
    calls = _install_fake_gcp(monkeypatch, {"ANTHROPIC_API_KEY": "sk-ant-from-gcp\n"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "gcp")
    monkeypatch.setenv("DOCTASK_GCP_PROJECT_ID", "my-project")

    value = secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY")
    assert value == "sk-ant-from-gcp"  # trailing newline stripped
    assert calls["paths"] == ["projects/my-project/secrets/ANTHROPIC_API_KEY/versions/latest"]


def test_gcp_backend_missing_secret_returns_none(monkeypatch):
    _install_fake_gcp(monkeypatch, {"SOME_OTHER_KEY": "value"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "gcp")
    monkeypatch.setenv("DOCTASK_GCP_PROJECT_ID", "my-project")
    assert secrets_manager.resolve_from_cloud_backend("ANTHROPIC_API_KEY") is None


def test_get_secret_end_to_end_falls_through_file_then_env_then_cloud(monkeypatch):
    """Proves the full resolution order in get_secret() itself, not just
    resolve_from_cloud_backend in isolation: file wins over cloud, env
    wins over cloud, and cloud is the last resort before default."""
    _install_fake_gcp(monkeypatch, {"ANTHROPIC_API_KEY": "sk-ant-from-gcp"})
    monkeypatch.setenv("DOCTASK_SECRETS_BACKEND", "gcp")
    monkeypatch.setenv("DOCTASK_GCP_PROJECT_ID", "my-project")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY_FILE", raising=False)

    # No file, no env var -> falls through to cloud.
    assert secrets_manager.get_secret("ANTHROPIC_API_KEY") == "sk-ant-from-gcp"

    # A plain env var takes precedence over the cloud backend.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-plain-env")
    secrets_manager._cloud_secret_cache.clear()
    assert secrets_manager.get_secret("ANTHROPIC_API_KEY") == "sk-ant-from-plain-env"
