"""ComfyUI REST + WebSocket client with API-format workflow injection,
/object_info schema check, WS-first correlation, /history polling fallback,
and path-traversal-safe /view artifact download."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import websockets

from ..config import Settings
from ..manifest import atomic_write_bytes

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, str], Awaitable[None]]

_OOM_MARKERS = (
    "out of memory",
    "cuda out of memory",
    "allocation on device",
    "outofmemoryerror",
    "cublas_status_alloc_failed",
)


class ComfyOomError(RuntimeError):
    """Raised when ComfyUI fails due to CUDA/VRAM exhaustion."""


class ComfyTimeoutError(RuntimeError):
    """Raised on per-shot wall-clock timeout (catches WDDM sysmem fallback stalls!)."""


class ComfyCancelledError(RuntimeError):
    """Raised when a job is cancelled by the user."""


@dataclass(frozen=True)
class WorkflowTemplate:
    name: str
    graph: dict[str, Any]
    bindings: dict[str, list[str]]
    output_node_id: str
    output_kind: str
    workflow_version: str


def load_workflow_template(workflows_dir: Path, name: str) -> WorkflowTemplate:
    graph_path = workflows_dir / f"{name}.json"
    bind_path = workflows_dir / f"{name}.bindings.json"
    if not graph_path.exists() or not bind_path.exists():
        raise FileNotFoundError(f"Workflow template or bindings missing: {name}")
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    bind = json.loads(bind_path.read_text(encoding="utf-8"))
    if "nodes" in graph and isinstance(graph["nodes"], list):
        raise ValueError(f"Workflow {name}.json must be exported in ComfyUI API format, not UI graph format.")
    return WorkflowTemplate(
        name=name,
        graph=graph,
        bindings=bind["params"],
        output_node_id=str(bind["output_node_id"]),
        output_kind=str(bind["output_kind"]),
        workflow_version=str(bind.get("workflow_version", "1.0.0")),
    )


def inject_workflow_params(template: WorkflowTemplate, params: dict[str, Any]) -> dict[str, Any]:
    """Return a deep-copied API graph with logical params injected cleanly (never mutates template)."""
    graph = copy.deepcopy(template.graph)
    for key, value in params.items():
        if value is None:
            continue
        target = template.bindings.get(key)
        if not target:
            raise KeyError(f"Unknown workflow parameter '{key}' for template '{template.name}'")
        node_id, input_name = str(target[0]), str(target[1])
        if node_id not in graph:
            raise KeyError(f"Binding targets missing node '{node_id}' in '{template.name}'")
        graph[node_id].setdefault("inputs", {})[input_name] = value
    return graph


def _looks_like_oom(message: str) -> bool:
    low = message.lower()
    return any(m in low for m in _OOM_MARKERS)


class ComfyClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def validate_template_against_server(self, template: WorkflowTemplate) -> list[str]:
        """Validate node class_types against live ComfyUI /object_info. Returns list of missing nodes."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            r = await client.get(f"{self.settings.comfy_http_url}/object_info")
            r.raise_for_status()
            info = r.json()
        missing: list[str] = []
        for node_id, node in template.graph.items():
            cls = node.get("class_type", "")
            if cls not in info:
                missing.append(f"{node_id}:{cls}")
        return missing

    async def upload_image(self, local_path: Path) -> str:
        """Upload an image into ComfyUI's input directory and return the registered filename."""
        filename = f"zk_{uuid.uuid4().hex[:12]}{local_path.suffix.lower() or '.png'}"
        content = local_path.read_bytes()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self.settings.comfy_http_url}/upload/image",
                files={"image": (filename, content, "application/octet-stream")},
                data={"overwrite": "true", "type": "input"},
            )
            resp.raise_for_status()
            return str(resp.json()["name"])

    async def interrupt_and_clear(self, prompt_id: str | None = None) -> None:
        async with httpx.AsyncClient(timeout=10.0) as client:
            try:
                await client.post(f"{self.settings.comfy_http_url}/interrupt")
            except Exception:
                pass
            if prompt_id:
                try:
                    await client.post(
                        f"{self.settings.comfy_http_url}/queue",
                        json={"delete": [prompt_id]},
                    )
                except Exception:
                    pass

    async def _fetch_output_bytes(self, item: dict[str, Any]) -> tuple[str, bytes]:
        filename = str(item.get("filename", ""))
        subfolder = str(item.get("subfolder", ""))
        item_type = str(item.get("type", "output"))
        if not filename or "/" in filename or "\\" in filename or ".." in filename or ".." in subfolder:
            raise ValueError(f"Unsafe ComfyUI output path rejected: {filename!r} / {subfolder!r}")
        params = {"filename": filename, "subfolder": subfolder, "type": item_type}
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(f"{self.settings.comfy_http_url}/view", params=params)
            resp.raise_for_status()
            return filename, resp.content

    def _extract_output_item(self, history_entry: dict[str, Any], output_node_id: str) -> dict[str, Any] | None:
        outputs = history_entry.get("outputs", {})
        node_out = outputs.get(output_node_id, {})
        for key in ("gifs", "videos", "images"):
            items = node_out.get(key)
            if items and isinstance(items, list):
                return items[0]
        # Fallback: inspect any output node
        for _, out in outputs.items():
            for key in ("gifs", "videos", "images"):
                items = out.get(key)
                if items and isinstance(items, list):
                    return items[0]
        return None

    async def run_workflow(
        self,
        template: WorkflowTemplate,
        params: dict[str, Any],
        dest_path: Path,
        *,
        timeout_sec: int = 300,
        cancel_event: asyncio.Event | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Execute a ComfyUI API workflow with WS-first tracking and /history polling fallback."""
        graph = inject_workflow_params(template, params)
        client_id = uuid.uuid4().hex
        ws_url = f"{self.settings.comfy_ws_url}?clientId={client_id}"
        deadline = time.monotonic() + timeout_sec
        prompt_id: str | None = None

        if cancel_event and cancel_event.is_set():
            raise ComfyCancelledError("Job cancelled before ComfyUI submission.")

        try:
            async with websockets.connect(ws_url, ping_interval=20, ping_timeout=20, max_size=2**22) as ws:
                if cancel_event and cancel_event.is_set():
                    raise ComfyCancelledError("Job cancelled before ComfyUI submission.")
                async with httpx.AsyncClient(timeout=30.0) as client:
                    submit = await client.post(
                        f"{self.settings.comfy_http_url}/prompt",
                        json={"prompt": graph, "client_id": client_id},
                    )
                    if submit.status_code >= 400:
                        raise RuntimeError(f"ComfyUI rejected prompt ({submit.status_code}): {submit.text[:400]}")
                    prompt_id = str(submit.json()["prompt_id"])

                done = False
                while not done:
                    if cancel_event and cancel_event.is_set():
                        await self.interrupt_and_clear(prompt_id)
                        raise ComfyCancelledError("Job cancelled during ComfyUI execution.")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        await self.interrupt_and_clear(prompt_id)
                        raise ComfyTimeoutError(
                            f"ComfyUI shot timed out after {timeout_sec}s (possible WDDM sysmem fallback stall)."
                        )
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=min(2.0, remaining))
                    except asyncio.TimeoutError:
                        # Periodic /history poll fallback in case WS missed completion event
                        if await self._check_history_complete(prompt_id):
                            done = True
                        continue

                    if not isinstance(raw, str):
                        continue
                    msg = json.loads(raw)
                    mtype = msg.get("type")
                    data = msg.get("data", {})
                    if data.get("prompt_id") and data.get("prompt_id") != prompt_id:
                        continue

                    if mtype == "progress" and on_progress:
                        await on_progress(int(data.get("value", 0)), int(data.get("max", 1)), "sampling")
                    elif mtype == "executing":
                        if data.get("node") is None:
                            done = True
                    elif mtype == "execution_interrupted":
                        raise ComfyCancelledError("ComfyUI execution interrupted.")
                    elif mtype == "execution_error":
                        err_msg = f"{data.get('exception_type', '')}: {data.get('exception_message', '')}"
                        if _looks_like_oom(err_msg):
                            raise ComfyOomError(err_msg)
                        raise RuntimeError(f"ComfyUI execution error: {err_msg}")
        except asyncio.CancelledError:
            if prompt_id:
                await asyncio.shield(self.interrupt_and_clear(prompt_id))
            raise
        except (websockets.WebSocketException, OSError):
            if not prompt_id:
                raise
            # Fallback to pure /history polling if WS dropped after submission
            logger.warning("ComfyUI WS dropped for %s; falling back to /history polling.", prompt_id)
            while time.monotonic() < deadline:
                if cancel_event and cancel_event.is_set():
                    await self.interrupt_and_clear(prompt_id)
                    raise ComfyCancelledError("Job cancelled during ComfyUI execution.")
                if await self._check_history_complete(prompt_id):
                    break
                await asyncio.sleep(1.5)
            else:
                await self.interrupt_and_clear(prompt_id)
                raise ComfyTimeoutError(f"ComfyUI timed out after {timeout_sec}s.")

        assert prompt_id is not None
        async with httpx.AsyncClient(timeout=30.0) as client:
            hist_resp = await client.get(f"{self.settings.comfy_http_url}/history/{prompt_id}")
            hist_resp.raise_for_status()
            hist = hist_resp.json().get(prompt_id, {})

        status = hist.get("status", {})
        if status.get("status_str") == "error":
            text = json.dumps(status.get("messages", []))
            if _looks_like_oom(text):
                raise ComfyOomError(text[:500])
            raise RuntimeError(f"ComfyUI error: {text[:500]}")

        item = self._extract_output_item(hist, template.output_node_id)
        if not item:
            raise RuntimeError(f"ComfyUI completed without output for node {template.output_node_id}.")

        _, content = await self._fetch_output_bytes(item)
        atomic_write_bytes(dest_path, content)
        return dest_path

    async def _check_history_complete(self, prompt_id: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                r = await client.get(f"{self.settings.comfy_http_url}/history/{prompt_id}")
                if r.status_code != 200:
                    return False
                data = r.json()
                return prompt_id in data
        except Exception:
            return False
