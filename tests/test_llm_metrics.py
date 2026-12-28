import asyncio
from unittest.mock import patch

import httpx
import pytest

from app import llm_metrics as m


@pytest.mark.parametrize("status,reason", [(200, "ok"), (429, "rate_limit"), (401, "client"), (503, "server")])
def test_response_once(status, reason):
    with patch.object(m, "emit") as emit:
        attempt = m.Attempt()
        response = attempt.response(httpx.Response(status, content=b"data"))
        response.close()
        attempt.finish()
        assert emit.call_count == 1
        assert emit.call_args.args[0] == reason


def test_sync_stream_duration():
    with patch.object(m, "emit") as emit, patch.object(m, "perf_counter", side_effect=[10, 16]):
        response = m.Attempt().response(httpx.Response(200, stream=httpx.ByteStream(b"abc")))
        assert not emit.called
        assert response.read() == b"abc"
        emit.assert_called_once_with("ok", 6)


def test_async_read_error():
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"part"
            raise httpx.ReadTimeout("timeout")

    async def run():
        with patch.object(m, "emit") as emit:
            response = m.Attempt().response(httpx.Response(200, stream=Broken()))
            with pytest.raises(httpx.ReadTimeout):
                await response.aread()
            await response.aclose()
            assert emit.call_count == 1
            assert emit.call_args.args[0] == "timeout"
    asyncio.run(run())


def test_moderation_failure():
    with patch.object(m, "record") as record:
        with pytest.raises(httpx.ConnectError), m.moderation_attempt():
            raise httpx.ConnectError("failure")
        assert record.call_args.args[:2] == ("moderation", "network")


def test_private_socket(monkeypatch):
    async def run():
        with patch.object(m, "record") as record:
            async with m.listen():
                assert m.socket_path
                monkeypatch.setenv("MAI_LLM_SOCKET", m.socket_path)
                m.emit("server", .5)
                for _ in range(50):
                    if record.called:
                        break
                    await asyncio.sleep(.01)
                record.assert_called_once_with("hermes", "server", .5)
            m.emit("ok", 1)
            assert not m.socket_path
    asyncio.run(run())


def test_reject_invalid_datagrams():
    with patch.object(m, "record") as record:
        for data in (b"x", m.PACKET.pack(255, 1), m.PACKET.pack(0, float("inf")), m.PACKET.pack(1, -1)):
            m.receive(data)
        record.assert_not_called()


def test_uvloop_socket(monkeypatch):
    uvloop = pytest.importorskip("uvloop")

    async def run():
        with patch.object(m, "record") as record:
            async with m.listen():
                assert m.socket_path
                monkeypatch.setenv("MAI_LLM_SOCKET", m.socket_path)
                m.emit("ok", .125)
                for _ in range(50):
                    if record.called:
                        break
                    await asyncio.sleep(.01)
                record.assert_called_once_with("hermes", "ok", .125)
    uvloop.run(run())
