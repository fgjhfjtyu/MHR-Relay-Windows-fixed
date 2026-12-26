import asyncio
import sys
import types

import bridge


def test_log_buffer_can_be_drained_without_duplicates():
    bridge.prepare()
    bridge._append_logs(["one", "two"])
    assert bridge.drain_logs() == "one\ntwo"
    assert bridge.drain_logs() == ""


def test_scan_returns_recommended_ip(monkeypatch):
    module = types.ModuleType("core.google_ip_scanner")

    def fake_scan(domain):
        assert domain == "www.google.com"
        print('Recommended: Set "google_ip": "216.239.38.121" in config.json')
        return True

    module.scan_sync = fake_scan
    monkeypatch.setitem(sys.modules, "core.google_ip_scanner", module)
    assert bridge.scan("www.google.com") == "216.239.38.121"
    assert "Recommended" in bridge.drain_logs()


def test_cancelled_server_is_cleaned_up(monkeypatch):
    import proxy.proxy_server as proxy_server

    state = {"stopped": False}

    class FakeFronter:
        async def _warm_pool(self):
            await asyncio.Event().wait()

    class FakeServer:
        def __init__(self, config):
            self.fronter = FakeFronter()
            self._servers = []

        async def start(self):
            await asyncio.Event().wait()

        async def stop(self):
            state["stopped"] = True

    monkeypatch.setattr(proxy_server, "ProxyServer", FakeServer)

    async def scenario():
        run = bridge._Run(None)
        task = asyncio.create_task(bridge._serve(run, {}))
        await asyncio.sleep(0)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
    assert state["stopped"] is True
