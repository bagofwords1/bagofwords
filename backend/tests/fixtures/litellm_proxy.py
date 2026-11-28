"""A fake LiteLLM proxy behind the discovery module's transport seam."""
from types import SimpleNamespace

import httpx
import pytest

from app.ai.llm import litellm_discovery


def group(model_id, **over):
    """A ``/model_group/info`` row for a chat model."""
    return {
        "model_group": model_id, "providers": ["openai"], "mode": "chat",
        "max_input_tokens": 200000, "max_output_tokens": 8000,
        "input_cost_per_token": 1e-06, "output_cost_per_token": 2e-06,
        "supports_vision": False, **over,
    }


def deployment(model_name, model, **params):
    """A ``/model/info`` row: one deployment of a model group."""
    return {"model_name": model_name, "litellm_params": {"model": model, **params}, "model_info": {"id": f"{model_name}-id"}}


@pytest.fixture
def litellm_proxy(monkeypatch):
    """Set ``group_info`` / ``model_info`` / ``models`` (None = 404), ``status`` or
    ``error`` to shape the proxy's answer; ``by_host[host]`` overrides any of them
    for one base URL. ``calls`` counts requests that reached the proxy and
    ``hosts`` names where each one went."""
    state = SimpleNamespace(group_info={"data": []}, model_info={"data": []}, models=None,
                            status=200, error=None, calls=0, by_host={}, hosts=[])

    def handler(request: httpx.Request) -> httpx.Response:
        state.calls += 1
        state.hosts.append(request.url.host)
        answer = {**vars(state), **state.by_host.get(request.url.host, {})}
        if answer["error"] is not None:
            raise answer["error"]
        if answer["status"] != 200:
            return httpx.Response(answer["status"])
        body = {"/model_group/info": answer["group_info"], "/model/info": answer["model_info"],
                "/v1/models": answer["models"]}.get(request.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    monkeypatch.setattr(litellm_discovery, "_build_transport", lambda verify_ssl: httpx.MockTransport(handler))
    return state
