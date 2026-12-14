"""anywidget integration (§33.3): one widget implementation covers Jupyter,
JupyterLab, VS Code, Colab, and Marimo, with a binary comm channel — spec as
JSON, data as raw buffers, never base64/JSON numbers (§29 Jupyter row).

The JS render client ships inside the wheel as a static asset — versioned,
no CDN (§33.2, airgapped notebooks).
"""

from __future__ import annotations

import asyncio
import base64
import functools
import gzip
import hashlib
import json
import math
import pathlib
import re
import struct
import threading
import time
import zlib
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any, NamedTuple

import anywidget
import traitlets

# Selection lives in figure.py (it's the on_select payload and has no widget
# dependency); re-exported here for backward compatibility.
from ._figure import Selection
from .channel import ChannelCallbacks, handle_message

if TYPE_CHECKING:
    from ._figure import Figure

_STATIC = pathlib.Path(__file__).parent / "static"

__all__ = ["FigureWidget", "Selection", "bundled_js"]


# The generated inline Rust/WASM artifact (`js/package-wasm.mjs`) is one line:
# the uncompressed module's digest and length, its gzip bytes as base64
# (#1131), and the classic Blob worker source. The widget ships the gzip
# bytes, not this script.
_INLINE_WASM_ARTIFACT = re.compile(
    r'globalThis\.__xygInlineWasm=\{sha256:("[0-9a-f]{64}"),bytes:([1-9][0-9]*),encoding:"gzip",'
    r'base64:("[A-Za-z0-9+/=]+"),classicWorkerSource:(".*")\};\s*\Z',
    re.S,
)
_INLINE_WASM_REQUEST = "xyg_inline_wasm_request"
_INLINE_WASM_REPLY = "xyg_inline_wasm"


# The kernel serves the ~0.79 MB gzip module at most once per page per this many
# seconds, across all widgets. The browser names its page with a random nonce
# (`page`), so a busy kernel answering N queued requests from one page sends
# the module once and throttled replies (`retry_after`) to the rest, while a
# reload or another tab (a new nonce) is served at once. Requests without a
# usable nonce share one kernel-wide key, and at most `_INLINE_WASM_MAX_SERVES`
# pages are served per window, so a looping client (with or without fresh
# nonces) cannot make the kernel resend the module without bound. Each comm
# message, module or throttled reply, reaches every frontend connected to the
# kernel.
_INLINE_WASM_RESERVE_SECONDS = 10.0
# At most this many module serves (distinct pages) per window, kernel-wide.
_INLINE_WASM_MAX_SERVES = 8
_INLINE_WASM_PAGE = re.compile(r"[0-9a-f]{16,64}\Z")
_inline_wasm_served: dict[str, float] = {}
_inline_wasm_lock = threading.Lock()


class _InlineWasmArtifact(NamedTuple):
    digest: str  # artifact digest: module digest + worker source
    gzip: bytes  # the gzip-compressed module, exactly as embedded
    module_sha256: str  # SHA-256 of the uncompressed module
    module_bytes: int  # length of the uncompressed module
    worker: str  # classic Blob worker source


@functools.lru_cache(maxsize=1)
def _inline_wasm_artifact() -> _InlineWasmArtifact | None:
    """The verified inline tick artifact, or None.

    #1123: the comm-backed widget resolves Rust/WASM ticks through the same
    embedded inline worker as a self-contained export. The artifact digest
    covers the module digest and the worker source, so two XYG builds that
    share a module but not a worker never share a browser cache entry. #1131:
    the module is embedded gzip-compressed; it is inflated once here (cached)
    and must match the header's length and SHA-256 before it is ever served.
    A source checkout without the wasm32 artifact, a malformed or older-format
    artifact, or one whose bytes do not match its header yields None and the
    widget keeps failing closed for ticks.
    """
    from .export import _bundled_js

    try:
        source = _bundled_js("xyg-wasm-inline")
    except FileNotFoundError:
        return None
    body = source.split("\n", 1)[1] if source.startswith("/*") else source
    match = _INLINE_WASM_ARTIFACT.match(body)
    if match is None:
        return None
    try:
        digest = json.loads(match.group(1))
        length = int(match.group(2))
        encoded = json.loads(match.group(3))
        worker = json.loads(match.group(4))
        compressed = base64.b64decode(encoded, validate=True)
        module = gzip.decompress(compressed)
    except (ValueError, OSError, EOFError, zlib.error):  # JSON, base64, gzip
        return None
    if (
        not isinstance(worker, str)
        or not worker
        or len(module) != length
        or hashlib.sha256(module).hexdigest() != digest
    ):
        return None
    artifact = hashlib.sha256(
        b"xyg-inline-wasm\0" + digest.encode() + b"\0" + worker.encode("utf-8")
    ).hexdigest()
    return _InlineWasmArtifact(artifact, compressed, digest, length, worker)


def _reply_inline_wasm(widget: Any, content: Any) -> bool:
    """Answer one tick-artifact request; True when `content` was one.

    The browser asks once per page (keyed by artifact digest, shared by every
    widget model there), so the ~0.79 MB gzip module crosses the comm as one
    raw binary frame on first use instead of riding every widget's synced state.
    Repeat requests from one page (any widget) within
    `_INLINE_WASM_RESERVE_SECONDS` get a module-less throttled reply with
    `retry_after` seconds.
    """
    if not isinstance(content, dict) or content.get("type") != _INLINE_WASM_REQUEST:
        return False
    artifact = _inline_wasm_artifact()
    if artifact is None or content.get("sha256") != artifact.digest:
        widget.send({"type": _INLINE_WASM_REPLY, "sha256": None})
        return True
    page = content.get("page")
    key = page if isinstance(page, str) and _INLINE_WASM_PAGE.match(page) else ""
    now = time.monotonic()
    with _inline_wasm_lock:
        for stale in [
            k for k, t in _inline_wasm_served.items() if now - t >= _INLINE_WASM_RESERVE_SECONDS
        ]:
            del _inline_wasm_served[stale]
        served = _inline_wasm_served.get(key)
        if served is None and len(_inline_wasm_served) >= _INLINE_WASM_MAX_SERVES:
            # Too many distinct pages this window: wait for the oldest to expire.
            served = min(_inline_wasm_served.values())
        if served is None:
            # Reserve the slot before sending so a concurrent request for this
            # page (or past the cap) is throttled rather than served twice.
            _inline_wasm_served[key] = now
    if served is not None:
        # This page was served moments ago (or the kernel-wide cap is reached):
        # a small control reply naming when to ask again, rather than silence.
        widget.send(
            {
                "type": _INLINE_WASM_REPLY,
                "sha256": artifact.digest,
                "throttled": True,
                "retry_after": max(0.001, round(_INLINE_WASM_RESERVE_SECONDS - (now - served), 3)),
            }
        )
        return True
    try:
        # One binary buffer: the gzip bytes. The worker inflates them and
        # checks `bytes`/`module_sha256` exactly as for the embedded artifact.
        widget.send(
            {
                "type": _INLINE_WASM_REPLY,
                "sha256": artifact.digest,
                "encoding": "gzip",
                "bytes": artifact.module_bytes,
                "module_sha256": artifact.module_sha256,
                "worker": artifact.worker,
            },
            buffers=[memoryview(artifact.gzip)],
        )
    except BaseException:
        # A failed send releases its reservation so the page stays retryable.
        with _inline_wasm_lock:
            if _inline_wasm_served.get(key) == now:
                del _inline_wasm_served[key]
        raise
    return True


def bundled_js(which: str = "widget") -> str:
    """Read a bundled client build ("widget" ESM or "standalone" IIFE)."""
    name = "index.js" if which == "widget" else "standalone.js"
    path = _STATIC / name
    if not path.exists():
        raise FileNotFoundError(
            f"{path} missing — the JS render client was not bundled into this "
            "install. The bundle is a generated artifact (not committed to git); "
            "a published wheel/sdist ships it prebuilt. From a source checkout, "
            "build it once with `npm ci && node js/build.mjs`."
        )
    return path.read_text(encoding="utf-8")


class FigureWidget(anywidget.AnyWidget):
    """The live notebook widget host: a data-less JSON spec plus raw binary
    column buffers, rendered by the shipped ES module."""

    _esm = _STATIC / "index.js"

    # Data-less spec (§9) — tiny JSON, sync'd as a trait.
    spec = traitlets.Dict().tag(sync=True)
    # Encoded columns — raw binary, never JSON. First paint and streaming
    # append both ship the split layout: a list of per-column memoryviews,
    # each transported as its own binary comm frame with no join copy (§29).
    # The trait stays Any so the client picks the layout from
    # `spec.buffer_layout`, not the trait shape (older saved outputs may
    # still hold a packed blob).
    buffers = traitlets.Any().tag(sync=True)
    # Digest of the inline Rust/WASM tick artifact this kernel can serve on
    # request (#1123), or "" when it has none or hosted `wasm_ticks` are set.
    # Kept off `spec` so appends and chunked frames cannot drop it.
    _inline_wasm = traitlets.Unicode("").tag(sync=True)

    def __init__(
        self,
        figure: "Figure | None",
        *,
        on_hover: Any = None,
        on_click: Any = None,
        on_brush: Any = None,
        on_select: Any = None,
        on_view_change: Any = None,
        on_animation_start: Any = None,
        on_animation_end: Any = None,
        wasm_ticks: Any = None,
        **kwargs: Any,
    ) -> None:
        self._chunked_binding = None
        self._figure: Any = figure
        self._callbacks = ChannelCallbacks(
            on_hover=on_hover,
            on_click=on_click,
            on_brush=on_brush,
            on_select=on_select,
            on_view_change=on_view_change,
            on_animation_start=on_animation_start,
            on_animation_end=on_animation_end,
        )
        if figure is None:
            spec: dict[str, Any] = {"graph_host": True}
            bufs = []
        else:
            spec, bufs = figure.build_payload_split()
        self._configure_transport(spec)
        if wasm_ticks is not None:
            from .export import resolve_wasm_tick_assets

            spec["wasm_ticks"] = resolve_wasm_tick_assets(wasm_ticks)
            inline_digest = ""
        else:
            artifact = _inline_wasm_artifact()
            inline_digest = artifact.digest if artifact is not None else ""
        super().__init__(spec=spec, buffers=bufs, _inline_wasm=inline_digest, **kwargs)
        self.on_msg(self._on_custom_msg)
        source = getattr(figure, "_chunked_live", None)
        if source is not None:
            from ._chunked_live import ChunkedWidgetBinding

            try:
                self._chunked_binding = ChunkedWidgetBinding(self, *source)
            except BaseException:
                self.close()
                raise

    def close(self) -> None:
        binding = getattr(self, "_chunked_binding", None)
        if binding is not None:
            binding.close()
        super().close()

    async def when_idle(self):
        """Wait for the latest chunked intent and real painter acknowledgement."""
        if self._chunked_binding is not None:
            await self._chunked_binding.when_idle()

    def _configure_transport(self, spec: dict[str, Any]) -> None:
        """Attach private subscriptions without changing browser behavior."""
        if hasattr(self._figure, "_chunked_row_ids"):
            spec["interaction"] = {
                **spec.get("interaction", {}),
                **{
                    name: True
                    for name in ("hover", "click", "select")
                    if getattr(self._callbacks, "on_" + name) is not None
                },
            }
            spec["chunked"] = {"frame": self._figure._chunked_generation}
        if self._callbacks.on_view_change is not None or hasattr(self._figure, "_chunked_live"):
            spec["interaction"] = {
                **spec.get("interaction", {}),
                "_transport_view_change": True,
            }

    def append(
        self,
        trace_id: int,
        x: Any,
        y: Any,
        *,
        color: Any = None,
        size: Any = None,
        stroke: Any = None,
        opacity: Any = None,
        alpha: Any = None,
        stroke_width: Any = None,
        symbol: Any = None,
    ) -> None:
        """Streaming append: extend a trace's data and push the refresh to the
        client.

        The refresh is the trait update itself: one comm message carrying the
        fresh spec plus split-layout buffers, which the client applies when
        `spec.append.seq` advances — and which doubles as the notebook-reopen
        state. The payload crosses the wire exactly once per tick; there is no
        separate custom-message send."""
        if self._chunked_binding is not None:
            raise ValueError("chunked chart data is owned by its immutable artifact")
        msg, buffers = self._figure.append(
            trace_id,
            x,
            y,
            color=color,
            size=size,
            stroke=stroke,
            opacity=opacity,
            alpha=alpha,
            stroke_width=stroke_width,
            symbol=symbol,
        )
        self._configure_transport(msg["spec"])
        with self.hold_sync():
            self.spec = msg["spec"]
            self.buffers = buffers

    # -- programmatic view state (spec/design/view-state.md §5.1) ------------

    def set_view(
        self,
        ranges: Any = None,
        *,
        animate: bool = True,
        history: bool = True,
    ) -> None:
        """Apply a partial per-axis ranges patch through the client's single
        clamped mutation path (merge-patch: absent axes are untouched)."""
        msg = self._figure.state_patch_message(ranges=ranges, animate=animate, history=history)
        self.send(msg)

    def reset_view(self, axes: Any = None) -> None:
        """Navigate to the home ranges (None = the configured reset_axes)."""
        self.send(self._figure.view_nav_message(axes))

    def select(
        self,
        *,
        range: Any = None,
        polygon: Any = None,
        rows: Any = None,
        history: bool = True,
    ) -> None:
        """Programmatic selection. Geometric forms (`range=`/`polygon=`) ship
        to the client and resolve exactly like a gesture; `rows=` resolves
        kernel-side into mask buffers and is non-durable (history is ignored
        for it, and `view_state()` reports only the opaque rows marker)."""
        if rows is not None:
            if range is not None or polygon is not None:
                raise ValueError("pass rows= alone, or range=/polygon= without rows=")
            msg, buffers = self._figure.selection_rows_message(rows)
            self._figure._record_selection({"rows": True})
            self.send(msg, buffers=buffers)
            return
        selection = self._figure._validated_state_selection(range=range, polygon=polygon)
        if selection is None:
            raise ValueError("select() needs range=, polygon=, or rows=")
        self.send(self._figure.state_patch_message(selection=selection, history=history))

    def clear_selection(self) -> None:
        """Clear any selection (durable: history records it)."""
        self.send(self._figure.state_patch_message(selection=None))

    def view_state(self) -> dict[str, Any]:
        """Last committed durable view state (kernel-side cache, §5.1)."""
        return self._figure.view_state()

    def _on_custom_msg(self, widget: Any, content: Any, msg_buffers: Any) -> None:
        # All dispatch and callback semantics live in channel.handle_message
        # (wire-protocol.md) — this widget only owns the anywidget comm send.
        if _reply_inline_wasm(self, content):
            return
        if self._chunked_binding is not None and self._chunked_binding.message(content):
            return
        reply = handle_message(self._figure, content, msg_buffers, callbacks=self._callbacks)
        if reply is not None:
            msg, buffers = reply
            if self._chunked_binding is not None:
                msg["chunked_frame"] = self._figure._chunked_generation
            self.send(msg, buffers=buffers)


class GeoWidget(anywidget.AnyWidget):
    """Binary native geographic frame transport with release acknowledgements."""

    _esm = _STATIC / "index.js"
    spec = traitlets.Dict().tag(sync=True)
    buffers = traitlets.Any().tag(sync=True)

    def __init__(self, adapter, **kwargs):
        self._adapter = adapter
        self._close_requested = False
        self._geo_binding = None
        self._geo_mount = None
        self._geo_loop = None
        self._geo_rpc_queue = []
        self._geo_rpc_task = None
        self._geo_rpc_active = False
        self._geo_notify_lock = threading.Lock()
        self._geo_notify_pending = 0
        self._geo_updates = {}
        self._geo_update_serial = 0
        super().__init__(spec={"geo_host": True}, buffers=[], **kwargs)
        self.on_msg(self._on_geo_message)

    def bind_temporal(self, controller, mode="cursor"):
        """Bind native time to this mounted painter; enables serialized executor RPC."""
        from ._geo_temporal import MountedGeoTemporalBinding

        binding = MountedGeoTemporalBinding(self, controller, mode)
        self._geo_binding = binding
        return binding

    def _enable_geo_executor(self, loop):
        if self._geo_loop is not None and self._geo_loop is not loop:
            raise RuntimeError("geographic widget belongs to another event loop")
        self._geo_loop = loop

    def update(
        self, *, operation, args, sequence, camera_revision, time_revision, state_revision, time
    ):
        """Return a Future settled after visual commit and exact retirement ACK."""
        if self._close_requested:
            raise RuntimeError("geographic widget disposed")
        if len(self._geo_updates) >= 16:
            raise RuntimeError("geographic widget update queue is full")
        args = tuple(args)
        if (
            type(operation) is not int
            or not 0 <= operation <= 9
            or len(args) > 5
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in args)
        ):
            raise ValueError("invalid camera authoring")
        revisions = (sequence, camera_revision, time_revision, state_revision)
        if any(type(n) is not int or not 0 <= n < 1 << 64 for n in revisions):
            raise ValueError("exact u64 revisions required")
        kind = time.get("kind")
        allowed = {"kind"} | (
            {"instant"} if kind == 1 else {"start", "end"} if kind == 2 else set()
        )
        if type(kind) is not int or kind not in (0, 1, 2) or set(time) != allowed:
            raise ValueError("invalid signed time authoring")
        start = time["instant"] if kind == 1 else time["start"] if kind == 2 else 0
        end = time["end"] if kind == 2 else 0
        if any(type(n) is not int or not -(1 << 63) <= n < 1 << 63 for n in (start, end)):
            raise ValueError("exact i64 time required")
        packet = bytearray(128)
        struct.pack_into(
            "<4sIII4QI4x5d2q",
            packet,
            0,
            b"XYHU",
            1,
            operation,
            len(args),
            *revisions,
            kind,
            *(args + (0,) * (5 - len(args))),
            start,
            end,
        )
        self._geo_update_serial += 1
        request = f"update:{self._geo_update_serial}"
        future = Future()
        self._geo_updates[request] = future
        try:
            self.send({"type": "geo_host_update", "request": request}, buffers=[bytes(packet)])
        except BaseException:
            self._geo_updates.pop(request, None)
            raise
        return future

    def _on_geo_message(self, widget, content, msg_buffers):
        if self._geo_loop is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not self._geo_loop:
                # Newer notebook kernels can dispatch comms on a separate loop.
                # Admit before copying, and wake the owning loop explicitly.
                if len(msg_buffers) > 1 or any(memoryview(b).nbytes > 256 for b in msg_buffers):
                    self.send(
                        dict(
                            type="geo_host",
                            request=content.get("request"),
                            error="invalid geographic notification attachment",
                        )
                    )
                    return
                with self._geo_notify_lock:
                    admitted = self._geo_notify_pending < 16
                    if admitted:
                        self._geo_notify_pending += 1
                if not admitted:
                    self.send(
                        dict(
                            type="geo_host",
                            request=content.get("request"),
                            error="geographic notification queue is full",
                        )
                    )
                    return
                try:
                    self._geo_loop.call_soon_threadsafe(
                        self._deliver_geo_message, dict(content), [bytes(b) for b in msg_buffers]
                    )
                except BaseException:
                    with self._geo_notify_lock:
                        self._geo_notify_pending -= 1
                    raise
                return
        if isinstance(content, dict) and content.get("type") == "geo_host_ready":
            mount = content.get("mount")
            if isinstance(mount, str) and mount == self._adapter._mount:
                self._geo_mount = mount
                if self._geo_binding is not None:
                    self._geo_binding._schedule()
            return
        if isinstance(content, dict) and content.get("type") == "geo_host_temporal_done":
            if self._geo_binding is not None:
                self._geo_binding._message(content)
            return
        if isinstance(content, dict) and content.get("type") == "geo_host_updated":
            future = self._geo_updates.pop(content.get("request"), None)
            if future is not None and not future.done():
                if isinstance(content.get("error"), str):
                    future.set_exception(RuntimeError(content["error"]))
                else:
                    future.set_result(None)
            return
        if self._geo_loop is not None:
            if len(self._geo_rpc_queue) + self._geo_rpc_active >= 16:
                self.send(
                    dict(
                        type="geo_host",
                        request=content.get("request"),
                        error="geographic widget RPC queue is full",
                    )
                )
                return
            if len(msg_buffers) != 1 or not 32 <= len(msg_buffers[0]) <= 256:
                self.send(
                    dict(
                        type="geo_host",
                        request=content.get("request"),
                        error="invalid geographic RPC attachment",
                    )
                )
                return
            self._geo_rpc_queue.append((dict(content), [bytes(msg_buffers[0])]))
            self._start_geo_rpc()
            return
        self._geo_reply(self._adapter.handle_host_message(content, msg_buffers), content)

    def _deliver_geo_message(self, content, buffers):
        with self._geo_notify_lock:
            self._geo_notify_pending -= 1
        self._on_geo_message(self, content, buffers)

    def _start_geo_rpc(self):
        loop = self._geo_loop
        assert loop is not None
        if self._geo_rpc_task is None or self._geo_rpc_task.done():
            self._geo_rpc_task = loop.create_task(self._drain_geo_rpc())

    async def _drain_geo_rpc(self):
        from ._geoscale import _settle

        loop = self._geo_loop
        assert loop is not None
        interrupted = False
        while self._geo_rpc_queue:
            content, buffers = self._geo_rpc_queue.pop(0)
            self._geo_rpc_active = True
            try:
                if content is None:
                    worker = loop.run_in_executor(None, self._adapter.close)
                    _, cancelled = await _settle(worker)
                else:
                    worker = loop.run_in_executor(
                        None, self._adapter.handle_host_message, content, buffers
                    )
                    reply, cancelled = await _settle(worker)
                    self._geo_reply(reply, content)
            finally:
                self._geo_rpc_active = False
            interrupted |= cancelled
        if self._close_requested and not self._adapter.mounted:
            super().close()
        if interrupted:
            raise asyncio.CancelledError

    def _geo_reply(self, reply, content):
        if reply is not None:
            message, buffers = reply
            self.send(message, buffers=buffers)
        if content.get("mount") == self._geo_mount and not self._adapter.mounted:
            mount, self._geo_mount = self._geo_mount, None
            if self._geo_binding is not None:
                self._geo_binding._released(mount)
        if self._close_requested and not self._adapter.mounted:
            super().close()

    def close(self):
        adapter = getattr(self, "_adapter", None)
        if adapter is None:
            return super().close()
        if self._geo_loop is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not self._geo_loop:
                if not self._geo_loop.is_closed():
                    self._geo_loop.call_soon_threadsafe(self.close)
                return
            if self._close_requested:
                task = self._geo_rpc_task
                if task is None or not task.done():
                    return
                if not task.cancelled() and task.exception() is None:
                    return
        self._close_requested = True
        if self._geo_binding is not None:
            self._geo_binding._close_from_host()
        for future in self._geo_updates.values():
            if not future.done():
                future.set_exception(RuntimeError("geographic widget disposed"))
        self._geo_updates.clear()
        if self._geo_loop is not None:
            self._geo_rpc_queue.append((None, None))
            self._start_geo_rpc()
            self.send({"type": "geo_host_close"})
            return
        adapter.close()
        if adapter.mounted:
            self.send({"type": "geo_host_close"})
        else:
            super().close()
