"""
secrets_manager.py — #15: secrets management.

WHAT WAS THERE BEFORE
Every credential (ANTHROPIC_API_KEY, OPENROUTER_API_KEY, the Postgres
DSN) was read directly via os.environ[...] / os.environ.get(...)
wherever it was needed. That works, and plain env vars are a completely
legitimate way to inject secrets into a container -- this module does
NOT change that as the primary mechanism. What was missing: no single
place secret resolution went through, so there was no consistent way to
(a) source a secret from a mounted file instead of an env var, which is
how Docker/Kubernetes/most cloud secret managers actually deliver
secrets (a file under /run/secrets/... or similar, not an env var, is
the recommended pattern specifically because env vars leak into child
processes, crash dumps, and `docker inspect` in ways mounted files
don't), or (b) redact a secret value out of a log line if one
accidentally got interpolated into a format string somewhere.

WHAT THIS MODULE ADDS
get_secret(name) checks, in order:
  1. <NAME>_FILE env var -- if set, reads the secret from that file path
     (the Docker/K8s secrets-mount convention: e.g. ANTHROPIC_API_KEY_FILE
     pointing at /run/secrets/anthropic_api_key)
  2. <NAME> env var directly -- the existing behavior, unchanged
  3. the provided default (or None)
This is purely additive: every deployment that already sets
ANTHROPIC_API_KEY as a plain env var keeps working with zero changes.
A deployment that wants file-based secrets sets ANTHROPIC_API_KEY_FILE
instead, with no code change on either side.

redact() masks a secret value for safe inclusion in a log line or error
message -- used nowhere sensitive currently logs a secret, but exists so
any code added later that might (e.g. a debug log of request headers)
has an obvious, easy-to-reach-for safe option.

NOT IN SCOPE, STATED HONESTLY
No integration with a specific cloud secrets manager (AWS Secrets
Manager, GCP Secret Manager, Vault) -- those all have different auth
models and SDKs, and picking one would be a real architectural
commitment this task doesn't call for. The file-based convention above
is what every one of them recommends layering ON TOP of anyway (most
provide a sidecar/CSI driver that mounts secrets as files), so this
module is compatible with all of them without depending on any of them.
"""
from __future__ import annotations

import os


def get_secret(name: str, default: str | None = None) -> str | None:
    """Resolves a named secret. Resolution order:
      1. <NAME>_FILE env var (mounted-secret file — see module docstring)
      2. <NAME> env var directly (the original, unchanged behavior)
      3. a configured cloud secrets backend (see resolve_from_cloud_backend
         below) — only consulted if DOCTASK_SECRETS_BACKEND is set, so a
         deployment that never sets it pays zero cost (no SDK import, no
         network call) for this step
      4. the provided default (or None)
    """
    file_path = os.environ.get(f"{name}_FILE")
    if file_path:
        try:
            with open(file_path, "r") as f:
                return f.read().strip()
        except OSError as e:
            raise RuntimeError(f"{name}_FILE was set to '{file_path}' but could not be read: {e}") from e
    env_value = os.environ.get(name)
    if env_value is not None:
        return env_value
    if os.environ.get("DOCTASK_SECRETS_BACKEND"):
        cloud_value = resolve_from_cloud_backend(name)
        if cloud_value is not None:
            return cloud_value
    return default


def require_secret(name: str) -> str:
    """Same resolution as get_secret, but raises a clear error instead
    of returning None -- for the handful of call sites (the real
    Anthropic API call, specifically) that previously did a bare
    os.environ[name] and got Python's generic KeyError on a typo'd or
    missing var name."""
    value = get_secret(name)
    if not value:
        raise RuntimeError(
            f"required secret '{name}' is not set -- set the {name} environment variable "
            f"directly, or {name}_FILE pointing at a file containing it"
        )
    return value


def redact(value: str | None, keep_suffix: int = 4) -> str:
    """Masks a secret for safe logging: 'sk-ant-.......a1b2'. Never
    raises on None/short input -- always returns something safe to
    print rather than the caller having to guard first."""
    if not value:
        return "(not set)"
    if len(value) <= keep_suffix:
        return "*" * len(value)
    return "*" * (len(value) - keep_suffix) + value[-keep_suffix:]


# ---- Cloud secrets-manager backends (#15, follow-up) ------------------
#
# The original version of this module deliberately stopped at file-based
# resolution and stated no-SDK-integration as an intentional cut. This
# closes that gap for the two most common backends -- AWS Secrets
# Manager and GCP Secret Manager -- without making either SDK a hard
# dependency: boto3/google-cloud-secret-manager are imported lazily,
# inside the function that needs them, and only when
# DOCTASK_SECRETS_BACKEND is actually set to request one. A deployment
# that never sets that env var never imports either SDK and never makes
# a network call for secret resolution -- get_secret()'s existing
# file/env-var path is completely unaffected.
#
# Configuration:
#   DOCTASK_SECRETS_BACKEND=aws
#     DOCTASK_AWS_SECRET_ID   -- the Secrets Manager secret name/ARN.
#                                Its value must be a JSON object mapping
#                                secret NAME -> value (e.g.
#                                {"ANTHROPIC_API_KEY": "sk-...", ...}) --
#                                one Secrets Manager secret backing every
#                                name this module resolves, rather than
#                                one AWS secret per credential, which
#                                keeps the AWS-side setup to a single
#                                resource.
#     AWS_REGION / AWS_DEFAULT_REGION -- standard boto3 region resolution
#
#   DOCTASK_SECRETS_BACKEND=gcp
#     DOCTASK_GCP_PROJECT_ID  -- the GCP project holding the secrets
#     Each secret NAME is looked up as its own Secret Manager secret
#     (GCP's model is one secret per name, unlike AWS's one-JSON-blob
#     convenience above) at version "latest".
#
# Both paths cache their result in-process for the life of the run (see
# _cloud_secret_cache below) so a secret consulted from multiple call
# sites (e.g. ANTHROPIC_API_KEY read by both llm_client.py and
# copilot.py) doesn't make a redundant network round-trip per read.

_cloud_secret_cache: dict[str, str | None] = {}


def resolve_from_cloud_backend(name: str) -> str | None:
    """Dispatches to the configured backend. Returns None (not an
    exception) on any failure to reach the backend or find the secret --
    a cloud lookup miss falls through to get_secret()'s own default,
    exactly like a missing env var would, rather than crashing a
    request over an infrastructure hiccup in a best-effort fallback
    tier. The one exception: an unrecognized DOCTASK_SECRETS_BACKEND
    value raises immediately -- a typo'd backend name is a config bug
    that should fail loudly at startup, not be silently swallowed into
    'secret not found'."""
    if name in _cloud_secret_cache:
        return _cloud_secret_cache[name]

    backend = os.environ.get("DOCTASK_SECRETS_BACKEND", "").lower()
    if backend == "aws":
        value = _resolve_from_aws(name)
    elif backend == "gcp":
        value = _resolve_from_gcp(name)
    else:
        raise RuntimeError(
            f"DOCTASK_SECRETS_BACKEND='{backend}' is not a recognized backend -- must be 'aws' or 'gcp'"
        )
    _cloud_secret_cache[name] = value
    return value


def _resolve_from_aws(name: str) -> str | None:
    secret_id = os.environ.get("DOCTASK_AWS_SECRET_ID")
    if not secret_id:
        return None
    try:
        import boto3
        import json as _json
    except ImportError:
        return None  # boto3 not installed -- fall through, same as a cloud miss
    try:
        client = boto3.client("secretsmanager")
        response = client.get_secret_value(SecretId=secret_id)
        payload = _json.loads(response["SecretString"])
        return payload.get(name)
    except Exception:  # noqa: BLE001 -- any AWS/network/parse failure is a soft miss, not a crash
        return None


def _resolve_from_gcp(name: str) -> str | None:
    project_id = os.environ.get("DOCTASK_GCP_PROJECT_ID")
    if not project_id:
        return None
    try:
        from google.cloud import secretmanager
    except ImportError:
        return None  # google-cloud-secret-manager not installed -- fall through
    try:
        client = secretmanager.SecretManagerServiceClient()
        secret_path = f"projects/{project_id}/secrets/{name}/versions/latest"
        response = client.access_secret_version(request={"name": secret_path})
        return response.payload.data.decode("utf-8").strip()
    except Exception:  # noqa: BLE001 -- any GCP/network/permission failure is a soft miss
        return None
