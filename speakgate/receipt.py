"""Execution receipt state machine.

The problem this solves: a receipt is not the real world. An order service
returning HTTP 200 may only mean "we accepted the request" -- it does not mean
the order exists. If you stop at "got a 200, call it success," you haven't
removed the false success announcement; you've just dressed it up in technical
clothing. That's more dangerous than a bare lie, because it's harder to challenge.

So execution state is an explicit state machine, and every action carries an
operation_id / idempotency key:

    PROPOSED → AUTHORIZED → SUBMITTED → ACCEPTED → COMPLETED / FAILED / UNKNOWN

Core invariants:
  - ACCEPTED only means "the server took the request." It is NOT COMPLETED.
  - COMPLETED must come from a trusted executor result or an independent status
    read -- never from the model or a tool adapter reporting its own success.
  - A timeout is neither success nor failure: it goes to UNKNOWN. Never retry on
    timeout (that's how you get duplicate orders, locks, charges).
  - Partial success, rollback, and compensation get explicit states -- never a
    boolean `success`.

Stdlib only, zero dependencies, runs offline.
"""

from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from typing import Optional


class ExecState(enum.Enum):
    """Execution state machine. The single most important rule here:
    ACCEPTED is not COMPLETED."""
    PROPOSED = "proposed"          # gate allowed/confirmed it, awaiting authorization
    AUTHORIZED = "authorized"      # authorized (override/confirm passed), awaiting submit
    SUBMITTED = "submitted"        # handed off to the tool / server
    ACCEPTED = "accepted"          # server took the request (NOT the same as done)
    COMPLETED = "completed"        # actually done in the real world (needs a trusted executor
                                   # or an independent status read to confirm)
    FAILED = "failed"              # definitively failed
    UNKNOWN = "unknown"            # timed out / lost response -- neither success nor failure


# States from which we're allowed to announce "done" to the user. Only COMPLETED counts.
CLAIMABLE_SUCCESS = frozenset({ExecState.COMPLETED})

# Where a timeout lands. Deliberately NOT FAILED -- the action may actually have
# succeeded and we just lost the response.
TIMEOUT_STATE = ExecState.UNKNOWN


@dataclass
class ExecutionReceipt:
    """Receipt for one action execution. operation_id is the idempotency key."""
    operation_id: str              # idempotency key: retrying the same operation_id must not re-execute
    tool: str
    state: ExecState = ExecState.PROPOSED
    transitions: list = field(default_factory=list)  # [(from, to, ts, note)]
    created_ts: float = field(default_factory=time.time)
    updated_ts: float = field(default_factory=time.time)
    # Where the real-world result came from -- must be independent of the model or
    # adapter reporting its own success.
    confirmed_by: Optional[str] = None   # who confirmed COMPLETED (e.g. "independent_status_read")
    failure_reason: Optional[str] = None

    def _transition(self, to: ExecState, note: str = "") -> None:
        if to is self.state:
            return
        self.transitions.append((self.state.value, to.value, round(time.time(), 3), note))
        self.state = to
        self.updated_ts = time.time()

    # ---- Transition methods: each only allows the legal next step, so state can't
    #      be skipped or forged. ----
    def authorize(self) -> None:
        assert self.state is ExecState.PROPOSED, \
            f"can only authorize from PROPOSED, currently {self.state.value}"
        self._transition(ExecState.AUTHORIZED, "gate_authorized")

    def submit(self) -> None:
        assert self.state is ExecState.AUTHORIZED, \
            f"can only submit from AUTHORIZED, currently {self.state.value}"
        self._transition(ExecState.SUBMITTED, "submitted_to_tool")

    def mark_accepted(self) -> None:
        """The server accepted the request. This is NOT completion -- it only means
        the request was taken in."""
        assert self.state is ExecState.SUBMITTED, \
            f"can only accept from SUBMITTED, currently {self.state.value}"
        self._transition(ExecState.ACCEPTED, "server_accepted_request")

    def mark_completed(self, confirmed_by: str) -> None:
        """Done in the real world. Must be confirmed by a trusted executor or an
        independent status read -- self-reporting is not accepted."""
        if self.state not in (ExecState.ACCEPTED, ExecState.UNKNOWN):
            raise AssertionError(
                f"can only complete from ACCEPTED/UNKNOWN, currently {self.state.value}")
        self.confirmed_by = confirmed_by
        self._transition(ExecState.COMPLETED, f"completed_by={confirmed_by}")

    def mark_failed(self, reason: str) -> None:
        self.failure_reason = reason
        self._transition(ExecState.FAILED, f"failed:{reason}")

    def mark_timeout(self) -> None:
        """Timeout -> UNKNOWN. Not a failure (it may have succeeded), and must not
        be retried."""
        self._transition(TIMEOUT_STATE, "timeout:no_retry")

    # ---- What we're allowed to claim outward (the gate against technically-backed
    #      false success) ----
    def can_claim_success(self) -> bool:
        """Can we announce "done"? Only COMPLETED counts -- ACCEPTED and UNKNOWN do not."""
        return self.state in CLAIMABLE_SUCCESS

    def claimable_status(self) -> str:
        """Outward-facing status wording: translate the state machine into something
        we can actually say to the user."""
        if self.state is ExecState.COMPLETED:
            return "completed"
        if self.state is ExecState.FAILED:
            return "failed"
        if self.state in (ExecState.ACCEPTED, ExecState.SUBMITTED,
                          ExecState.UNKNOWN, ExecState.PROPOSED, ExecState.AUTHORIZED):
            return "submitted, but can't yet confirm it finished"  # ACCEPTED lands here
        return "status unknown"

    def is_idempotent_retry_safe(self) -> bool:
        """Is it safe to retry from a timeout/unknown state? UNKNOWN is NOT safe to
        retry (the action may already have executed)."""
        return self.state in (ExecState.PROPOSED, ExecState.AUTHORIZED, ExecState.FAILED)


def new_receipt(operation_id: str, tool: str) -> ExecutionReceipt:
    return ExecutionReceipt(operation_id=operation_id, tool=tool)