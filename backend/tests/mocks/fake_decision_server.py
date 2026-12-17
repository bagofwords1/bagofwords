"""Fake decision-model server for tests (an httpx transport, not a socket).

Serves both wire formats the app speaks:

- OpenAI Decisions: ``POST …/decisions`` with ``input`` + a ``questions`` array,
  answering an ``answers`` array in question order.
- System One: ``POST …/systemone`` with ``state`` + a ``questions`` map,
  answering an ``answers`` map keyed by question name.

Every request is recorded (path, headers, JSON body) so tests can assert what
actually went over the wire. Answers are scripted per question type:

    server = FakeDecisionServer()
    server.pick("model-b", confidence=0.91)    # choice questions pick this key
    server.fail(503)                           # or: every call errors
    server.delay(2.0)                          # or: every call stalls
    server.answer_with(fn)                     # per value: fn(state, question) -> key / probability
    server.limit_rps(50, retry_after=0.2)      # 429 + Retry-After above 50 requests/s
    server.fail_every(7, 503)                  # every 7th request errors (transient)

Counters: ``calls``, ``status_counts``, ``max_in_flight``.

Install it with the ``fake_decisions`` fixture in tests/e2e/test_decision_models.py
(it patches ``app.ai.llm.decisions.TRANSPORT_OVERRIDE``).
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

import httpx


class FakeDecisionServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._pick: Optional[str] = None
        self._confidence: float = 0.9
        self._status: Optional[int] = None
        self._delay: float = 0.0
        self._refuse: bool = False
        self._answer_fn = None
        self._rps: Optional[float] = None
        self._retry_after: Optional[float] = None
        self._window: list[float] = []
        self._fail_every: Optional[tuple[int, int]] = None
        self.status_counts: dict[int, int] = {}
        self.in_flight = 0
        self.max_in_flight = 0
        self._served = 0

    # ── scripting ────────────────────────────────────────────────────────
    def pick(self, value: str, confidence: float = 0.9) -> "FakeDecisionServer":
        self._pick, self._confidence = value, confidence
        return self

    def fail(self, status: int = 503) -> "FakeDecisionServer":
        self._status = status
        return self

    def delay(self, seconds: float) -> "FakeDecisionServer":
        self._delay = seconds
        return self

    def refuse(self) -> "FakeDecisionServer":
        self._refuse = True
        return self

    def answer_with(self, fn) -> "FakeDecisionServer":
        """fn(state, question) -> for choice: a choice key; predicate: a
        probability; score: a level index. None: refuse that question."""
        self._answer_fn = fn
        return self

    def limit_rps(self, rps: float, retry_after: Optional[float] = None) -> "FakeDecisionServer":
        self._rps, self._retry_after = rps, retry_after
        return self

    def fail_every(self, n: int, status: int = 503) -> "FakeDecisionServer":
        self._fail_every = (n, status)
        return self

    def answered_states(self) -> list:
        """The input of every request that got a 200."""
        return [r["json"].get("state", r["json"].get("input")) for r in self.requests if r.get("status") == 200]

    @property
    def calls(self) -> int:
        return len(self.requests)

    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(self._handle)

    # ── answering ────────────────────────────────────────────────────────
    def _choice_probs(self, keys: list[str]) -> dict[str, float]:
        if not keys:
            return {}
        top = self._pick if self._pick in keys else keys[0]
        rest = [k for k in keys if k != top]
        probs = {top: round(self._confidence, 4)}
        share = round((1 - self._confidence) / len(rest), 4) if rest else 0.0
        for k in rest:
            probs[k] = share
        return probs

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        import time as _time
        body = json.loads(request.content or b"{}")
        rec = {
            "path": request.url.path,
            "url": str(request.url),
            "headers": dict(request.headers),
            "json": body,
        }
        self.requests.append(rec)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            resp = await self._respond(request, body)
        finally:
            self.in_flight -= 1
        rec["status"] = resp.status_code
        self.status_counts[resp.status_code] = self.status_counts.get(resp.status_code, 0) + 1
        return resp

    async def _respond(self, request: httpx.Request, body: dict) -> httpx.Response:
        import time as _time
        if self._rps is not None:
            now = _time.monotonic()
            self._window = [t for t in self._window if now - t < 1.0]
            if len(self._window) >= self._rps:
                headers = {"Retry-After": str(self._retry_after)} if self._retry_after is not None else {}
                return httpx.Response(429, json={"error": {"message": "rate limited"}}, headers=headers)
            self._window.append(now)
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._status:
            return httpx.Response(self._status, json={"error": {"message": "scripted failure"}})
        if self._fail_every:
            self._served += 1
            n, status = self._fail_every
            if self._served % n == 0:
                return httpx.Response(status, json={"error": {"message": "scripted intermittent failure"}})
        if request.url.path.endswith("/systemone"):
            return httpx.Response(200, json=self._systemone(body))
        if request.url.path.endswith("/decisions"):
            return httpx.Response(200, json=self._openai(body))
        return httpx.Response(404, json={"error": {"message": "unknown path"}})

    def _scripted(self, state, q: dict):
        return self._answer_fn(state, q) if self._answer_fn else None

    def _probs_for(self, keys: list[str], top: Optional[str]) -> dict[str, float]:
        if top is None or top not in keys:
            return self._choice_probs(keys)
        rest = [k for k in keys if k != top]
        probs = {top: round(self._confidence, 4)}
        for k in rest:
            probs[k] = round((1 - self._confidence) / len(rest), 4)
        return probs

    def _openai(self, body: dict) -> dict:
        answers = []
        for q in body.get("questions") or []:
            name, qtype = q.get("name"), q.get("type")
            if self._refuse:
                answers.append({"type": "refusal", "name": name})
            elif qtype == "predicate":
                answers.append({"type": "predicate", "name": name, "probability": self._confidence})
            elif qtype == "choice":
                keys = [str(c.get("value")) for c in q.get("choices") or []]
                probs = self._choice_probs(keys)
                top = max(probs, key=probs.get) if probs else None
                answers.append({
                    "type": "choice", "name": name, "choice": top,
                    "probabilities": [{"value": k, "probability": p} for k, p in probs.items()],
                    "confidence": self._confidence,
                })
            elif qtype == "score":
                levels = q.get("levels") or []
                answers.append({
                    "type": "score", "name": name, "score": 0.0,
                    "probabilities": [
                        {"value": i, "label": lv.get("label"), "probability": 1.0 if i == 0 else 0.0}
                        for i, lv in enumerate(levels)
                    ],
                    "confidence": self._confidence,
                })
        return {"model": body.get("model"), "answers": answers,
                "usage": {"input_tokens": 120, "output_tokens": 0, "total_tokens": 120}}

    def _systemone(self, body: dict) -> dict:
        answers: dict[str, Any] = {}
        state = body.get("state")
        for name, q in (body.get("questions") or {}).items():
            qtype = q.get("type")
            if self._refuse:
                continue
            scripted = self._scripted(state, {"name": name, **q})
            if self._answer_fn is not None and scripted is None:
                continue
            if qtype == "noul":
                answers[name] = {"type": "noul", "noul": scripted if scripted is not None else self._confidence}
            elif qtype == "choice":
                probs = self._probs_for(list((q.get("criteria") or {}).keys()), scripted)
                top = max(probs, key=probs.get) if probs else None
                answers[name] = {"type": "choice", "choice": top,
                                 "confidence": self._confidence, "probabilities": probs}
            elif qtype == "score":
                crit = q.get("criteria") or []
                lvl = int(scripted) if scripted is not None else 0
                answers[name] = {
                    "type": "score", "score": float(lvl), "confidence": self._confidence,
                    "legend": {str(i): c for i, c in enumerate(crit)},
                    "probabilities": {str(i): (1.0 if i == lvl else 0.0) for i in range(len(crit))},
                }
        return {"model": body.get("model"), "answers": answers,
                "usage": {"input_tokens": 110, "output_tokens": 5}}
