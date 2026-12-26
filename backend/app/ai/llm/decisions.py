"""Decision models: typed questions in, calibrated probabilities out.

Two wire formats exist and neither is universal:

- **openai** — OpenAI Decisions, ``POST {base}/decisions``: ``input`` plus a
  ``questions`` *array* (``predicate`` / ``choice`` / ``score``, each with a
  ``name``); answers come back as an array in question order.
- **systemone** — TypeSafe Jev, Microsoft Foundry Decision-1, Perplexity
  pplx-decider, Cloudflare Clef, Ollama, vLLM, LiteLLM ``/v1/systemone``:
  ``state`` plus a ``questions`` *map* keyed by name (``noul`` / ``choice`` /
  ``score`` / ``box``); answers come back as a map.

The app speaks the OpenAI shape internally; :func:`build_request_body` and the
``answers_from_*`` helpers translate at the edge. :class:`DecisionClient` is
the HTTP call; :meth:`app.ai.llm.LLM.decide` wraps it with credentials, usage
recording and spend caps.

Per-model settings live in ``LLMModel.config`` (catalog defaults first, admin
overrides on top) — see :func:`decision_settings`. Decision APIs have no
temperature/top_p: nothing sampling-related is ever sent.
"""
from __future__ import annotations

import asyncio
import email.utils
import re
import time
import weakref
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import httpx

from app.utils.llm_provider_types import OPENAI_COMPATIBLE_PROVIDER_TYPES, is_openai_compatible

DECISION_FORMATS = ("openai", "systemone")
QUESTION_TYPES = ("predicate", "choice", "score", "box")
_TO_SYSTEMONE_TYPE = {"predicate": "noul", "choice": "choice", "score": "score", "box": "box"}

DEFAULT_TIMEOUT_MS = 1000
MIN_TIMEOUT_MS, MAX_TIMEOUT_MS = 100, 120_000
DEFAULT_MAX_QUESTIONS = 64
MAX_QUESTIONS_CAP = 1000
# Throughput: requests in flight and requests per second per (org, model
# record), shared by every caller in the process (app.ai.llm.rate_limit).
# None for max_rps = no rate cap (the provider's 429s still slow us down).
DEFAULT_MAX_CONCURRENCY = 16
MAX_CONCURRENCY_CAP = 512
MAX_RPS_CAP = 10_000

# Admin-editable decision settings and their validators (see validate_settings).
SETTING_KEYS = (
    "decision_format", "decision_path", "api_model_id", "max_questions",
    "question_types", "timeout_ms", "keep_alive", "prompt_caching",
    "max_concurrency", "max_rps",
)

# Tests swap this for tests/mocks/fake_decision_server.py's transport.
TRANSPORT_OVERRIDE: Optional[httpx.AsyncBaseTransport] = None


class DecisionError(Exception):
    """A decision request that could not be made or answered.

    ``status_code`` is the provider's HTTP status when it answered with an
    error; ``retry_after`` the seconds its Retry-After header asked for;
    ``transient`` marks failures worth retrying (429, 5xx, timeouts, a
    dropped connection)."""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 retry_after: Optional[float] = None, transient: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.transient = transient

    @property
    def rate_limited(self) -> bool:
        return self.status_code == 429


def parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Seconds from a Retry-After header (delta-seconds or an HTTP date),
    bounded to [0, 60]; None when absent or unreadable."""
    if not value:
        return None
    value = value.strip()
    try:
        secs = float(value)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when is None:
            return None
        secs = when.timestamp() - time.time()
    if secs != secs:  # NaN
        return None
    return max(0.0, min(60.0, secs))


@dataclass
class DecisionResult:
    answers: list[dict] = field(default_factory=list)  # internal (OpenAI) shape, one per question
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    model: Optional[str] = None

    def by_name(self) -> dict[str, dict]:
        return {a.get("name"): a for a in self.answers}


# ── settings ────────────────────────────────────────────────────────────────

def _catalog_entry(model_id: Optional[str]) -> dict:
    from app.models.llm_model import LLM_MODEL_DETAILS
    for d in LLM_MODEL_DETAILS:
        if d.get("model_id") == model_id and d.get("model_kind") == "decision":
            return d
    return {}


# Microsoft Foundry's Decision-1 (System One, on the Foundry resource root).
# Source: Microsoft's Decision-1 announcement sample —
# POST {resource}/providers/microsoft/v1/systemone, model = deployment name.
FOUNDRY_DECISION_PATH = "/providers/microsoft/v1/systemone"
_FOUNDRY_DECISION_RE = re.compile(r"decision[-_ ]?1", re.IGNORECASE)


def is_foundry_decision_1(provider_type: Optional[str], model_id: Optional[str]) -> bool:
    """An Azure deployment of Microsoft-Decision-1, recognized by name. Admins
    whose deployment name hides it set the format/path on the model card (or
    pick the Decision-1 preset when adding the model)."""
    return provider_type == "azure" and bool(_FOUNDRY_DECISION_RE.search(model_id or ""))


def _default_format(provider_type: Optional[str], model_id: Optional[str] = None) -> str:
    if is_foundry_decision_1(provider_type, model_id):
        return "systemone"
    return "openai" if provider_type in ("openai", "azure") else "systemone"


def _default_path(provider_type: Optional[str], model_id: Optional[str], fmt: str) -> str:
    if fmt == "systemone":
        return FOUNDRY_DECISION_PATH if provider_type == "azure" else "/systemone"
    # Azure OpenAI's v1 surface (unverified for Decisions: no Azure deployment
    # of a Decisions model was available to test against).
    return "/openai/v1/decisions" if provider_type == "azure" else "/decisions"


def decision_settings(model: Any) -> dict:
    """Effective decision settings for a model: catalog defaults, then the
    admin's overrides in ``config``. Always returns every key."""
    cfg = dict(getattr(model, "config", None) or {})
    cat = _catalog_entry(getattr(model, "model_id", None))
    provider_type = getattr(getattr(model, "provider", None), "provider_type", None)

    def pick(key, default=None):
        if cfg.get(key) not in (None, ""):
            return cfg[key]
        if cat.get(key) not in (None, ""):
            return cat[key]
        return default

    model_id = getattr(model, "model_id", None)
    fmt = pick("decision_format", _default_format(provider_type, model_id))
    return {
        "decision_format": fmt,
        "decision_path": pick("decision_path", _default_path(provider_type, model_id, fmt)),
        "api_model_id": pick("api_model_id", getattr(model, "model_id", None)),
        "max_questions": int(pick("max_questions", DEFAULT_MAX_QUESTIONS)),
        "question_types": list(pick("question_types", ["predicate", "choice", "score"])),
        "timeout_ms": int(pick("timeout_ms", DEFAULT_TIMEOUT_MS)),
        "keep_alive": pick("keep_alive"),
        "prompt_caching": bool(pick("prompt_caching", True)),
        "supports_images": bool(getattr(model, "supports_vision", False)),
        "max_concurrency": int(pick("max_concurrency", DEFAULT_MAX_CONCURRENCY)),
        "max_rps": (float(pick("max_rps")) if pick("max_rps") not in (None, "") else None),
    }


def validate_settings(update: dict) -> dict:
    """Validate an admin update of decision settings; returns the cleaned dict.
    Raises ValueError with a user-facing message."""
    out: dict = {}
    for key, val in (update or {}).items():
        if key not in SETTING_KEYS:
            raise ValueError(f"Unknown decision setting '{key}'.")
        if val is None or val == "":
            out[key] = None  # reset to the catalog/default value
            continue
        if key == "decision_format":
            if val not in DECISION_FORMATS:
                raise ValueError(f"decision_format must be one of {', '.join(DECISION_FORMATS)}.")
        elif key == "decision_path":
            if not isinstance(val, str) or not val.startswith("/") or "://" in val or ".." in val or len(val) > 200:
                raise ValueError("decision_path must be a path starting with '/' (e.g. /v1/systemone).")
        elif key == "api_model_id":
            if not isinstance(val, str) or len(val) > 300:
                raise ValueError("api_model_id must be a string.")
        elif key == "max_questions":
            if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= MAX_QUESTIONS_CAP):
                raise ValueError(f"max_questions must be between 1 and {MAX_QUESTIONS_CAP}.")
        elif key == "question_types":
            if not isinstance(val, list) or not val or any(v not in QUESTION_TYPES for v in val):
                raise ValueError(f"question_types must be a non-empty list of {', '.join(QUESTION_TYPES)}.")
        elif key == "timeout_ms":
            if isinstance(val, bool) or not isinstance(val, int) or not (MIN_TIMEOUT_MS <= val <= MAX_TIMEOUT_MS):
                raise ValueError(f"timeout_ms must be between {MIN_TIMEOUT_MS} and {MAX_TIMEOUT_MS}.")
        elif key == "keep_alive":
            if not isinstance(val, str) or len(val) > 20:
                raise ValueError("keep_alive must be a duration like '5m'.")
        elif key == "prompt_caching":
            if not isinstance(val, bool):
                raise ValueError("prompt_caching must be true or false.")
        elif key == "max_concurrency":
            if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= MAX_CONCURRENCY_CAP):
                raise ValueError(f"max_concurrency must be between 1 and {MAX_CONCURRENCY_CAP}.")
        elif key == "max_rps":
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not (0 < val <= MAX_RPS_CAP):
                raise ValueError(f"max_rps must be a number above 0 and at most {MAX_RPS_CAP}.")
        out[key] = val
    return out


# ── questions & wire formats ────────────────────────────────────────────────

def validate_questions(questions: list[dict], *, max_questions: int, question_types) -> None:
    if not questions:
        raise DecisionError("At least one question is required.")
    if len(questions) > max_questions:
        raise DecisionError(f"{len(questions)} questions exceed this model's limit of {max_questions}.")
    names = set()
    for q in questions:
        if q.get("type") not in question_types:
            raise DecisionError(f"Question type '{q.get('type')}' is not supported by this model.")
        name = q.get("name")
        if not name or name in names:
            raise DecisionError("Every question needs a unique name.")
        names.add(name)


def _to_systemone_question(q: dict) -> dict:
    out: dict = {"type": _TO_SYSTEMONE_TYPE[q["type"]], "instructions": q.get("instructions", "")}
    if q["type"] == "choice":
        out["criteria"] = {str(c["value"]): c.get("description") for c in q.get("choices") or []}
    elif q["type"] == "score":
        out["criteria"] = [lv.get("description") or lv.get("label") for lv in q.get("levels") or []]
    return out


def build_request_body(fmt: str, api_model_id: str, input_value: Any, questions: list[dict],
                       *, keep_alive: Optional[str] = None) -> dict:
    if fmt == "openai":
        return {"model": api_model_id, "input": input_value, "questions": questions}
    body = {
        "model": api_model_id,
        "state": input_value,
        "questions": {q["name"]: _to_systemone_question(q) for q in questions},
    }
    if keep_alive:
        body["keep_alive"] = keep_alive
    return body


def answers_from_openai(raw: dict, questions: list[dict]) -> list[dict]:
    got = {a.get("name"): a for a in (raw.get("answers") or []) if isinstance(a, dict)}
    return [got.get(q["name"]) or {"type": "refusal", "name": q["name"]} for q in questions]


def answers_from_systemone(raw: dict, questions: list[dict]) -> list[dict]:
    got = raw.get("answers") or {}
    out = []
    for q in questions:
        name = q["name"]
        a = got.get(name) if isinstance(got, dict) else None
        if not isinstance(a, dict) or a.get("type") == "refusal":
            out.append({"type": "refusal", "name": name})
            continue
        t = a.get("type")
        if t == "noul":
            out.append({"type": "predicate", "name": name, "probability": a.get("noul")})
        elif t == "choice":
            probs = a.get("probabilities") or {}
            out.append({
                "type": "choice", "name": name, "choice": a.get("choice"),
                "confidence": a.get("confidence"),
                "probabilities": [{"value": k, "probability": v} for k, v in probs.items()],
            })
        elif t == "score":
            legend = a.get("legend") or {}
            probs = a.get("probabilities") or {}
            levels = q.get("levels") or []
            out.append({
                "type": "score", "name": name, "score": a.get("score"),
                "confidence": a.get("confidence"),
                "probabilities": [
                    {"value": int(k), "label": (levels[int(k)].get("label") if int(k) < len(levels) else legend.get(k)),
                     "probability": v}
                    for k, v in sorted(probs.items(), key=lambda kv: int(kv[0]))
                ],
            })
        elif t == "box":
            out.append({"type": "box", "name": name, "box": a.get("box"), "confidence": a.get("confidence")})
        else:
            out.append({"type": "refusal", "name": name})
    return out


def top_choice(answer: dict) -> tuple[Optional[str], float]:
    """The chosen value of a choice answer and its probability (0 when absent)."""
    if not answer or answer.get("type") != "choice":
        return None, 0.0
    choice = answer.get("choice")
    prob = None
    for p in answer.get("probabilities") or []:
        if str(p.get("value")) == str(choice):
            prob = p.get("probability")
    if prob is None:
        prob = answer.get("confidence")
    try:
        return (str(choice) if choice is not None else None), float(prob or 0.0)
    except (TypeError, ValueError):
        return (str(choice) if choice is not None else None), 0.0


# ── HTTP ────────────────────────────────────────────────────────────────────

# One pooled HTTP client per (event loop, TLS and egress mode): a decision
# request is small and fast (~100 ms on Jev), so a TLS handshake per request
# costs more than the request. Measured on Jev with 48 in flight: a fresh
# client per request 51 req/s (p50 850 ms), a pooled client 429 req/s (p50
# 90 ms). httpx clients are bound to the loop they were first used on, hence
# the loop in the key; a closed loop's clients are dropped.
_POOL: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict]" = weakref.WeakKeyDictionary()
POOL_MAX_CONNECTIONS = 512
POOL_MAX_KEEPALIVE = 128


def _pooled_client(verify_ssl: bool, pin_egress: bool) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    clients = _POOL.get(loop)
    if clients is None:
        clients = _POOL[loop] = {}
    key = (bool(verify_ssl), bool(pin_egress))
    client = clients.get(key)
    if client is None or client.is_closed:
        from app.core.tls import shared_ssl_context
        verify = shared_ssl_context() if verify_ssl else False
        limits = httpx.Limits(max_connections=POOL_MAX_CONNECTIONS, max_keepalive_connections=POOL_MAX_KEEPALIVE,
                              keepalive_expiry=30.0)
        if pin_egress:
            # Admin-configured base_url: validated and pinned per request
            # (app.core.egress), pooled or not.
            from app.core.egress import pinned_async_client, Policy
            client = pinned_async_client(Policy.ADMIN, verify=verify, limits=limits)
        else:
            client = httpx.AsyncClient(verify=verify, limits=limits)
        clients[key] = client
    return client


async def close_pooled_clients() -> None:
    """Close this loop's pooled clients (app shutdown, tests)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    clients = _POOL.pop(loop, None) or {}
    for c in clients.values():
        try:
            await c.aclose()
        except Exception:  # noqa: BLE001
            pass


def error_text(resp: httpx.Response) -> str:
    """What a provider said went wrong: under ``error`` (OpenAI) or ``detail``
    (TypeSafe), as text, an object with a message, or a list of problems."""
    try:
        body = resp.json()
        said = body.get("error") or body.get("detail") or body.get("message")
    except Exception:
        return resp.text[:200].strip()
    if isinstance(said, list) and said:
        said = said[0]
    if isinstance(said, dict):
        said = said.get("message") or said.get("msg")
    return str(said or "")[:200].strip()


class DecisionClient:
    """One provider endpoint. ``base_url`` is the API root including its
    version segment (``https://api.openai.com/v1``); the format's path is
    appended (``/decisions`` or ``/systemone``) unless overridden."""

    def __init__(self, *, base_url: str, api_key: Optional[str], settings: dict,
                 headers: Optional[dict] = None, verify_ssl: bool = True, pin_egress: bool = False):
        # A query on the admin's base_url (a gateway's ?api-version=) rides on
        # the request as params; appended as text it would precede the path.
        parts = urlsplit(base_url)
        self.query = parse_qsl(parts.query, keep_blank_values=True)
        self.base_url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")).rstrip("/")
        self.api_key = api_key
        self.settings = settings
        self.headers = dict(headers or {})
        self.verify_ssl = verify_ssl
        self.pin_egress = pin_egress

    async def _post(self, url: str, body: dict, headers: dict, timeout: float) -> httpx.Response:
        if TRANSPORT_OVERRIDE is not None:
            async with httpx.AsyncClient(transport=TRANSPORT_OVERRIDE, timeout=timeout) as http:
                return await http.post(url, json=body, headers=headers, params=self.query or None)
        http = _pooled_client(self.verify_ssl, self.pin_egress)
        return await http.post(url, json=body, headers=headers, params=self.query or None, timeout=timeout)

    async def decide(self, input_value: Any, questions: list[dict], *,
                     timeout_ms: Optional[int] = None) -> DecisionResult:
        s = self.settings
        validate_questions(questions, max_questions=s["max_questions"], question_types=s["question_types"])
        fmt = s["decision_format"]
        body = build_request_body(fmt, s["api_model_id"], input_value, questions, keep_alive=s.get("keep_alive"))
        headers = {"Content-Type": "application/json", **self.headers}
        if self.api_key:
            headers.setdefault("Authorization", f"Bearer {self.api_key}")
        url = self.base_url + s["decision_path"]
        timeout_ms = int(timeout_ms or s["timeout_ms"])
        started = time.monotonic()
        try:
            resp = await self._post(url, body, headers, timeout_ms / 1000.0)
        except httpx.TimeoutException as exc:
            raise DecisionError(f"Decision request timed out after {timeout_ms} ms", transient=True) from exc
        except httpx.HTTPError as exc:
            transient = isinstance(exc, (httpx.TransportError,))
            raise DecisionError(f"Decision request failed: {exc.__class__.__name__}", transient=transient) from exc
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code >= 400:
            status, msg = resp.status_code, error_text(resp)
            raise DecisionError(
                f"Decision provider returned {status}" + (f": {msg}" if msg else ""), status_code=status,
                retry_after=parse_retry_after(resp.headers.get("retry-after")),
                transient=status in (408, 409, 425, 429) or status >= 500,
            )
        try:
            raw = resp.json()
        except ValueError as exc:
            raise DecisionError("Decision provider returned invalid JSON") from exc
        answers = answers_from_openai(raw, questions) if fmt == "openai" else answers_from_systemone(raw, questions)
        usage = raw.get("usage") or {}
        return DecisionResult(
            answers=answers,
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            latency_ms=latency_ms,
            model=raw.get("model"),
        )


def base_url_for(provider: Any) -> Optional[str]:
    """API root for a provider's decision endpoint, or None if unsupported."""
    cfg = getattr(provider, "additional_config", None) or {}
    ptype = getattr(provider, "provider_type", None)
    if ptype == "openai":
        return cfg.get("base_url") or "https://api.openai.com/v1"
    if is_openai_compatible(ptype):
        return cfg.get("base_url")
    if ptype == "typesafe":
        return TYPESAFE_BASE_URL
    if ptype == "azure":
        # Admins paste whatever the portal showed (…/openai/v1, a deployment's
        # target URI with ?api-version=…). Every decision route hangs off the
        # resource root, so normalize to it and let the path pick the route.
        endpoint = cfg.get("endpoint_url") or ""
        if not endpoint.strip():
            return None
        from app.ai.llm.llm import _azure_gateway, _azure_resource_root
        if _azure_gateway(endpoint) is not None:
            # A gateway republishing the dated OpenAI API serves no decision
            # route, and none can be derived from its path.
            raise DecisionError(
                "Decision models can't be reached through an API gateway URL (…/deployments/…): "
                "use the Azure resource endpoint."
            )
        return _azure_resource_root(endpoint) or None
    return None


TYPESAFE_BASE_URL = "https://api.typesafe.ai/v1"


# Provider types a decision model may be configured on. Bedrock has no
# decision API (AWS ships Strands Decider as weights / a SageMaker endpoint);
# Anthropic, Google and Vertex have none either.
DECISION_PROVIDER_TYPES = ("openai", "azure", *OPENAI_COMPATIBLE_PROVIDER_TYPES, "typesafe")

# Providers that serve decision models only (no chat API).
DECISION_ONLY_PROVIDER_TYPES = ("typesafe",)
