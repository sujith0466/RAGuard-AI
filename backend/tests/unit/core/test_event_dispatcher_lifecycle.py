from dataclasses import dataclass
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.events.base import BaseEvent
from backend.core.events.dispatcher import EventDispatcher
from backend.core.events.types import EventType


@dataclass(frozen=True)
class _SampleEvent(BaseEvent):
    tenant_id: str = "non-uuid-tenant"


@pytest.mark.asyncio
async def test_event_dispatcher_tracks_background_tasks_and_handles_cancellation():
    dispatcher = EventDispatcher()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_publish(*args, **kwargs):
        started.set()
        await release.wait()

    mock_redis = MagicMock()
    mock_redis.publish = AsyncMock(side_effect=slow_publish)
    mock_redis.aclose = AsyncMock()

    with patch("redis.asyncio.from_url", return_value=mock_redis):
        ev = _SampleEvent(event_type=EventType.AI_WRAPPER_REQUEST_STARTED, tenant_id="non-uuid-tenant")
        await dispatcher.publish(ev, await_delivery=False)
        assert hasattr(dispatcher, "_background_tasks")
        assert len(dispatcher._background_tasks) >= 1
        await started.wait()
        for t in list(dispatcher._background_tasks):
            t.cancel()
        await asyncio.gather(*list(dispatcher._background_tasks), return_exceptions=True)
        await asyncio.sleep(0)
        assert len(dispatcher._background_tasks) == 0


@pytest.mark.asyncio
async def test_event_dispatcher_normal_completion_and_exception_cleanup():
    dispatcher = EventDispatcher()
    mock_redis = MagicMock()
    mock_redis.publish = AsyncMock(side_effect=RuntimeError("redis down"))
    mock_redis.aclose = AsyncMock()

    with patch("redis.asyncio.from_url", return_value=mock_redis):
        ev = _SampleEvent(event_type=EventType.AI_WRAPPER_REQUEST_COMPLETED, tenant_id="non-uuid-tenant")
        await dispatcher.publish(ev, await_delivery=True)
        mock_redis.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_event_dispatcher_shutdown_drains_and_cancels_on_timeout():
    dispatcher = EventDispatcher()
    fast_done = asyncio.Event()
    slow_started = asyncio.Event()
    never_finish = asyncio.Event()

    async def publish_side_effect(*args, **kwargs):
        if not fast_done.is_set():
            fast_done.set()
            return
        slow_started.set()
        await never_finish.wait()

    mock_redis = MagicMock()
    mock_redis.publish = AsyncMock(side_effect=publish_side_effect)
    mock_redis.aclose = AsyncMock()

    with patch("redis.asyncio.from_url", return_value=mock_redis):
        ev1 = _SampleEvent(event_type=EventType.AI_WRAPPER_REQUEST_STARTED, tenant_id="non-uuid-tenant")
        ev2 = _SampleEvent(event_type=EventType.AI_WRAPPER_REQUEST_COMPLETED, tenant_id="non-uuid-tenant")
        await dispatcher.publish(ev1, await_delivery=False)
        await dispatcher.publish(ev2, await_delivery=False)
        await slow_started.wait()

        # Bounded shutdown waits briefly, then cancels the stalled task cleanly
        await dispatcher.shutdown(timeout=0.05)
        assert fast_done.is_set()
        assert len(dispatcher._background_tasks) == 0
