"""STEP files as 3D models: GLB for the browser viewer, and the overall size.

Conversion runs OpenCASCADE (the ``cascadio`` wheel) in ``_step_worker.py``, a
sandboxed subprocess with CPU, memory, output and time limits. At most
``_SLOTS`` run at once in a worker process, and finished models are kept in a
small in-memory cache, never on disk: the source is a customer's design.

Confinement follows the Office converter's policy: where the host cannot
provide it, conversion runs with the limits and a scrubbed environment only,
unless ``BOW_SANDBOX_REQUIRE_LANDLOCK`` demands it, in which case it is refused.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Must match _step_worker.
CONFINEMENT_UNAVAILABLE_EXIT = 78
TIMEOUT_SECONDS = 90
MAX_STEP_BYTES = 50 * 1024 * 1024
MAX_GLB_BYTES = 64 * 1024 * 1024

_SLOTS = threading.BoundedSemaphore(2)
_CACHE_MAX_BYTES = 128 * 1024 * 1024
_CACHE_MAX_FAILURES = 256
_cache: "OrderedDict[str, Optional[StepModel]]" = OrderedDict()
_cache_lock = threading.Lock()
_unconfined_warned = False
# A file that ran out of time may only have met a busy host: try it again later.
_RETRY_TIMEOUT_SECONDS = 600
_timed_out: "OrderedDict[str, float]" = OrderedDict()

# Conversions wait for a slot here, not in the event loop's shared threads,
# which every other blocking call in the process needs too.
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="step")
_MAX_WAITING = 8
_waiting = 0


@dataclass(frozen=True)
class StepModel:
    glb: bytes
    size_mm: Optional[Tuple[float, float, float]]  # along the file's X, Y, Z
    triangles: int


async def cad_preview(data: bytes, name: str) -> Optional[Tuple[bytes, str]]:
    """What a browser can show of a CAD file, with its mime type: the 3D model
    of a STEP file, the saved picture of a SOLIDWORKS file, or None."""
    from app.data_sources.clients._cad_file import SOLIDWORKS_EXTS, STEP_EXTS, solidworks_preview_from_bytes

    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in STEP_EXTS:
        model = await step_model_async(data)
        return (model.glb, "model/gltf-binary") if model else None
    if ext in SOLIDWORKS_EXTS:
        png = await asyncio.to_thread(solidworks_preview_from_bytes, data)
        return (png, "image/png") if png else None
    return None


class StepModelBusy(Exception):
    """Every conversion slot stayed taken for the whole wait."""


def step_model(data: bytes) -> Optional[StepModel]:
    """The 3D model of one STEP file, or None when it has none that can be
    drawn (corrupt, no solids, or over the limits). Blocking: call it from a
    worker thread. Raises StepModelBusy when the converter is saturated."""
    if not data or len(data) > MAX_STEP_BYTES or b"ISO-10303-21" not in data[:4096]:
        return None
    key = hashlib.sha256(data).hexdigest()
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
        if _timed_out.get(key, 0) > time.monotonic():
            return None
    if not _SLOTS.acquire(timeout=TIMEOUT_SECONDS):
        raise StepModelBusy()
    try:
        with _cache_lock:
            if key in _cache:  # converted by the request this one waited for
                return _cache[key]
        model, final = _convert(data)
        if final:
            _remember(key, model)
        return model
    finally:
        _SLOTS.release()


async def step_model_async(data: bytes) -> Optional[StepModel]:
    """``step_model`` for a coroutine. Raises StepModelBusy at once when too
    many conversions already wait."""
    global _waiting
    key = hashlib.sha256(data).hexdigest() if len(data) <= MAX_STEP_BYTES else ""
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    if _waiting >= _MAX_WAITING:
        raise StepModelBusy()
    _waiting += 1
    try:
        return await asyncio.get_running_loop().run_in_executor(_POOL, step_model, data)
    finally:
        _waiting -= 1


def _remember(key: str, model: Optional[StepModel]) -> None:
    with _cache_lock:
        _cache[key] = model
        _cache.move_to_end(key)
        while len(_cache) > 1 and (
            sum(len(m.glb) for m in _cache.values() if m) > _CACHE_MAX_BYTES or len(_cache) > _CACHE_MAX_FAILURES
        ):
            _cache.popitem(last=False)


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _timed_out.clear()


def _run(workdir: str, *flags: str) -> Tuple[int, str]:
    launcher = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_step_worker.py")
    done = subprocess.run(
        [sys.executable, "-I", launcher, workdir, *flags],
        # The whole environment. Nothing the API process was configured with.
        env={"LC_ALL": "C", "TMPDIR": workdir, "HOME": workdir, "PATH": "/usr/bin:/bin"},
        cwd=workdir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        timeout=TIMEOUT_SECONDS, start_new_session=True,
    )
    return done.returncode, done.stderr.decode("utf-8", "replace").strip()[-300:]


def _convert(data: bytes) -> Tuple[Optional[StepModel], bool]:
    """(model, whether the outcome is the file's own and so worth caching)."""
    from app.data_sources.clients._office_convert import _confinement_required

    global _unconfined_warned
    with tempfile.TemporaryDirectory(prefix="bow_step_") as tmp:
        workdir = os.path.realpath(tmp)
        try:
            with open(os.path.join(workdir, "model.step"), "wb") as fh:
                fh.write(data)
            code, detail = _run(workdir)
            if code == CONFINEMENT_UNAVAILABLE_EXIT:
                if _confinement_required():
                    logger.warning("STEP file not converted: this host cannot confine the converter and "
                                   "BOW_SANDBOX_REQUIRE_LANDLOCK requires it. %s", detail)
                    return None, False
                if not _unconfined_warned:
                    _unconfined_warned = True
                    logger.warning("Confinement of the STEP converter is unavailable on this host (%s); "
                                   "converting with resource limits and a scrubbed environment only.", detail)
                code, detail = _run(workdir, "--unconfined")
            output = os.path.join(workdir, "model.glb")
            if code != 0 or not os.path.isfile(output):
                logger.info("STEP file not converted (exit %s): %s", code, detail)
                return None, True
            if os.path.getsize(output) > MAX_GLB_BYTES:
                logger.info("STEP model too large to show (%s bytes)", os.path.getsize(output))
                return None, True
            with open(output, "rb") as fh:
                glb = fh.read()
        except subprocess.TimeoutExpired:
            logger.info("STEP conversion timed out after %ss", TIMEOUT_SECONDS)
            with _cache_lock:
                _timed_out[hashlib.sha256(data).hexdigest()] = time.monotonic() + _RETRY_TIMEOUT_SECONDS
                while len(_timed_out) > _CACHE_MAX_FAILURES:
                    _timed_out.popitem(last=False)
            return None, False
        except OSError as e:
            logger.warning("STEP conversion could not run: %s", e)
            return None, False
    size, triangles = _measure(glb)
    # A file of curves or notes converts to a model with nothing to look at.
    return (StepModel(glb, size, triangles) if triangles else None), True


def _measure(glb: bytes) -> Tuple[Optional[Tuple[float, float, float]], int]:
    """(extents in mm along the source's own axes, triangle count) of a GLB."""
    import numpy as np

    try:
        magic, _version, _length = struct.unpack_from("<4sII", glb, 0)
        json_length = struct.unpack_from("<I", glb, 12)[0]
        if magic != b"glTF":
            return None, 0
        doc = json.loads(glb[20:20 + json_length])
        binary = memoryview(glb)[28 + json_length:]
        low, high, triangles = np.full(3, np.inf), np.full(3, -np.inf), 0
        stack = [(n, np.eye(4)) for n in doc["scenes"][doc.get("scene", 0)]["nodes"]]
        while stack:
            index, parent = stack.pop()
            node = doc["nodes"][index]
            world = parent @ _node_matrix(np, node)
            stack += [(child, world) for child in node.get("children", ())]
            if "mesh" not in node:
                continue
            for primitive in doc["meshes"][node["mesh"]]["primitives"]:
                if primitive.get("mode", 4) != 4:
                    continue  # edges and points
                accessor = doc["accessors"][primitive["attributes"]["POSITION"]]
                view = doc["bufferViews"][accessor["bufferView"]]
                start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
                stride = view.get("byteStride", 12)
                points = np.ndarray((accessor["count"], 3), dtype="<f4", buffer=binary, offset=start,
                                    strides=(stride, 4)).astype(float)
                points = points @ world[:3, :3].T + world[:3, 3]
                low, high = np.minimum(low, points.min(0)), np.maximum(high, points.max(0))
                count = doc["accessors"][primitive["indices"]]["count"] if "indices" in primitive else accessor["count"]
                triangles += count // 3
        if not triangles:
            return None, 0
        # The converter scales to metres (glTF's unit) but keeps the file's axes.
        x, y, z = (high - low) * 1000
        return (float(x), float(y), float(z)), triangles
    except (KeyError, IndexError, TypeError, ValueError, struct.error) as e:
        logger.info("unreadable converted STEP model: %s", e)
        return None, 0


def _node_matrix(np, node):
    if "matrix" in node:
        return np.array(node["matrix"], dtype=float).reshape(4, 4).T
    x, y, z, w = node.get("rotation", (0, 0, 0, 1))
    rotation = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ])
    matrix = np.eye(4)
    matrix[:3, :3] = rotation * np.array(node.get("scale", (1, 1, 1)))
    matrix[:3, 3] = node.get("translation", (0, 0, 0))
    return matrix
