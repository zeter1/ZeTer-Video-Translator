"""Experimental H1 route eligibility only; no provider calls or production wiring.

Inventory is a trusted snapshot, not evidence that a model is really installed.
Ranks are caller-supplied ordinal evidence for this pair/domain (lower is better),
not confidence percentages. Unknown/unaccepted candidates have no rank.
"""
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class InventoryEntry:
    id: str
    kind: str
    pairs: frozenset[tuple[str, str]]
    installed: bool
    verified: bool
    ready: bool
    ram_mib: int
    vram_mib: int


@dataclass(frozen=True)
class RoutePolicy:
    allow_online: bool
    allowed_online: frozenset[str]  # intersection of allowlist and current consent
    free_ram_mib: int
    free_vram_mib: int


def _nonnegative(value):
    return type(value) is int and value >= 0


def _valid_pair(pair):
    return (isinstance(pair, tuple) and len(pair) == 2
            and all(isinstance(s, str) and s.strip() for s in pair))


def rank_routes(inventory, pair, policy, evidence_ranks):
    """Return eligible provider IDs, best first; call again on changed snapshots.

    This is not a network authorization token: actual execution must recheck
    current consent and budget immediately before each external request.
    No probes, model installations, retries or translations occur here.
    """
    if (not isinstance(policy, RoutePolicy) or type(policy.allow_online) is not bool
            or not isinstance(policy.allowed_online, frozenset)
            or not all(isinstance(s, str) and s.strip() for s in policy.allowed_online)
            or not _nonnegative(policy.free_ram_mib)
            or not _nonnegative(policy.free_vram_mib) or not _valid_pair(pair)
            or not isinstance(evidence_ranks, Mapping)
            or not all(isinstance(k, str) and k.strip() and _nonnegative(v)
                       for k, v in evidence_ranks.items())):
        raise ValueError('Invalid policy or evidence')
    seen = set()
    eligible = []
    for entry in inventory:
        if (not isinstance(entry, InventoryEntry) or not isinstance(entry.id, str)
                or not entry.id.strip() or entry.id in seen
                or entry.kind not in ('local', 'online')
                or not isinstance(entry.pairs, frozenset)
                or not all(_valid_pair(p) for p in entry.pairs)
                or not all(type(v) is bool for v in (entry.installed, entry.verified, entry.ready))
                or not _nonnegative(entry.ram_mib) or not _nonnegative(entry.vram_mib)):
            raise ValueError('Invalid or duplicate inventory entry')
        seen.add(entry.id)
        if (not entry.ready or pair not in entry.pairs or entry.id not in evidence_ranks
                or entry.ram_mib > policy.free_ram_mib or entry.vram_mib > policy.free_vram_mib):
            continue
        if entry.kind == 'local':
            if not (entry.installed and entry.verified):
                continue
        elif not (policy.allow_online and entry.id in policy.allowed_online):
            continue
        eligible.append((evidence_ranks[entry.id], entry.kind != 'local',
                         entry.vram_mib, entry.ram_mib, entry.id))
    return tuple(item[-1] for item in sorted(eligible))
