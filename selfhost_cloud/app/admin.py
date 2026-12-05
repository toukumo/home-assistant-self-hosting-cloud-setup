"""Check that an ingress request comes from a Home Assistant administrator.

panel_admin only hides the sidebar entry. Core before 2026.12 (and older
Supervisors) let any signed-in user open an ingress session, so every action
also needs the X-Remote-User-Id that Supervisor ingress sets from the session
(it drops client-sent X-Remote-User-* headers) to name an admin. The user list
comes from Core's config/auth/list over the Supervisor Core WebSocket proxy.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import struct
import threading
import time

WEBSOCKET_LIMIT = 4 * 1024 * 1024
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
USER_ID = re.compile(r"[0-9a-f]{32}")
CACHE_SECONDS = 30


def parse_object(data: bytes) -> dict:
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def websocket_command(connection, token, command, host='supervisor'):
    """Authenticate on a connected socket and return one command's result."""
    key=base64.b64encode(secrets.token_bytes(16)).decode()
    connection.sendall(('GET /core/websocket HTTP/1.1\r\nHost: '+host+'\r\nUpgrade: websocket\r\n'
                        'Connection: Upgrade\r\nSec-WebSocket-Key: '+key+'\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
    stream=connection.makefile('rb')
    status=stream.readline(1025).split()
    if len(status)<2 or status[1]!=b'101':raise ValueError('WebSocket upgrade refused')
    accept=None
    for _ in range(100):
        line=stream.readline(8193)
        if line in (b'\r\n',b'\n',b''):break
        name,_,value=line.decode('latin-1').partition(':')
        if name.strip().lower()=='sec-websocket-accept':accept=value.strip()
    else:raise ValueError('Too many WebSocket headers')
    if accept!=base64.b64encode(hashlib.sha1((key+WEBSOCKET_GUID).encode()).digest()).decode():
        raise ValueError('Invalid WebSocket upgrade')
    def exact(size):
        data=stream.read(size)
        if len(data)!=size:raise ValueError('WebSocket closed')
        return data
    def send(opcode,payload):
        # Client frames must be masked (RFC 6455 section 5.3).
        mask=secrets.token_bytes(4);size=len(payload)
        if size<126:head=bytes([0x80|opcode,0x80|size])
        elif size<65536:head=bytes([0x80|opcode,0x80|126])+struct.pack('!H',size)
        else:head=bytes([0x80|opcode,0x80|127])+struct.pack('!Q',size)
        connection.sendall(head+mask+bytes(b^mask[i%4] for i,b in enumerate(payload)))
    def receive():
        message=b''
        while True:
            first,second=exact(2)
            if second&0x80:raise ValueError('Masked server frame')
            opcode,size=first&0x0f,second&0x7f
            if size==126:size=struct.unpack('!H',exact(2))[0]
            elif size==127:size=struct.unpack('!Q',exact(8))[0]
            if len(message)+size>WEBSOCKET_LIMIT:raise ValueError('WebSocket message too large')
            payload=exact(size)
            if opcode==0x9:send(0xA,payload);continue
            if opcode==0xA:continue
            if opcode==0x8:raise ValueError('WebSocket closed')
            if opcode not in (0x0,0x1):raise ValueError('Unexpected WebSocket frame')
            message+=payload
            if first&0x80:return parse_object(message)
    if receive().get('type')!='auth_required':raise ValueError('Unexpected WebSocket greeting')
    send(0x1,json.dumps({'type':'auth','access_token':token}).encode())
    if receive().get('type')!='auth_ok':raise ValueError('Core WebSocket authentication failed')
    send(0x1,json.dumps(dict(command,id=1)).encode())
    for _ in range(100):
        reply=receive()
        if reply.get('id')==1 and reply.get('type')=='result':
            if reply.get('success') is not True:raise ValueError('Core command failed')
            return reply.get('result')
    raise ValueError('No Core command result')


def is_admin(users, user_id):
    """Match Home Assistant's User.is_admin: an owner or a system-admin member."""
    if not isinstance(user_id,str) or not USER_ID.fullmatch(user_id) or not isinstance(users,list):return False
    for user in users:
        if isinstance(user,dict) and user.get('id')==user_id:
            groups=user.get('group_ids')
            return (user.get('is_active') is True and user.get('system_generated') is not True
                    and (user.get('is_owner') is True or (isinstance(groups,list) and 'system-admin' in groups)))
    return False


class AdminCheck:
    """Answer "is this ingress user an admin?", caching the user list briefly."""

    def __init__(self, lookup=None) -> None:
        self._lookup = lookup or self._users
        self._lock = threading.Lock()
        self._users_at = 0.0
        self._cached: list | None = None

    @staticmethod
    def _users() -> list:
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            raise RuntimeError("Supervisor authentication unavailable")
        with socket.create_connection(("supervisor", 80), timeout=30) as connection:
            return websocket_command(connection, token, {"type": "config/auth/list"})

    def allowed(self, user_ids: list) -> bool:
        # Exactly one header, as Supervisor ingress sends it; a missing header
        # or any lookup failure refuses.
        if len(user_ids) != 1 or not USER_ID.fullmatch(user_ids[0] or ""):
            return False
        with self._lock:
            try:
                if self._cached is None or time.monotonic() - self._users_at > CACHE_SECONDS:
                    self._cached, self._users_at = self._lookup(), time.monotonic()
                if is_admin(self._cached, user_ids[0]):
                    return True
                # A user made admin a moment ago: look once more before refusing.
                if time.monotonic() - self._users_at > 2:
                    self._cached, self._users_at = self._lookup(), time.monotonic()
                    return is_admin(self._cached, user_ids[0])
                return False
            except Exception:  # noqa: BLE001 - refuse when the user cannot be checked
                self._cached = None
                return False
