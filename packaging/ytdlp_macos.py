"""yt-dlp inside the macOS package's sandbox (scripts/link_sandbox_macos.py, #10800).

The sandbox lets it start no program and reach only one UNIX socket. This makes yt-dlp ask for what
it needs: a helper program from the supervisor, and every connection from the egress proxy. Nothing
here protects anything. Without it, yt-dlp just could not work.
"""
import json
import os
import socket
import struct
import subprocess

_system_socket = socket.socket


def install(channel_number: int, egress: str) -> None:
    channel = _system_socket(fileno=channel_number)

    def received(size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            part = channel.recv(size - len(data))
            if not part:
                raise OSError("the supervisor is gone")
            data += part
        return bytes(data)

    def ask(words: list) -> dict:
        body = json.dumps(words).encode("ascii")
        channel.sendall(struct.pack(">I", len(body)) + body)
        return json.loads(received(struct.unpack(">I", received(4))[0]))

    class Socket(_system_socket):
        def setsockopt(self, level, *rest):
            """yt-dlp sets TCP options on the connection to its proxy, which here has none."""
            if self.family == socket.AF_UNIX and level == socket.IPPROTO_TCP:
                return None
            return super().setsockopt(level, *rest)

    def addresses(host, _port, *_args, **_kwargs):
        if host != "proxy.invalid":
            raise socket.gaierror(socket.EAI_NONAME, "only the proxy has an address here")
        return [(socket.AF_UNIX, socket.SOCK_STREAM, 0, "", egress)]

    class Popen(subprocess.Popen):
        """A helper that has already finished when this returns. A refused one looks like one not installed."""

        def __init__(self, args, *_rest, text=None, encoding=None, errors=None, universal_newlines=None, **_more):
            self.args, self.returncode, self.pid = args, None, 0
            self.stdin = self.stdout = self.stderr = None
            self._as_text = bool(text or encoding or errors or universal_newlines)
            self._answer = ask([str(word) for word in args])
            if "refused" in self._answer:
                raise FileNotFoundError(2, self._answer["refused"], str(args[0]))

        def communicate(self, input=None, timeout=None):
            self.returncode = self._answer["code"]
            found = self._answer["out"], self._answer["err"]
            return found if self._as_text else tuple(text.encode("utf-8") for text in found)

        def poll(self):
            self.returncode = self._answer["code"]
            return self.returncode

        def wait(self, timeout=None):
            return self.poll()

        def kill(self):
            pass

        terminate = kill

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def __del__(self, *_args):
            pass
    socket.socket, socket.getaddrinfo, subprocess.Popen = Socket, addresses, Popen


def install_if_confined() -> None:
    channel, egress = (os.environ.pop(name, "") for name in ("SC_LINK_CHANNEL", "SC_LINK_EGRESS"))
    if channel and egress:
        install(int(channel), egress)
