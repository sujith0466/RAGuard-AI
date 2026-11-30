"""Async in-process event dispatcher for Veritas RAG.

Provides a lightweight publish/subscribe mechanism for internal domain events.
This is NOT a message queue replacement — it is a synchronous in-process bus
for decoupling modules within the same process.

For cross-process events (e.g., triggering a Celery task from a domain event),
the handler itself is responsible for enqueuing the Celery task.

Usage:
    # Registration (done once at startup via the application factory)
    dispatcher = EventDispatcher()
    dispatcher.subscribe(EventType.DOCUMENT_UPLOADED, my_async_handler)

    # Publishing (from business logic)
    await dispatcher.publish(DocumentUploaded(document_id="abc", ...))
"""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from .base import BaseEvent
from .types import EventType

logger = structlog.get_logger(__name__)

# Type alias for event handler functions
EventHandler = Callable[[BaseEvent], Awaitable[None]]


class EventDispatcher:
    """In-process async event bus.

    Thread safety: not guaranteed. Designed for use within a single async
    FastAPI worker process.
    """

    def __init__(self) -> None:
        self._handlers: dict[EventType, list[EventHandler]] = defaultdict(list)

    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Register an async handler for a specific event type.

        Args:
            event_type: The EventType to listen for.
            handler: An async callable that receives the event instance.
        """
        self._handlers[event_type].append(handler)
        logger.debug(
            "Event handler registered",
            event_type=event_type,
            handler=handler.__qualname__,
        )

    def unsubscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Remove a previously registered handler."""
        handlers = self._handlers.get(event_type, [])
        try:
            handlers.remove(handler)
        except ValueError:
            pass

    async def publish(self, event: BaseEvent, await_delivery: bool = False) -> None:
        """Publish an event to all registered handlers.

        Handlers are invoked concurrently via asyncio.gather.
        If a handler raises an exception, it is logged but does NOT
        propagate — other handlers continue to execute.

        Args:
            event: The domain event to publish.
            await_delivery: If True, awaits background delivery tasks (Redis pub/sub and DB persistence)
                           instead of spawning detached background tasks.
        """
        handlers = self._handlers.get(event.event_type, [])

        # Globally dispatch to webhook worker if tenant_id is present
        from backend.tasks.webhooks import deliver_webhook_event_task
        event_dict = event.to_dict() if hasattr(event, "to_dict") else (event.model_dump(mode="json") if hasattr(event, "model_dump") else dict(event))
        tenant_id = getattr(event, 'tenant_id', event_dict.get('tenant_id'))
        event_type_name = event.event_type.value if hasattr(event.event_type, "value") else str(event.event_type)
        if tenant_id:
            try:
                deliver_webhook_event_task.delay(
                    tenant_id_str=str(tenant_id),
                    event_type=event_type_name,
                    payload=event_dict
                )
            except Exception as e:
                logger.error("Failed to enqueue webhook delivery", error=str(e))

            # Define Redis Pub/Sub async routine
            async def _publish():
                import json
                from backend.core.config import get_settings
                import redis.asyncio as aioredis

                settings = get_settings()
                channel_name = f"workspace:{tenant_id}:notifications"
                redis_client = aioredis.from_url(settings.redis.redis_url)
                try:
                    await redis_client.publish(channel_name, json.dumps({
                        "type": event_type_name,
                        "payload": event_dict,
                        "timestamp": event_dict.get("occurred_at") or event_dict.get("timestamp")
                    }))
                finally:
                    await redis_client.aclose()

            # Define In-App Notification DB persistence routine
            async def _persist_notification_record():
                import uuid
                from backend.database.engine import get_session_factory
                from backend.services.notification.notification_service import NotificationService
                from backend.models.entities.notification import NotificationCategory, NotificationSeverity

                async_session_factory = get_session_factory()
                try:
                    tenant_uuid = uuid.UUID(str(tenant_id)) if not isinstance(tenant_id, uuid.UUID) else tenant_id
                except (ValueError, TypeError):
                    # Non-UUID tenant identifiers (e.g. string slugs in E2E runs) skip in-app notification table
                    return

                user_id_raw = getattr(event, "user_id", event_dict.get("user_id"))
                user_uuid = None
                if user_id_raw:
                    try:
                        user_uuid = uuid.UUID(str(user_id_raw))
                    except Exception:
                        user_uuid = None

                category = NotificationCategory.SYSTEM.value
                if "document" in event_type_name.lower():
                    category = NotificationCategory.DOCUMENT.value
                elif "security" in event_type_name.lower() or "auth" in event_type_name.lower():
                    category = NotificationCategory.SECURITY.value
                elif "workspace" in event_type_name.lower() or "member" in event_type_name.lower():
                    category = NotificationCategory.WORKSPACE.value

                title = event_type_name.replace("_", " ").title()
                message = f"Event {event_type_name} recorded for workspace."
                if "document" in event_type_name.lower():
                    doc_title = event_dict.get("title") or event_dict.get("document_id") or "Document"
                    message = f"Document processing update: {doc_title}"

                async with async_session_factory() as session:
                    service = NotificationService(session)
                    await service.create_and_publish(
                        tenant_id=tenant_uuid,
                        user_id=user_uuid,
                        category=category,
                        severity=NotificationSeverity.INFO.value,
                        title=title,
                        message=message,
                        payload_json=event_dict,
                    )

            if await_delivery:
                delivery_tasks = [
                    ("redis_pubsub", _publish()),
                    ("persist_notification_record", _persist_notification_record()),
                ]
                delivery_results = await asyncio.gather(
                    *(t[1] for t in delivery_tasks),
                    return_exceptions=True,
                )
                for (task_name, _), result in zip(delivery_tasks, delivery_results, strict=True):
                    if isinstance(result, Exception):
                        logger.error(
                            "Event delivery task raised an exception",
                            event_type=event_type_name,
                            handler=task_name,
                            error=str(result),
                            exc_info=result,
                        )
            else:
                if not hasattr(self, "_background_tasks"):
                    self._background_tasks: set[asyncio.Task[Any]] = set()

                async def _safe_publish():
                    try:
                        await _publish()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        logger.error("Failed to publish to Redis Pub/Sub", error=str(e), exc_info=e)

                async def _safe_persist():
                    try:
                        await _persist_notification_record()
                    except asyncio.CancelledError:
                        raise
                    except Exception as ex:
                        logger.warning("Failed to persist domain event as in-app notification", error=str(ex), exc_info=ex)

                for coro in (_safe_publish(), _safe_persist()):
                    task = asyncio.create_task(coro)
                    self._background_tasks.add(task)
                    task.add_done_callback(self._background_tasks.discard)

        if not handlers:
            logger.debug(
                "Event published with no local subscribers",
                event_type=event.event_type,
                event_id=event.event_id,
            )
            return

        logger.debug(
            "Publishing event",
            event_type=event.event_type,
            event_id=event.event_id,
            subscriber_count=len(handlers),
        )

        results = await asyncio.gather(
            *(handler(event) for handler in handlers),
            return_exceptions=True,
        )

        for handler, result in zip(handlers, results, strict=True):
            if isinstance(result, Exception):
                logger.error(
                    "Event handler raised an exception",
                    event_type=event.event_type,
                    handler=getattr(handler, "__qualname__", str(handler)),
                    error=str(result),
                    exc_info=result,
                )

    async def dispatch(self, event_type: "Any", payload: dict | None = None, await_delivery: bool = False, **kwargs) -> None:
        """Backward compatibility shim for older codebase callers.

        Converts the older (event_type, payload) signature to a BaseEvent and routes
        it through the modern publish() method.
        """
        from backend.core.events.base import BaseEvent

        combined_payload = {}
        if payload:
            combined_payload.update(payload)
        combined_payload.update(kwargs)

        class LegacyEvent(BaseEvent):
            def __init__(self, etype, **kw):
                object.__setattr__(self, "event_type", etype)
                from datetime import datetime, UTC
                import uuid
                object.__setattr__(self, "event_id", str(uuid.uuid4()))
                object.__setattr__(self, "occurred_at", datetime.now(UTC))
                object.__setattr__(self, "correlation_id", None)
                for k, v in kw.items():
                    object.__setattr__(self, k, v)

        event = LegacyEvent(etype=event_type, **combined_payload)
        await self.publish(event, await_delivery=await_delivery)

    def handler_count(self, event_type: EventType) -> int:
        """Return the number of registered handlers for an event type."""
        return len(self._handlers.get(event_type, []))

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Drain tracked background delivery tasks with a bounded timeout."""
        tasks = list(getattr(self, "_background_tasks", ()))
        if not tasks:
            return
        done, pending = await asyncio.wait(tasks, timeout=max(0.0, timeout))
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if hasattr(self, "_background_tasks"):
            self._background_tasks.clear()


# ── Application-level singleton ────────────────────────────────────────────────
# Imported and used by the application factory.
# Tests should create a fresh EventDispatcher() to avoid state leakage.

_dispatcher: EventDispatcher | None = None


def get_dispatcher() -> EventDispatcher:
    """Return the application-level event dispatcher singleton."""
    global _dispatcher  # noqa: PLW0603
    if _dispatcher is None:
        _dispatcher = EventDispatcher()
    return _dispatcher
