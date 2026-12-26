"""Tinker adapter registry, isolated training process and checkpoint inference."""

import asyncio
from datetime import datetime
import contextlib
import hashlib
import json
import logging
import os
import time
from pathlib import Path

import httpx
from fastapi import HTTPException
from sqlalchemy import select, update

from app.errors.app_error import AppError
from app.models.llm_provider import LLMProvider
from app.models.model_training import ModelTrainingRun as Run
from app.services import storage
from app.services.harness_service import harness_service
from app.services.model_training import jobs

API = "https://tinker.thinkingmachines.dev/services/tinker-prod"
INFERENCE = API + "/oai/api/v1"
# Only expose chat templates verified for masked tool trajectories. Rates in USD per million tokens.
BASES = {
    "Qwen/Qwen3.8-27B": ("37561816e66b5b9153b1b64c10968c18c1e6f4a0", 4.103, 0.50, 3.50),
    "Qwen/Qwen3.6-35B-A3B": ("345d467b117d1fd5eda9b879a5988de9ae5f47a7", 1.177, 0.45, 1.335),
}


async def connection(db, org):
    return await db.scalar(
        select(LLMProvider).where(
            LLMProvider.organization_id == org.id,
            LLMProvider.provider_type == "tinker",
            LLMProvider.deleted_at.is_(None),
        )
    )


async def discover(key):
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(API + "/api/v1/get_server_capabilities", headers={"X-API-Key": key})
            response.raise_for_status()
            supported = {
                m["model_name"]: m
                for m in response.json()["supported_models"]
                if m.get("trainable") and m.get("sampleable")
            }
            return [
                dict(
                    base_model=name,
                    revision=rev,
                    training_rate=train,
                    input_rate=pre,
                    output_rate=post,
                    context_window=min(65536, int(supported[name]["max_context_length"])),
                )
                for name, (rev, train, pre, post) in BASES.items()
                if name in supported
            ]
    except (httpx.HTTPError, ValueError, TypeError, KeyError, UnicodeError):
        raise HTTPException(422, "Could not verify the Tinker key and model access") from None


async def harness(db, org, user, agents, requested):
    try:
        choice = (
            await harness_service.require_pickable(db, org, user, requested, agents)
            if requested
            else await harness_service.automatic(db, org, agents)
        )
    except AppError:
        raise HTTPException(403, "Select an available harness for these agents") from None
    if choice and not requested and not await harness_service.can_pick(db, org, user, choice):
        raise HTTPException(403, "The default harness is not available to you")
    if not choice:
        return {"harness_id": None, "harness_name": None, "harness_version": None}
    signature = json.dumps([choice.config, choice.decision_overrides], sort_keys=True)
    return {
        "harness_id": choice.id,
        "harness_name": choice.name,
        "harness_version": hashlib.sha256(signature.encode()).hexdigest()[:12],
    }


async def check_harness(db, org, user, run):
    selected = await harness(db, org, user, run.agent_ids, run.recipe["harness_id"])
    if any(selected[k] != run.recipe[k] for k in ("harness_id", "harness_version")):
        raise HTTPException(409, "The selected harness changed. Review a new draft before continuing.")


def configuration(provider, base):
    if not provider or not provider.is_enabled or not provider.api_key or provider.deleted_at:
        raise HTTPException(409, "Connect Tinker in Models first")
    models = (provider.additional_config or {}).get("models", [])
    for model in models:
        if model["base_model"] in BASES and (not base or model["base_model"] == base):
            return model
    raise HTTPException(422, "Choose an available Tinker base model")


def archive(org_id, run_id):
    return storage.UPLOADS_ROOT / "adapters" / str(org_id) / (str(run_id) + ".zip")


async def start(db, run):
    provider = await db.get(LLMProvider, run.provider_id)
    configuration(provider, run.recipe["base_model"])
    interpreter = os.environ.get("BOW_TINKER_PYTHON", "/opt/tinker/bin/python")
    if not os.path.isfile(interpreter):
        raise HTTPException(503, "Configure the Tinker worker interpreter (BOW_TINKER_PYTHON)")
    if run.status != "draft":
        return run
    key, _ = provider.decrypt_credentials()
    available = await discover(key)
    if not any(m["base_model"] == run.recipe["base_model"] for m in available):
        raise HTTPException(409, "The selected base is no longer available. Refresh training models.")
    claim = await db.execute(
        update(Run).where(Run.id == run.id, Run.status == "draft").values(status="training", failure=None, started_at=datetime.utcnow())
    )
    await db.commit()
    await db.refresh(run)
    if claim.rowcount:
        task = asyncio.create_task(work(run.id, run.organization_id, key, interpreter, run.recipe, dict(run.metrics)))
        jobs._tasks.add(task)
        task.add_done_callback(jobs._tasks.discard)
    return run


async def work(run_id, org_id, key, interpreter, recipe, metrics):
    from app.dependencies import async_session_maker

    path = archive(org_id, run_id)
    partial = path.with_suffix(".partial")
    proc = None
    error = "Training interrupted. Check Tinker access, capacity and worker dependencies."

    async def save(**values):
        async with async_session_maker() as db:
            result = await db.execute(
                update(Run).where(Run.id == run_id, Run.status == "training").values(metrics=dict(metrics), **values)
            )
            await db.commit()
            if not result.rowcount:
                raise jobs.Stopped
            from app.services.model_training import notify
            await notify.finished(db, run_id, values.get("status"), values.get("trained_at"))

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        async with async_session_maker() as db:
            rows = await db.scalar(select(Run.dataset).where(Run.id == run_id))
        payload = json.dumps(dict(key=key, recipe=recipe, dataset=rows, destination=str(partial))).encode()
        async with asyncio.timeout(recipe["max_seconds"]):
            proc = await asyncio.create_subprocess_exec(
                interpreter,
                "-I",
                str(Path(__file__).with_name("tinker_worker.py")),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if k in {"HOME", "PATH", "HF_HOME", "SSL_CERT_FILE", "HTTPS_PROXY", "NO_PROXY"}
                },
            )
            proc.stdin.write(payload)
            await proc.stdin.drain()
            proc.stdin.close()
            while True:
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=3)
                except TimeoutError:
                    await save()
                    continue
                if not line:
                    break
                event = json.loads(line)
                if event.get("error"):
                    if event["error"] == "budget":
                        error = "Training exceeds your token budget. Reduce the dataset or epochs."
                    elif metrics.get("phase") == "encoding":
                        error = "Could not encode these trajectories. Check the chat template, context length and tokenizer."
                    raise ValueError
                if point := event.pop("point", None):
                    metrics.setdefault("curve", []).append(point)
                metrics.update(event)
                await save()
            if await proc.wait() or metrics.get("phase") != "trained" or not metrics.get("artifact"):
                raise ValueError
            if metrics.get("exported"):
                partial.replace(path)
                await storage.apersist(path)
            await save(trained_at=datetime.utcnow(), status="trained")
    except jobs.Stopped:
        return
    except asyncio.CancelledError:
        with contextlib.suppress(jobs.Stopped):
            await save(status="failed", failure="Worker interrupted")
        raise
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Training %s failed during %s (%s)", run_id, metrics.get("phase"), type(exc).__name__
        )
        if isinstance(exc, TimeoutError):
            error = "Training exceeded the selected runtime."
        with contextlib.suppress(jobs.Stopped):
            await save(status="failed", failure=error)
    finally:
        if proc and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
        partial.unlink(missing_ok=True)


async def probe(provider, run):
    configuration(provider, run.recipe["base_model"])
    key, _ = provider.decrypt_credentials()
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            response = await client.post(
                INFERENCE + "/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": run.metrics["artifact"],
                    "max_tokens": 256,
                    "messages": [{"role": "user", "content": "Name one day of the week."}],
                },
            )
            response.raise_for_status()
            data = response.json()
            if not data["choices"][0]["message"].get("content"):
                raise ValueError
            elapsed = time.monotonic() - started
            tokens = (data.get("usage") or {}).get("completion_tokens")
            return {
                "health": "healthy",
                "probe_ms": round(elapsed * 1000),
                "probe_tokens_per_second": tokens / elapsed if tokens else None,
            }
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
        return {"health": "unavailable", "probe_ms": None, "probe_tokens_per_second": None}


_confirming = set()


def confirm_unavailable(model_id, org_id):
    """Check in the background, so a brief outage does not retire the adapter."""
    if model_id in _confirming:
        return
    _confirming.add(model_id)
    task = asyncio.create_task(_confirm(model_id, org_id))
    jobs._tasks.add(task)
    task.add_done_callback(jobs._tasks.discard)
    task.add_done_callback(lambda _: _confirming.discard(model_id))


async def _confirm(model_id, org_id, attempts=2, delay=30):
    from app.dependencies import async_session_maker

    try:
        for _ in range(attempts):
            await asyncio.sleep(delay)
            async with async_session_maker() as db:
                run = await db.scalar(select(Run).where(Run.id == model_id, Run.organization_id == org_id))
                provider = await db.get(LLMProvider, run.provider_id) if run else None
            if not provider or (await probe(provider, run))["health"] == "healthy":
                return
        await flag_unavailable(model_id, org_id)
    except Exception:
        logging.getLogger(__name__).warning("Could not check adapter %s", model_id, exc_info=True)


async def flag_unavailable(model_id, org_id):
    """Stop new automatic requests to a confirmed failure. Re-deploy probes before re-enabling."""
    from app.dependencies import async_session_maker
    from app.models.llm_model import LLMModel

    async with async_session_maker() as db:
        run = await db.scalar(
            select(Run).where(
                Run.id == model_id,
                Run.organization_id == org_id,
                Run.output_model_id == model_id,
                Run.status == "ready",
            )
        )
        if not run or run.recipe.get("provider") != "tinker":
            return
        await db.execute(update(LLMModel).where(LLMModel.id == model_id).values(is_enabled=False))
        run.status = "trained"
        run.metrics = {**run.metrics, "health": "unavailable"}
        run.failure = "Inference unavailable. Deploy again to check this adapter."
        await db.commit()
