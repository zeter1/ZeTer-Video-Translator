"""Immutable consent declarations for the future production Auto boundary.

No legacy setting is a grant. Scopes are runtime identities, not labels or
persisted permissions. The trusted caller supplies the current snapshot and
independently approved provider allowlist at each preflight. This module does
not dispatch requests, install models, or linearize I/O against revocation.
Use the existing Auto dispatch/result guard for that boundary; this declaration
alone must never be treated as an authorization to perform a later send.
"""
from dataclasses import dataclass
import re


_DATA = frozenset({"target_text", "neighbor_context", "glossary", "history", "entity_metadata"})
_ONLINE_OPERATIONS = frozenset({"construct", "probe", "translate", "repair"})
_MODEL_OPERATIONS = frozenset({"install", "repair"})


def _identifier(value):
    return type(value) is str and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,127}", value) is not None


def _valid_online(provider, operation, data):
    return (_identifier(provider) and type(operation) is str
            and operation in _ONLINE_OPERATIONS and type(data) is frozenset
            and all(type(item) is str for item in data) and data <= _DATA
            and (not data if operation in ("construct", "probe")
                 else "target_text" in data))


def _valid_model(model_id, operation):
    return (_identifier(model_id) and type(operation) is str
            and operation in _MODEL_OPERATIONS)


@dataclass(frozen=True, eq=False)
class ConsentScope:
    kind: str
    label: str

    def __post_init__(self):
        if (type(self.kind) is not str or self.kind not in ("translation_job", "model_action")
                or type(self.label) is not str or not self.label.strip() or len(self.label) > 256):
            raise ValueError("Invalid consent scope")


@dataclass(frozen=True)
class OnlineGrant:
    provider: str
    operation: str
    data: frozenset[str]

    def __post_init__(self):
        if not _valid_online(self.provider, self.operation, self.data):
            raise ValueError("Invalid online grant")


@dataclass(frozen=True)
class ModelGrant:
    model_id: str
    operation: str

    def __post_init__(self):
        if not _valid_model(self.model_id, self.operation):
            raise ValueError("Invalid model action grant")


@dataclass(frozen=True)
class ConsentSnapshot:
    scope: ConsentScope
    online_grants: frozenset[OnlineGrant] = frozenset()
    model_grants: frozenset[ModelGrant] = frozenset()

    def __post_init__(self):
        if (type(self.scope) is not ConsentScope
                or type(self.online_grants) is not frozenset
                or not all(type(grant) is OnlineGrant for grant in self.online_grants)
                or type(self.model_grants) is not frozenset
                or not all(type(grant) is ModelGrant for grant in self.model_grants)
                or (self.scope.kind == "translation_job" and self.model_grants)
                or (self.scope.kind == "model_action" and self.online_grants)):
            raise ValueError("Invalid or mixed consent snapshot")


def online_allowed(current, scope, provider, operation, data, approved_providers):
    """Pure fail-closed preflight; never a durable authorization or I/O lock."""
    if (type(current) is not ConsentSnapshot or type(scope) is not ConsentScope
            or current.scope is not scope or scope.kind != "translation_job"
            or not _valid_online(provider, operation, data)
            or type(approved_providers) is not frozenset
            or not all(_identifier(item) for item in approved_providers)
            or provider not in approved_providers):
        return False
    return any(grant.provider == provider and grant.operation == operation
               and data <= grant.data for grant in current.online_grants)


def model_action_allowed(current, scope, model_id, operation):
    """Explicit model action only; no translation, probe or auto-maintenance grant."""
    if (type(current) is not ConsentSnapshot or type(scope) is not ConsentScope
            or current.scope is not scope or scope.kind != "model_action"
            or not _valid_model(model_id, operation)):
        return False
    return ModelGrant(model_id, operation) in current.model_grants
