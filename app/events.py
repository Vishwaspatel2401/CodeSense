from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from app.store import StreamEvent, job_store


class EventBus:
    """Fan-out pub/sub for SSE; subscribers receive StreamEvent copies."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._all_queues: list[asyncio.Queue[StreamEvent]] = []
        self._by_job: dict[str, list[asyncio.Queue[StreamEvent]]] = defaultdict(list)

    async def subscribe(self, job_id: str | None = None) -> asyncio.Queue[StreamEvent]:
        q: asyncio.Queue[StreamEvent] = asyncio.Queue(maxsize=2_000)
        async with self._lock:
            if job_id:
                self._by_job[job_id].append(q)
            else:
                self._all_queues.append(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue[StreamEvent], job_id: str | None = None) -> None:
        async with self._lock:
            if job_id:
                subs = self._by_job.get(job_id)
                if subs and q in subs:
                    subs.remove(q)
                    if not subs:
                        del self._by_job[job_id]
            elif q in self._all_queues:
                self._all_queues.remove(q)

    async def publish(self, event: StreamEvent) -> None:
        targets: list[asyncio.Queue[StreamEvent]] = []
        async with self._lock:
            targets.extend(self._all_queues)
            targets.extend(self._by_job.get(event.job_id, []))
        for q in targets:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass


event_bus = EventBus()


async def record_event(
    request_id: str,
    stage: str,
    event_type: str,
    *,
    data: dict[str, Any] | None = None,
) -> None:
    """Append to JobStore (if job exists) and broadcast to SSE subscribers."""
    from datetime import UTC, datetime

    payload = dict(data or {})
    ev = StreamEvent(
        job_id=request_id,
        stage=stage,
        event_type=event_type,
        data=payload,
        timestamp=datetime.now(UTC),
    )
    job_store.append_event(request_id, ev)
    await event_bus.publish(ev)
