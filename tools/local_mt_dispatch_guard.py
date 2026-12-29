"""Experimental job-scoped dispatch/result guard for a trusted fake adapter.

The start callback must synchronously initiate the request (not enqueue a
future send), return promptly, and never reenter this guard. Waiting/decoding
belongs outside the lock. This does not enforce that contract on real I/O.
Trusted attempt reservation may block outside the guard lock; the ticket is
revalidated before synchronous initiation. Checkpoint reads may block outside
the guard lock; the segment cannot start until restore finishes. Result writes
still execute under this fake-only lock.
No real network, timeout or provider implementation is supplied.
"""
from dataclasses import dataclass, replace
from threading import Lock


@dataclass(frozen=True)
class Stamp:
    owner: object
    generation: int
    segment: str
    revision: int


@dataclass(frozen=True)
class Ticket:
    stamp: Stamp
    provider: str | None  # None denotes a local attempt
    scope: tuple = ()


@dataclass(frozen=True)
class Draft:
    text: str
    provider: str | None
    generation: int
    status: str
    payload: object = None


class DispatchGuard:
    def __init__(self, *, persist=None):
        self._lock = Lock()
        self._persist = persist
        self._owner = object()
        self._generation = 0
        self._allowed = frozenset()
        self._revisions = {}
        self._active = {}
        self._pending = {}  # reservation in progress, not an active send
        self._restoring = set()  # checkpoint read in progress, never a send
        self._drafts = {}
        self._protected = set()
        self._identities = {}
        self._cancelled = False

    def set_allowed(self, providers, *, advance=False):
        if (not isinstance(providers, frozenset)
                or not all(isinstance(p, str) and p.strip() for p in providers)):
            raise ValueError('Expected immutable provider allowlist')
        with self._lock:
            if advance or providers != self._allowed:
                self._generation += 1
                self._allowed = providers
            return self._generation

    def consent(self):
        with self._lock:
            return self._generation, self._allowed

    def bind(self, segment, identity):
        with self._lock:
            if self._identities.setdefault(segment, identity) != identity:
                raise ValueError('Source identity changed')

    def restore(self, segment, load):
        """Read a saved result outside the lock, then revalidate before adoption.

        The pending restore prevents sends for this segment, not cancellation,
        consent changes, or a manual edit. A stale read never rewrites storage.
        """
        with self._lock:
            if segment not in self._identities:
                raise ValueError('Unbound source for restore')
            if (self._cancelled or segment in self._drafts or segment in self._active
                    or segment in self._pending or segment in self._restoring):
                return
            revision = self._revisions.get(segment, 0)
            self._restoring.add(segment)
        try:
            draft = load()
            if draft is not None:
                if (not isinstance(draft, Draft)
                        or draft.status not in ('DRAFT', 'ACCEPTED', 'MANUAL')):
                    raise ValueError('Invalid checkpoint draft')
                if draft.status == 'DRAFT' and draft.provider is not None:
                    # Session changes invalidate all unaccepted online drafts.
                    # A new allowlist never revives old permission.
                    draft = replace(draft, status='UNRESOLVED')
        except BaseException:
            with self._lock:
                self._restoring.remove(segment)
            raise
        with self._lock:
            self._restoring.remove(segment)
            if (draft is None or self._cancelled or segment in self._drafts
                    or segment in self._protected or segment in self._active
                    or segment in self._pending
                    or revision != self._revisions.get(segment, 0)):
                return
            self._drafts[segment] = draft
            if draft.status in ('ACCEPTED', 'MANUAL'):
                self._protected.add(segment)

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self._active.clear()
            self._pending.clear()

    def is_cancelled(self):
        with self._lock:
            return self._cancelled

    def discard(self, ticket):
        with self._lock:
            if self._active.get(ticket.stamp.segment) is ticket:
                self._active.pop(ticket.stamp.segment)
            if self._pending.get(ticket.stamp.segment) is ticket:
                self._pending.pop(ticket.stamp.segment)

    def is_active(self, ticket):
        """Check a live ticket, not a permission to start another request."""
        with self._lock:
            return (not self._cancelled and self._active.get(ticket.stamp.segment) is ticket
                    and (ticket.provider is None or (ticket.stamp.generation == self._generation
                                                     and ticket.provider in self._allowed)))

    def prepare(self, segment):
        if not isinstance(segment, str) or not segment.strip():
            raise ValueError('Invalid segment ID')
        with self._lock:
            return Stamp(self._owner, self._generation, segment,
                         self._revisions.get(segment, 0))

    def start(self, stamp, provider, initiate, *, scope=(), with_ticket=False, reserve=None):
        """Linearize fake send against policy changes; return ticket and handle.

        Provider None is local. The caller must enforce route eligibility,
        source identity, budget and adapter trust separately. A trusted reserve
        callback may persist a charge outside the lock but must never initiate
        a request or publish a result. The charge is not refunded on invalidation.
        """
        if provider is not None and (not isinstance(provider, str) or not provider.strip()):
            raise ValueError('Invalid provider')
        if not isinstance(stamp, Stamp) or stamp.owner is not self._owner:
            raise ValueError('Foreign or invalid stamp')
        with self._lock:
            key = stamp.segment
            if (self._cancelled or key in self._protected or key in self._restoring
                    or stamp.revision != self._revisions.get(key, 0)
                    or (provider is not None and (stamp.generation != self._generation
                                                  or provider not in self._allowed))):
                return None
            revision = stamp.revision + 1
            self._revisions[key] = revision
            self._active.pop(key, None)
            self._pending.pop(key, None)
            ticket = Ticket(Stamp(self._owner, self._generation, key, revision), provider, scope)
            if reserve is None:
                return self._activate_locked(ticket, initiate, with_ticket)
            self._pending[key] = ticket
        try:
            reserve(ticket)  # may block, never sends
        except BaseException:
            self.discard(ticket)
            raise
        with self._lock:
            if self._pending.get(key) is not ticket:
                return None
            self._pending.pop(key)
            if (self._cancelled or key in self._protected or revision != self._revisions.get(key)
                    or (provider is not None and (ticket.stamp.generation != self._generation
                                                  or provider not in self._allowed))):
                return None
            return self._activate_locked(ticket, initiate, with_ticket)

    def _activate_locked(self, ticket, initiate, with_ticket):
        handle = initiate(ticket) if with_ticket else initiate()  # trusted fake start
        self._active[ticket.stamp.segment] = ticket
        return ticket, handle

    def publish(self, ticket, text, *, payload=None):
        """Store a caller-checked draft, never a semantic acceptance."""
        if not isinstance(ticket, Ticket) or ticket.stamp.owner is not self._owner:
            raise ValueError('Foreign or invalid ticket')
        if not isinstance(text, str):
            raise ValueError('Invalid draft text')
        with self._lock:
            key = ticket.stamp.segment
            if self._cancelled or self._active.get(key) is not ticket or key in self._protected:
                return False
            self._active.pop(key)
            if ticket.provider is not None and (ticket.stamp.generation != self._generation
                                                or ticket.provider not in self._allowed):
                return False
            draft = Draft(text, ticket.provider, ticket.stamp.generation, 'DRAFT', payload)
            if self._persist is not None:
                self._persist(key, self._identities[key], draft)
            self._drafts[key] = draft
            return True

    def protect(self, segment, text, status, expected=None, *, payload=None):
        if (not isinstance(segment, str) or not segment.strip() or not isinstance(text, str)
                or status not in ('MANUAL', 'ACCEPTED')):
            raise ValueError('Invalid protected result')
        with self._lock:
            if status == 'ACCEPTED':
                draft = self._drafts.get(segment)
                if (self._cancelled or draft is None or draft is not expected or draft.status != 'DRAFT'
                        or draft.text != text or (draft.provider is not None
                                                  and draft.generation != self._generation)):
                    raise ValueError('Draft changed or no longer eligible for acceptance')
                protected = replace(draft, status='ACCEPTED')
            else:
                protected = Draft(text, None, self._generation, 'MANUAL', payload)
            if self._persist is not None:
                self._persist(segment, self._identities[segment], protected)
            self._revisions[segment] = self._revisions.get(segment, 0) + 1
            self._active.pop(segment, None)
            self._pending.pop(segment, None)
            self._protected.add(segment)
            # Trusted explicit confirmation, not automatic promotion of a draft.
            self._drafts[segment] = protected

    def _read_locked(self, segment):
        draft = self._drafts.get(segment)
        if (draft is not None and draft.status == 'DRAFT' and draft.provider is not None
                and draft.generation != self._generation):
            return replace(draft, status='UNRESOLVED')
        return draft

    def read(self, segment):
        with self._lock:
            return self._read_locked(segment)

    def read_many(self, segments):
        with self._lock:
            return tuple(self._read_locked(segment) for segment in segments)
