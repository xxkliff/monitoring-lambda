"""Per-attempt LLM timings. Only a fixed outcome code and elapsed seconds cross ACP."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import math
import os
import socket
import struct
import tempfile
from time import perf_counter

import httpx
from prometheus_client import Counter, Histogram

REQUESTS = Counter("mai_llm_requests_total", "Completed LLM attempts", ["source"])
ERRORS = Counter("mai_llm_errors_total", "Failed LLM attempts", ["source", "reason"])
DURATION = Histogram("mai_llm_request_duration_seconds", "Time through response stream close",
                     ["source"], buckets=(.1, .25, .5, 1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600))
OUTCOMES = ("ok", "timeout", "network", "rate_limit", "client", "server", "invalid", "cancelled")
PACKET = struct.Struct("!Bd")
socket_path = ""

for source in ("hermes", "moderation"):
    REQUESTS.labels(source)
    DURATION.labels(source)
    for reason in OUTCOMES[1:]:
        ERRORS.labels(source, reason)


def record(source, reason, elapsed):
    REQUESTS.labels(source).inc()
    DURATION.labels(source).observe(elapsed)
    if reason != "ok":
        ERRORS.labels(source, reason).inc()


def receive(data):
    if len(data) != PACKET.size:
        return
    index, elapsed = PACKET.unpack(data)
    if index < len(OUTCOMES) and math.isfinite(elapsed) and elapsed >= 0:
        record("hermes", OUTCOMES[index], elapsed)


@asynccontextmanager
async def listen():
    global socket_path
    loop = asyncio.get_running_loop()
    with tempfile.TemporaryDirectory(prefix="mai-llm-") as directory:
        path = directory + "/events"
        sock = None

        def read_event():
            try:
                receive(sock.recv(PACKET.size + 1))
            except BlockingIOError:
                pass

        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.setblocking(False)
            sock.bind(path)
            loop.add_reader(sock, read_event)
        except (OSError, AttributeError, NotImplementedError):
            if sock:
                sock.close()
            import logging
            logging.getLogger(__name__).warning("LLM metrics socket unavailable")
            yield
            return
        socket_path = path
        try:
            yield
        finally:
            socket_path = ""
            loop.remove_reader(sock)
            sock.close()


def emit(reason, elapsed):
    path = os.getenv("MAI_LLM_SOCKET")
    if not path:
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(PACKET.pack(OUTCOMES.index(reason), elapsed), path)
    except OSError:
        # A busy or stopped monitor must never block the user request.
        pass


def outcome(exc=None, status=200):
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, httpx.RequestError):
        return "network"
    if status == 429:
        return "rate_limit"
    if status >= 500:
        return "server"
    if status >= 400:
        return "client"
    return "invalid" if exc or status < 200 or status >= 300 else "ok"


@contextmanager
def moderation_attempt():
    start = perf_counter()
    try:
        yield
    except BaseException as exc:
        record("moderation", outcome(exc), perf_counter() - start)
        raise
    else:
        record("moderation", "ok", perf_counter() - start)


class Attempt:
    """One HTTP attempt, including streaming reads, with exactly one terminal result."""
    def __init__(self):
        self.start = perf_counter()
        self.done = False

    def finish(self, exc=None, status=200):
        if not self.done:
            self.done = True
            emit(outcome(exc, status), perf_counter() - self.start)

    def response(self, response):
        if response.is_closed or not response.is_success:
            self.finish(status=response.status_code)
        elif isinstance(response.stream, httpx.AsyncByteStream) and not isinstance(response.stream, httpx.SyncByteStream):
            response.stream = AsyncStream(response.stream, self)
        else:
            response.stream = SyncStream(response.stream, self)
        return response


class SyncStream(httpx.SyncByteStream):
    def __init__(self, stream, attempt):
        self.stream, self.attempt = stream, attempt

    def __iter__(self):
        try:
            yield from self.stream
        except BaseException as exc:
            self.attempt.finish(exc)
            raise
        self.attempt.finish()

    def close(self):
        self.attempt.finish()
        self.stream.close()


class AsyncStream(httpx.AsyncByteStream):
    def __init__(self, stream, attempt):
        self.stream, self.attempt = stream, attempt

    async def __aiter__(self):
        try:
            async for data in self.stream:
                yield data
        except BaseException as exc:
            self.attempt.finish(exc)
            raise
        self.attempt.finish()

    async def aclose(self):
        self.attempt.finish()
        await self.stream.aclose()
