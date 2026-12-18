"""Score a deployed generative run on its frozen test split, inside BOW.

The training container can only report what its own backend measures, so a
scorecard computed there exists for one backend and no other. Here the test
cases go through the same client that serves the model in a conversation,
whichever backend trained it.
"""

import asyncio

from app.models.llm_model import LLMModel

LIMIT = 200
TIMEOUT = 900


def normalized(text):
    return " ".join(str(text or "").split()).casefold()


def case(messages):
    """The history and expected reply for the last supervised text turn, or None.

    Turns that call tools are not scored: the frozen dataset keeps tool calls
    but not the tool schemas they were chosen from, so replaying them would
    measure a different task than the one the model was trained on.
    """
    last = next(
        (
            i
            for i in range(len(messages) - 1, -1, -1)
            if messages[i]["role"] == "assistant" and messages[i].get("train", True)
        ),
        None,
    )
    if last is None or not messages[last].get("content") or messages[last].get("tool_calls"):
        return None
    history = messages[:last]
    if not history or any(m["role"] == "tool" or m.get("tool_calls") for m in history):
        return None
    return history, messages[last]["content"]


async def score(db, org, user, run):
    from app.ai.llm import LLM
    from app.ai.llm.types import Message, TextDeltaEvent
    from app.dependencies import async_session_maker
    from app.services.usage_policy_service import UsageLimitContext

    if run.recipe.get("model_type") == "decision":
        raise ValueError("Decision models are scored when they train")
    if run.status != "ready" or not run.output_model_id:
        raise ValueError("Deploy the model before scoring it")
    model = await db.get(LLMModel, run.output_model_id)
    if not model or model.organization_id != org.id or not model.is_enabled or model.deleted_at:
        raise ValueError("The deployed model is unavailable")
    await db.refresh(run, ["dataset"])
    tests = [row["messages"] for row in run.dataset if row["split"] == "test"]
    cases = [c for c in map(case, tests) if c]
    if not cases:
        raise ValueError("No held-out text reply can be scored for this run")
    context = UsageLimitContext(
        organization_id=org.id,
        user_id=user.id,
        source="model_training",
        source_ref_id=run.id,
        session_maker=async_session_maker,
    )
    llm = LLM(model, usage_session_maker=async_session_maker, usage_context=context, reasoning_effort="off")
    correct = 0
    try:
        async with asyncio.timeout(TIMEOUT):
            for history, expected in cases[:LIMIT]:
                system = "\n".join(m["content"] for m in history if m["role"] == "system") or None
                turns = [Message(role=m["role"], content=m["content"]) for m in history if m["role"] != "system"]
                reply = ""
                async for event in llm.inference_stream_v2(
                    messages=turns, system=system, usage_scope="model_training.evaluate", usage_scope_ref_id=run.id
                ):
                    if isinstance(event, TextDeltaEvent):
                        reply += event.text
                correct += normalized(reply) == normalized(expected)
    finally:
        await context.flush()
    scored = min(len(cases), LIMIT)
    trained = run.metrics.get("evaluation") or {}
    run.metrics = {
        **run.metrics,
        "evaluation_bow": {
            "correct": correct,
            "total": scored,
            "skipped": len(tests) - scored,
            # The untuned base is only reachable from the training backend.
            "base": trained.get("base"),
        },
    }
    await db.commit()
    await db.refresh(run)
    return run
