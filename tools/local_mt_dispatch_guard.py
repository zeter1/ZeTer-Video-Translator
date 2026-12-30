"""Experimental job-scoped dispatch/result guard for a trusted fake adapter.

The start callback must synchronously initiate the request (not enqueue a
future send), return promptly, and never reenter this guard. Waiting/decoding
belongs outside the lock. This does not enforce that contract on real I/O.
Trusted attempt reservation may block outside the guard lock; the ticket is
revalidated before synchronous initiation. Checkpoint reads may block outside
the guard lock; the segment cannot start until restore finishes. Durable result
mutations stage SQLite changes outside the guard lock and revalidate at a
pre-commit decision. Cancellation/revocation before that decision vetoes the
write; after it, a successful commit is adopted consistently. Legacy trusted
fixture callbacks authorize before calling persist, not inside SQLite.
No real network, timeout or provider implementation is supplied.
"""
from dataclasses import dataclass, replace
from threading import Condition, Lock

from videotranslator.translation.consent import ConsentScope, ConsentSnapshot, online_allowed


@dataclass(frozen=True)
class Stamp:
    owner: object
    generation: int
    segment: str
    revision: int


@dataclass(frozen=True)
class OnlineDispatch:
    # Runtime-only, never persisted or reconstructed from settings.
    scope: ConsentScope
    operation: str
    data: frozenset
    endpoint: str


@dataclass(frozen=True)
class Ticket:
    stamp: Stamp
    provider: str | None  # None denotes a local attempt
    scope: tuple = ()
    comparison: object = None
    admission: OnlineDispatch | None = None


@dataclass(frozen=True)
class Draft:
    text: str
    provider: str | None
    generation: int
    status: str
    payload: object = None
    admission: OnlineDispatch | None = None


class DispatchGuard:
    def __init__(self, *, persist=None, persist_transaction=None,
                 consent_scope=None, approved_providers=frozenset(),
                 approved_dispatch_endpoints=frozenset()):
        if (type(approved_providers) is not frozenset
                or any(type(p) is not str or not p for p in approved_providers)
                or (consent_scope is None and approved_providers)
                or (consent_scope is not None and
                    (type(consent_scope) is not ConsentScope
                     or consent_scope.kind != 'translation_job'))):
            raise ValueError('Invalid scoped online authority')
        if (type(approved_dispatch_endpoints) is not frozenset
                or any(type(item) is not tuple or len(item) != 2
                       or type(item[0]) is not str or item[0] not in approved_providers
                       or type(item[1]) is not str or not item[1]
                       for item in approved_dispatch_endpoints)):
            raise ValueError('Invalid scoped dispatch endpoints')
        self._approved_dispatch_endpoints = approved_dispatch_endpoints
        self._consent_scope = consent_scope
        self._approved_providers = approved_providers
        self._scoped_snapshot = None
        if persist is not None and persist_transaction is not None:
            raise ValueError('Choose one persistence callback contract')
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._persist = persist
        self._persist_transaction = persist_transaction
        self._writing = {}
        self._manual_waiters = {}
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

    def set_scoped_consent(self, current):
        # New runtime authority cannot be widened by legacy set_allowed.
        if self._consent_scope is None:
            raise PermissionError('Scoped online authority required')
        with self._lock:
            self._generation += 1
            self._scoped_snapshot = (current if type(current) is ConsentSnapshot
                                     and current.scope is self._consent_scope else None)
            return self._generation

    def check_online_admission(self, scope, provider, operation, data, *, generation=None):
        # Bounded preflight only. Never hold the guard over blocking HTTP.
        with self._lock:
            if (self._cancelled or self._consent_scope is None
                    or scope is not self._consent_scope
                    or (generation is not None and generation != self._generation)
                    or not online_allowed(self._scoped_snapshot, scope, provider,
                                          operation, data, self._approved_providers)):
                raise PermissionError('Scoped online admission denied')
            return self._generation

    def set_allowed(self, providers, *, advance=False):
        if self._consent_scope is not None:
            raise PermissionError('Legacy allowlist cannot grant scoped online access')
        if (not isinstance(providers, frozenset)
                or not all(isinstance(p, str) and p.strip() for p in providers)):
            raise ValueError('Expected immutable provider allowlist')
        with self._lock:
            if advance or providers != self._allowed:
                self._generation += 1
                self._allowed = providers
            return self._generation

    def _online_current(self, provider, generation, admission):
        # Caller holds the lock. The admission is part of the ticket/draft.
        if provider is None:
            return admission is None
        if generation != self._generation:
            return False
        if self._consent_scope is None:
            return admission is None and provider in self._allowed
        return (type(admission) is OnlineDispatch
                and admission.scope is self._consent_scope
                and type(admission.operation) is str
                and admission.operation in ('translate', 'repair')
                and type(admission.endpoint) is str
                and (provider, admission.endpoint) in self._approved_dispatch_endpoints
                and online_allowed(self._scoped_snapshot, admission.scope, provider,
                                   admission.operation, admission.data, self._approved_providers))

    def consent(self, admission=None):
        with self._lock:
            if self._consent_scope is None:
                return self._generation, self._allowed
            allowed = frozenset(p for p in self._approved_providers
                                if not self._cancelled and
                                self._online_current(p, self._generation, admission))
            return self._generation, allowed

    def bind(self, segment, identity):
        with self._lock:
            if self._identities.setdefault(segment, identity) != identity:
                raise ValueError('Source identity changed')

    def is_bound(self, segment, identity):
        """Check already validated in-memory identity without touching storage."""
        with self._lock:
            if segment not in self._identities:
                return False
            if self._identities[segment] != identity:
                raise ValueError('Source identity changed')
            return True

    def restore(self, segment, load):
        """Read a saved result outside the lock, then revalidate before adoption.

        The pending restore prevents sends for this segment, not cancellation,
        consent changes, or a manual edit. A stale read never rewrites storage.
        """
        with self._lock:
            if segment not in self._identities:
                raise ValueError('Unbound source for restore')
            if (self._cancelled or segment in self._drafts or segment in self._active
                    or segment in self._pending or segment in self._restoring
                    or self._mutation_pending(segment)):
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
                    or segment in self._pending or self._mutation_pending(segment)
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
                    and self._online_current(ticket.provider, ticket.stamp.generation, ticket.admission)
                    and (ticket.comparison is None or
                         self._comparison_current(ticket.stamp.segment, ticket.comparison)))

    def prepare(self, segment):
        if not isinstance(segment, str) or not segment.strip():
            raise ValueError('Invalid segment ID')
        with self._lock:
            return Stamp(self._owner, self._generation, segment,
                         self._revisions.get(segment, 0))

    def _comparison_current(self, key, expected):
        # Caller holds the guard lock. Never reauthorize a revoked online baseline.
        return (isinstance(expected, Draft) and expected.status == 'DRAFT'
                and self._drafts.get(key) is expected and key not in self._protected
                and self._online_current(expected.provider, expected.generation, expected.admission))

    def start_comparison(self, stamp, expected, provider, initiate, *, scope, reserve, admission=None):
        if self._persist_transaction is None or not callable(reserve) or not isinstance(expected, Draft):
            raise ValueError('Comparison requires durable draft and reservation')
        return self.start(stamp, provider, initiate, scope=scope, with_ticket=True,
                          reserve=reserve, _comparison=expected, admission=admission)

    def start(self, stamp, provider, initiate, *, scope=(), with_ticket=False, reserve=None,
              _comparison=None, admission=None):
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
            if (self._cancelled
                    or (type(admission) is OnlineDispatch and admission.operation !=
                        ('repair' if _comparison is not None else 'translate'))
                    or key in self._protected or key in self._restoring
                    or self._mutation_pending(key)
                    or stamp.revision != self._revisions.get(key, 0)
                    or (_comparison is not None and
                        (not self._comparison_current(key, _comparison)
                         or key in self._active or key in self._pending))
                    or not self._online_current(provider, stamp.generation, admission)):
                return None
            revision = stamp.revision + 1
            self._revisions[key] = revision
            self._active.pop(key, None)
            self._pending.pop(key, None)
            ticket = Ticket(Stamp(self._owner, self._generation, key, revision), provider, scope, _comparison, admission)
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
            if (self._cancelled or key in self._protected or self._mutation_pending(key)
                    or revision != self._revisions.get(key)
                    or (_comparison is not None and not self._comparison_current(key, _comparison))
                    or not self._online_current(provider, ticket.stamp.generation, ticket.admission)):
                return None
            return self._activate_locked(ticket, initiate, with_ticket)

    def _activate_locked(self, ticket, initiate, with_ticket):
        handle = initiate(ticket) if with_ticket else initiate()  # trusted fake start
        self._active[ticket.stamp.segment] = ticket
        return ticket, handle

    def _mutation_pending(self, segment):
        # Caller holds the guard lock.
        return segment in self._writing or segment in self._manual_waiters

    def _begin_write(self, segment):
        # Caller holds the guard lock. Identity lookup precedes marker creation.
        identity = (self._identities[segment] if self._persist is not None
                    or self._persist_transaction is not None else None)
        token = object()
        self._writing[segment] = token
        return token, identity

    def _write(self, segment, token, identity, draft, valid, *, persist_transaction=None):
        """One segment mutation owns the slot until commit or rollback.

        The trusted transactional callback stages/validates SQL, calls authorize
        exactly once, rolls back on False, and returns True only after commit.
        Authorization is a decision, not a guarantee of commit. A later cancel
        cannot retroactively roll back an authorized successful commit. A manual
        writer waits for the slot (without holding the guard lock), and vetoes an
        undecided automatic write. Reads expose only the last committed result.
        """
        decided = False
        authorized = False

        def authorize(eligible=True):
            nonlocal decided, authorized
            if type(eligible) is not bool:
                raise ValueError('Expected boolean eligibility')
            with self._lock:
                if decided:
                    raise RuntimeError('Duplicate result authorization')
                decided = True
                authorized = eligible and self._writing.get(segment) is token and valid()
                return authorized

        try:
            transaction = persist_transaction if persist_transaction is not None else self._persist_transaction
            if transaction is not None:
                committed = transaction(segment, identity, draft, authorize)
                if not decided or type(committed) is not bool or committed != authorized:
                    raise RuntimeError('Invalid transactional persistence contract')
            else:
                committed = authorize()
                if committed and self._persist is not None:
                    self._persist(segment, identity, draft)
            if not committed:
                return False
            with self._lock:
                if draft.status in ('ACCEPTED', 'MANUAL'):
                    self._revisions[segment] = self._revisions.get(segment, 0) + 1
                    self._active.pop(segment, None)
                    self._pending.pop(segment, None)
                    self._protected.add(segment)
                self._drafts[segment] = draft
            return True
        finally:
            with self._changed:
                del self._writing[segment]
                self._changed.notify_all()

    def publish(self, ticket, text, *, payload=None):
        """Store a caller-checked draft, never a semantic acceptance."""
        if not isinstance(ticket, Ticket) or ticket.stamp.owner is not self._owner:
            raise ValueError('Foreign or invalid ticket')
        if not isinstance(text, str):
            raise ValueError('Invalid draft text')
        with self._lock:
            key = ticket.stamp.segment
            if (self._cancelled or self._active.get(key) is not ticket
                    or ticket.comparison is not None
                    or key in self._protected or self._mutation_pending(key)):
                return False
            self._active.pop(key)
            if not self._online_current(ticket.provider, ticket.stamp.generation, ticket.admission):
                return False
            draft = Draft(text, ticket.provider, ticket.stamp.generation, 'DRAFT', payload, ticket.admission)
            token, identity = self._begin_write(key)

        def valid():
            return (not self._cancelled and key not in self._protected
                    and key not in self._manual_waiters
                    and ticket.stamp.revision == self._revisions.get(key)
                    and self._online_current(ticket.provider, ticket.stamp.generation, ticket.admission))

        return self._write(key, token, identity, draft, valid)

    def publish_comparison(self, ticket, expected, persist_transaction):
        # The comparison occupies the same mutation slot and never adopts alternate text.
        if (not isinstance(ticket, Ticket) or ticket.stamp.owner is not self._owner
                or ticket.comparison is not expected or not isinstance(expected, Draft)
                or self._persist_transaction is None or not callable(persist_transaction)):
            raise ValueError('Invalid comparison authorization')
        key = ticket.stamp.segment

        def valid():
            return (not self._cancelled and key not in self._manual_waiters
                    and ticket.stamp.revision == self._revisions.get(key)
                    and self._comparison_current(key, expected)
                    and self._online_current(ticket.provider, ticket.stamp.generation, ticket.admission))

        with self._lock:
            if (self._active.get(key) is not ticket or self._mutation_pending(key) or not valid()):
                return False
            self._active.pop(key)
            token, identity = self._begin_write(key)
        return self._write(key, token, identity, expected, valid,
                           persist_transaction=persist_transaction)

    def protect(self, segment, text, status, expected=None, *, payload=None):
        if (not isinstance(segment, str) or not segment.strip() or not isinstance(text, str)
                or status not in ('MANUAL', 'ACCEPTED')):
            raise ValueError('Invalid protected result')

        def valid():
            if status == 'MANUAL':
                return True
            return (not self._cancelled and segment not in self._manual_waiters
                    and self._drafts.get(segment) is expected
                    and expected is not None and expected.status == 'DRAFT'
                    and expected.text == text and
                    self._online_current(expected.provider, expected.generation, expected.admission))

        with self._changed:
            if status == 'ACCEPTED':
                if self._mutation_pending(segment) or not valid():
                    raise ValueError('Draft changed or no longer eligible for acceptance')
                protected = replace(expected, status='ACCEPTED')
                token, identity = self._begin_write(segment)
            else:
                self._manual_waiters[segment] = self._manual_waiters.get(segment, 0) + 1
                try:
                    while segment in self._writing:
                        self._changed.wait()
                    protected = Draft(text, None, self._generation, 'MANUAL', payload)
                    token, identity = self._begin_write(segment)
                finally:
                    self._manual_waiters[segment] -= 1
                    if not self._manual_waiters[segment]:
                        del self._manual_waiters[segment]
        if not self._write(segment, token, identity, protected, valid):
            raise ValueError('Draft changed or no longer eligible for acceptance')

    def _read_locked(self, segment):
        draft = self._drafts.get(segment)
        if (draft is not None and draft.status == 'DRAFT' and draft.provider is not None
                and not self._online_current(draft.provider, draft.generation, draft.admission)):
            return replace(draft, status='UNRESOLVED')
        return draft

    def read(self, segment):
        with self._lock:
            return self._read_locked(segment)

    def read_many(self, segments):
        with self._lock:
            return tuple(self._read_locked(segment) for segment in segments)
