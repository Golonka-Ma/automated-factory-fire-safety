"""MQTT access for all services: `MqttBus` (aiomqtt) and `FakeBus` (in-memory, for unit tests).

Both implement the `Bus` protocol: `publish(topic, model)` and `subscribe(pattern, handler)`, where a
handler is `async def handler(topic: str, payload: dict) -> None`. One process uses one `MqttBus`; a single
receive loop dispatches each message to every handler whose pattern matches.

Handlers run one after another in the receive loop, so they must be fast. Long work (e.g. LLM calls) must
be moved to a separate task by the caller.

The broker delivers a message once per matching subscription of the client, so overlapping patterns
(e.g. `#` and `operator/reset`) produce duplicate deliveries. `MqttBus` drops them by `msg_id`: each
message is dispatched once, to every matching handler.

On Windows, aiomqtt needs a selector event loop: start services with `run_async(main())`.
"""

import asyncio
import contextlib
import json
import logging
import sys
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Protocol, Self


import aiomqtt
from pydantic import BaseModel


from firesafety.common.topics import decode, matches, parse, qos_for


log = logging.getLogger(__name__)


Payload = dict[str, Any]
Handler = Callable[[str, Payload], Awaitable[None]]


class Bus(Protocol):
    async def publish(self, topic: str, message: BaseModel) -> None: ...
    async def subscribe(self, pattern: str, handler: Handler) -> None: ...


def run_async[T](main: Coroutine[Any, Any, T]) -> T:
    """`asyncio.run` with a selector event loop on Windows (aiomqtt needs `add_reader`)."""
    if sys.platform == "win32":
        return asyncio.run(main, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(main)


class _Dispatcher:
    def __init__(self, *, raise_errors: bool) -> None:
        self._handlers: list[tuple[str, Handler]] = []
        self._raise_errors = raise_errors

    def add(self, pattern: str, handler: Handler) -> None:
        self._handlers.append((pattern, handler))

    async def dispatch(self, topic: str, payload: Payload) -> None:
        for pattern, handler in list(self._handlers):
            if not matches(pattern, topic):
                continue
            try:
                await handler(topic, payload)
            except Exception:
                if self._raise_errors:
                    raise
                log.exception("handler for %r failed on topic %r", pattern, topic)


class RecentIds:
    """Bounded memory of recently seen message ids, used to drop duplicate deliveries."""

    def __init__(self, maxlen: int = 10_000) -> None:
        self._order: deque[str] = deque()
        self._seen: set[str] = set()
        self._maxlen = maxlen

    def seen_before(self, msg_id: str) -> bool:
        """True if `msg_id` was already seen; otherwise remember it and return False."""
        if msg_id in self._seen:
            return True
        self._seen.add(msg_id)
        self._order.append(msg_id)
        if len(self._order) > self._maxlen:
            self._seen.discard(self._order.popleft())
        return False


class MqttBus:
    """Connection to the broker. Use as `async with MqttBus(host, port, "runtime") as bus: ...`."""

    def __init__(self, host: str, port: int, client_id: str | None = None) -> None:
        identifier = f"{client_id or 'firesafety'}-{uuid.uuid4().hex[:8]}"
        self._client = aiomqtt.Client(hostname=host, port=port, identifier=identifier)
        self._dispatcher = _Dispatcher(raise_errors=False)
        self._subscribed: set[str] = set()
        self._recent = RecentIds()
        self._reader: asyncio.Task[None] | None = None

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        self._reader = asyncio.create_task(self._read_loop(), name="mqtt-reader")
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        await self._client.__aexit__(*exc_info)

    async def subscribe(self, pattern: str, handler: Handler) -> None:
        self._dispatcher.add(pattern, handler)
        if pattern not in self._subscribed:
            self._subscribed.add(pattern)
            # Subscribe with QoS 1 so that QoS 1 publications are delivered with QoS 1.
            await self._client.subscribe(pattern, qos=1)

    async def publish(self, topic: str, message: BaseModel) -> None:
        await self._client.publish(topic, payload=message.model_dump_json(), qos=qos_for(topic), retain=False)

    async def _read_loop(self) -> None:
        try:
            async for msg in self._client.messages:
                topic = msg.topic.value
                try:
                    payload = json.loads(msg.payload)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    log.warning("ignoring non-JSON payload on %r", topic)
                    continue
                if not isinstance(payload, dict):
                    log.warning("ignoring non-object payload on %r", topic)
                    continue
                msg_id = payload.get("msg_id")
                if isinstance(msg_id, str) and self._recent.seen_before(msg_id):
                    continue  # duplicate delivery caused by overlapping subscriptions
                await self._dispatcher.dispatch(topic, payload)
        except aiomqtt.MqttError:
            log.exception("MQTT connection lost")


class FakeBus:
    """In-memory bus for unit tests. Delivers synchronously (inside `publish`) and records every message.


    With `strict=True` (default) every published topic must be in the catalog and its payload must
    validate against the model registered for that topic, so wrong topic/model pairs fail the test.
    Handler exceptions propagate to the publisher.
    """

    def __init__(self, *, strict: bool = True) -> None:
        self._dispatcher = _Dispatcher(raise_errors=True)
        self._strict = strict
        self.published: list[tuple[str, Payload]] = []

    async def subscribe(self, pattern: str, handler: Handler) -> None:
        self._dispatcher.add(pattern, handler)

    async def publish(self, topic: str, message: BaseModel) -> None:
        payload: Payload = json.loads(message.model_dump_json())
        if self._strict:
            parse(topic)
            decode(topic, payload)
        self.published.append((topic, payload))
        await self._dispatcher.dispatch(topic, payload)

    def messages(self, pattern: str = "#") -> list[tuple[str, Payload]]:
        """Published messages whose topic matches `pattern`, in publication order."""
        return [(t, p) for t, p in self.published if matches(pattern, t)]

    def clear(self) -> None:
        self.published.clear()
