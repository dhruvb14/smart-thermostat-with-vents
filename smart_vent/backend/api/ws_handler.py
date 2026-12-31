# SPDX-License-Identifier: AGPL-3.0-or-later
"""
WebSocket handler for live UI updates.
Clients connect to /ws and receive JSON push events.
"""

from __future__ import annotations

import json
import logging
import weakref

from aiohttp import WSCloseCode, WSMsgType, web

log = logging.getLogger(__name__)


class WSManager:
    """Tracks connected WebSocket clients and broadcasts events to all of them."""

    def __init__(self) -> None:
        self._clients: weakref.WeakSet[web.WebSocketResponse] = weakref.WeakSet()
        # The local port each client connected to, so an HTTP/HTTPS swap of the
        # direct port can close only its own clients (Issue #817).
        self._ports: weakref.WeakKeyDictionary[web.WebSocketResponse, int | None] = (
            weakref.WeakKeyDictionary()
        )

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self._clients.add(ws)
        self._ports[ws] = _local_port(request)
        log.info("WS client connected (total=%d)", len(self._clients))
        try:
            async for msg in ws:
                if msg.type == WSMsgType.ERROR:
                    break
                # Clients don't send commands via WS in this design; ignore
        finally:
            self._clients.discard(ws)
            log.info("WS client disconnected (total=%d)", len(self._clients))
        return ws

    async def close_on_port(self, port: int) -> None:
        """Close the clients connected to *port* so they reconnect.

        Used after the direct port swaps between HTTP and HTTPS; clients on the
        ingress port are untouched, since that port did not change.
        """
        for ws in list(self._clients):
            if self._ports.get(ws) != port:
                continue
            try:
                await ws.close(code=WSCloseCode.GOING_AWAY)
            except Exception:
                log.debug("WS close failed during close_on_port", exc_info=True)

    async def broadcast(self, event_type: str, payload: dict) -> None:
        """Push an event to all connected clients."""
        message = json.dumps({"type": event_type, "data": payload})
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._clients):
            try:
                await ws.send_str(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


def _local_port(request: web.Request) -> int | None:
    transport = request.transport
    sockname = transport.get_extra_info("sockname") if transport is not None else None
    if isinstance(sockname, tuple) and len(sockname) >= 2:
        return int(sockname[1])
    return None
