"""A WebSocket client for Socket Mode, on the standard library alone (RFC 6455)."""

import base64
import contextlib
import hashlib
import os
import socket
import ssl
import struct
import urllib.parse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

TEXT, CLOSE, PING, PONG = 0x1, 0x8, 0x9, 0xA


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def encode_frame(opcode, payload, mask):
    """One final frame. A client masks every frame it sends; a server sends no mask."""
    head = bytes([0x80 | opcode])
    flag = 0x80 if mask else 0
    n = len(payload)
    if n < 126:
        head += bytes([flag | n])
    elif n < 1 << 16:
        head += bytes([flag | 126]) + struct.pack("!H", n)
    else:
        head += bytes([flag | 127]) + struct.pack("!Q", n)
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + payload


class WebSocket:
    """Reads the socket into its own buffer and takes a frame out only once all of
    it has arrived, so a read that times out loses nothing."""

    def __init__(self, sock, buffer=b""):
        self.sock = sock
        self.buffer = buffer

    @classmethod
    def connect(cls, url, timeout=60):
        """Open a wss:// URL. The timeout bounds each read, so a silent connection is noticed."""
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        raw = socket.create_connection((host, parts.port or 443), timeout=timeout)
        sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        sock.sendall(
            (
                f"GET {target} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        ws = cls(sock)
        try:
            while b"\r\n\r\n" not in ws.buffer:
                ws._receive_more()
        except (OSError, ConnectionError):
            ws.close()
            raise
        head, _, ws.buffer = ws.buffer.partition(b"\r\n\r\n")
        status, *lines = head.decode("latin-1").split("\r\n")
        headers = {}
        for line in lines:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        if status.split()[1:2] != ["101"] or headers.get(
            "sec-websocket-accept"
        ) != accept_key(key):
            ws.close()
            raise ConnectionError("Slack refused the Socket Mode connection")
        return ws

    def _receive_more(self):
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ConnectionError("the connection closed")
        self.buffer += chunk

    def _fill(self, n):
        while len(self.buffer) < n:
            self._receive_more()

    def _frame(self):
        self._fill(2)
        first, second = self.buffer[0], self.buffer[1]
        n = second & 0x7F
        start = 2
        if n == 126:
            self._fill(4)
            (n,) = struct.unpack("!H", self.buffer[2:4])
            start = 4
        elif n == 127:
            self._fill(10)
            (n,) = struct.unpack("!Q", self.buffer[2:10])
            start = 10
        mask_length = 4 if second & 0x80 else 0
        self._fill(start + mask_length + n)
        mask = self.buffer[start : start + mask_length]
        payload = self.buffer[start + mask_length : start + mask_length + n]
        self.buffer = self.buffer[start + mask_length + n :]
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return bool(first & 0x80), first & 0x0F, payload

    def send(self, opcode, payload=b""):
        self.sock.sendall(encode_frame(opcode, payload, os.urandom(4)))

    def send_text(self, text):
        self.send(TEXT, text.encode())

    def receive(self):
        """The next text message, or None once the server closes the connection.

        A read that times out sends a ping; a second one in a row means the
        connection is dead, and raises."""
        message = b""
        pinged = False
        while True:
            try:
                final, opcode, payload = self._frame()
            except TimeoutError:
                if pinged:
                    raise ConnectionError("Slack stopped answering") from None
                self.send(PING)
                pinged = True
                continue
            pinged = False
            if opcode == PING:
                self.send(PONG, payload)
            elif opcode == CLOSE:
                with contextlib.suppress(OSError):
                    self.send(CLOSE, payload[:2])
                return None
            elif opcode != PONG:
                message += payload
                if final:
                    return message.decode("utf-8")

    def close(self):
        with contextlib.suppress(OSError):
            self.sock.close()
