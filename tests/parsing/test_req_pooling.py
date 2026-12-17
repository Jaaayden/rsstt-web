import asyncio
import os
import sys
import tempfile

from aiohttp import web as aioweb
import pytest

if 'src.env' not in sys.modules:
    _CONFIG = tempfile.TemporaryDirectory(prefix='rsstt-parsing-tests-')
    os.environ.update(TOKEN='test', MANAGER='1', MULTIPROCESSING='0')
    _argv = sys.argv
    sys.argv = [sys.argv[0], '-c', _CONFIG.name]
    import src.env  # noqa: F401,E402
    sys.argv = _argv

from src import aio_helper, env  # noqa: E402
from src.web import req  # noqa: E402


async def test_direct_requests_reuse_connection_and_isolate_cookies():
    peers = []
    seen_cookies = []
    call_count = 0

    async def handler(request):
        nonlocal call_count
        call_count += 1
        peers.append(request.transport.get_extra_info('peername'))
        seen_cookies.append(dict(request.cookies))
        resp = aioweb.Response(text=f'body-{call_count}')
        if call_count == 1:
            resp.set_cookie('session', 'secret-cookie')
        return resp

    app = aioweb.Application()
    app.router.add_get('/ok', handler)
    app.router.add_get('/trunc', handler)
    app.router.add_get('/err', lambda _request: aioweb.Response(status=500, text='x' * 2048))
    runner = aioweb.AppRunner(app)
    await runner.setup()
    site = aioweb.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f'http://127.0.0.1:{port}'
    try:
        r1 = await req.get(f'{base}/ok', decode=True, proxy=False)
        r2 = await req.get(f'{base}/ok', decode=True, proxy=False)
        assert r1.status == 200 and r1.content == 'body-1'
        assert r2.status == 200 and r2.content == 'body-2'
        # Both sequential direct reads share the same keep-alive socket and never share cookies.
        assert len(peers) == 2 and peers[0] == peers[1]
        assert seen_cookies == [{}, {}]

        # Partial read (max_size) and non-200 abort transport safely; subsequent requests keep working.
        r3 = await req.get(f'{base}/trunc', max_size=2, proxy=False)
        r4 = await req.get(f'{base}/err', proxy=False)
        r5 = await req.get(f'{base}/ok', decode=True, proxy=False)
        assert r3.status == 200 and len(r3.content) == 2
        assert r4.status == 500 and r4.content is None
        assert r5.status == 200
    finally:
        await req.close_connectors()
        await runner.cleanup()


def test_aio_helper_shutdown_closes_thread_executor_when_single_process(monkeypatch):
    closed = []

    class DummyExecutor:
        def __init__(self, name):
            self.name = name

        def shutdown(self, wait=True):
            closed.append((self.name, wait))

    monkeypatch.setattr(aio_helper, 'aioProcessExecutor', None)
    monkeypatch.setattr(aio_helper, 'aioThreadExecutor', DummyExecutor('thread'))
    aio_helper.shutdown()
    assert closed == [('thread', False)]
