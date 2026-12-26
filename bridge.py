"""Desktop bridge for running the shared MHR Relay proxy engine."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import io
import json
import logging
import pathlib
import re
import shutil
import tempfile
import threading

from core import adblock
from core.logging_utils import configure as configure_logging
from proxy import mitm

_LOG = collections.deque(maxlen=500)
_LOG_LOCK = threading.Lock()
_CA_LOCK = threading.Lock()


class _Run:
    """State of one start/stop cycle."""

    def __init__(self, previous: _Run | None):
        self.previous = previous
        self.loop: asyncio.AbstractEventLoop | None = None
        self.task: asyncio.Task | None = None
        self.server = None
        self.stop_requested = False
        self.ready = False
        self.closed = threading.Event()


_run_state: _Run | None = None


def _append_logs(lines) -> None:
    with _LOG_LOCK:
        _LOG.extend(line for line in lines if line and line.strip())


class _Buffer:
    def __init__(self, run: _Run):
        self.run = run

    def write(self, text: str) -> int:
        if "HTTP proxy listening" in text and not self.run.stop_requested:
            self.run.ready = True
        _append_logs(text.splitlines())
        return len(text)

    def flush(self) -> None:
        pass



def logs() -> str:
    """Return the recent log buffer without consuming it."""
    with _LOG_LOCK:
        return "\n".join(_LOG)


def drain_logs() -> str:
    """Return and clear new log lines, preventing duplicate UI output."""
    with _LOG_LOCK:
        result = "\n".join(_LOG)
        _LOG.clear()
    return result


def _set_paths(files_dir: str, cache_dir: str) -> None:
    base = pathlib.Path(files_dir)
    cache = pathlib.Path(cache_dir)
    (base / "ca").mkdir(parents=True, exist_ok=True)
    (base / "adblock_cache").mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    mitm.CA_DIR = str(base / "ca")
    mitm.CA_KEY_FILE = str(base / "ca" / "ca.key")
    mitm.CA_CERT_FILE = str(base / "ca" / "ca.crt")
    adblock._CACHE_DIR = base / "adblock_cache"
    tempfile.tempdir = str(cache)


def ca_cert(files_dir: str, cache_dir: str) -> str:
    """Create the CA on first use and return its PEM certificate."""
    _set_paths(files_dir, cache_dir)
    with _CA_LOCK:
        manager = mitm.MITMCertManager()
        try:
            return pathlib.Path(mitm.CA_CERT_FILE).read_text(encoding="ascii")
        finally:
            # This manager is used only to ensure the CA exists; no leaf
            # certificate cache is needed, so avoid leaving a temp folder.
            shutil.rmtree(manager._cert_dir, ignore_errors=True)


def ready() -> bool:
    """True once the local HTTP proxy listener is ready."""
    return _run_state is not None and _run_state.ready


def prepare() -> _Run:
    """Create a new run token before starting its worker thread."""
    global _run_state
    run = _Run(_run_state)
    _run_state = run
    with _LOG_LOCK:
        _LOG.clear()
    return run


def start(run: _Run, config_json: str, files_dir: str, cache_dir: str) -> None:
    """Run the proxy until stop() is requested or startup fails."""
    loop = asyncio.new_event_loop()
    try:
        if run.previous is not None and not run.previous.closed.wait(5.0):
            _append_logs(["Previous proxy session did not finish within 5 seconds; checking port availability."])

        _set_paths(files_dir, cache_dir)
        config = json.loads(config_json)
        if not isinstance(config, dict):
            raise ValueError("Proxy configuration must be a JSON object.")
        config.update(
            mode="apps_script",
            listen_host="127.0.0.1",
            lan_sharing=False,
            socks5_enabled=True,
        )
        config.setdefault("http_port", 8085)
        config.setdefault("socks5_port", 1080)

        configure_logging(config.get("log_level", "INFO"), stream=_Buffer(run))
        asyncio.set_event_loop(loop)
        run.loop = loop
        run.task = loop.create_task(_serve(run, config))
        if run.stop_requested:
            run.task.cancel()
        loop.run_until_complete(run.task)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logging.getLogger("Main").exception("Proxy stopped unexpectedly")
        raise RuntimeError(str(exc)) from exc
    finally:
        run.ready = False
        run.loop = None
        _discard(loop)
        with contextlib.suppress(Exception):
            asyncio.set_event_loop(None)
        run.closed.set()
        if run is _run_state:
            _append_logs(["Stopped."])


async def _serve(run: _Run, config: dict) -> None:
    from proxy.proxy_server import ProxyServer

    server = None
    warm_task = None
    serving_task = None
    try:
        with _CA_LOCK:
            server = run.server = ProxyServer(config)
        # Expose local listeners immediately; relay connection warming runs in parallel.
        server._warmup_before_listen = False
        warm_task = asyncio.create_task(server.fronter._warm_pool(), name="mhr-relay-warmup")
        serving_task = asyncio.create_task(server.start(), name="mhr-proxy-listeners")
        await serving_task
    finally:
        if server is not None:
            _close_listeners(server)
        tasks = [task for task in (serving_task, warm_task) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if server is not None:
            try:
                await asyncio.wait_for(server.stop(), timeout=5.0)
            except asyncio.TimeoutError:
                _append_logs(["Warning: proxy cleanup exceeded 5 seconds."])
            except Exception as exc:
                _append_logs([f"Warning: proxy cleanup error: {exc}"])
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1.5)
            except asyncio.TimeoutError:
                _append_logs(["Warning: background tasks did not stop cleanly."])


def _close_listeners(server) -> None:
    for listener in list(getattr(server, "_servers", ())):
        with contextlib.suppress(Exception):
            listener.close()


def _discard(loop: asyncio.AbstractEventLoop) -> None:
    """Cancel remaining tasks and close the per-session event loop."""
    if loop.is_closed():
        return
    try:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            aggregate = asyncio.gather(*pending, return_exceptions=True)
            try:
                loop.run_until_complete(asyncio.wait_for(aggregate, timeout=1.0))
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass
    finally:
        loop.close()


def stop() -> None:
    """Request a stop without blocking the GUI thread."""
    run = _run_state
    if run is None or run.stop_requested:
        return
    run.stop_requested = True
    run.ready = False
    loop = run.loop
    if loop is None or loop.is_closed():
        return

    def cancel_run() -> None:
        if run.server is not None:
            _close_listeners(run.server)
        if run.task is not None and not run.task.done():
            run.task.cancel()

    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(cancel_run)


def scan(front_domain: str) -> str | None:
    """Run the IP scan, append its output to the app log, and return best IP."""
    from core.google_ip_scanner import scan_sync

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        scan_sync(front_domain)
    report = output.getvalue()
    _append_logs(report.splitlines())
    match = re.search(r'Recommended:\s*Set\s+"google_ip"\s*:\s*"([0-9.]+)"', report)
    if not match:
        return None
    return match.group(1)
