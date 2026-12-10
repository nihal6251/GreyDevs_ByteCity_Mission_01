import asyncio
from dataclasses import dataclass, field
from typing import Any

from .ledger import EventResult, Session
from .schemas import Event, SessionEnd


@dataclass
class PendingEvent:
    event: Event
    payload: dict[str, Any]
    deadline: float
    response: asyncio.Future[EventResult]


@dataclass
class CompletedEvent:
    payload: dict[str, Any]
    result: EventResult


@dataclass
class Night:
    session: Session
    next_seq: int = 1
    pending: dict[int, PendingEvent] = field(default_factory=dict)
    completed: dict[int, CompletedEvent] = field(default_factory=dict)
    gap_timer: asyncio.TimerHandle | None = None

    async def submit(self, event: Event) -> EventResult:
        seq = event.seq
        payload = event.model_dump(exclude_unset=True)
        completed = self.completed.get(seq)
        if completed is not None:
            if completed.payload == payload:
                return completed.result
            return 409, {"error": "PAYLOAD_MISMATCH"}

        if seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}

        pending = self.pending.get(seq)
        if pending is not None:
            if pending.payload != payload:
                return 409, {"error": "PAYLOAD_MISMATCH"}
        else:
            if error := self.event_error(event):
                return 400, {"error": error}
            loop = asyncio.get_running_loop()
            pending = PendingEvent(
                event, payload,
                loop.time() + self.session.config.gap_timeout_ms / 1000,
                loop.create_future(),
            )
            self.pending[seq] = pending
            self.drain()

        # Multiple deliveries can share this result even if one caller disconnects.
        return await asyncio.shield(pending.response)

    def event_error(self, event: Event) -> str | None:
        last = next(reversed(self.session.history.values()), None)
        if last is not None and (isinstance(last, SessionEnd) or event.ts <= last.ts):
            return "INVALID_FIELD"
        return self.session.account_error(event)

    def drain(self) -> None:
        if self.gap_timer is not None:
            self.gap_timer.cancel()
            self.gap_timer = None

        # This method never awaits, so another request cannot interleave ledger writes.
        loop = asyncio.get_running_loop()
        while self.pending:
            ready = self.pending.pop(self.next_seq, None)
            if ready is None:
                # The first remaining arrival establishes how long this gap has waited.
                oldest = next(iter(self.pending.values()))
                if oldest.deadline > loop.time():
                    self.gap_timer = loop.call_at(oldest.deadline, self.drain)
                    return
                candidate_seq = min(self.pending)
                candidate = self.pending[candidate_seq]
                if error := self.event_error(candidate.event):
                    self.pending.pop(candidate_seq)
                    candidate.response.set_result((400, {"error": error}))
                else:
                    self.next_seq = candidate_seq
                continue

            if error := self.event_error(ready.event):
                ready.response.set_result((400, {"error": error}))
                continue
            result = self.session.apply(ready.event)
            self.completed[self.next_seq] = CompletedEvent(ready.payload, result)
            self.next_seq += 1
            ready.response.set_result(result)
            if isinstance(ready.event, SessionEnd):
                for later in self.pending.values():
                    later.response.set_result((400, {"error": "INVALID_FIELD"}))
                self.pending.clear()
