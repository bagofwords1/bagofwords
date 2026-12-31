"""Invoke an agent adapter on a shared SageMaker chat-completions container."""

import asyncio
import json
import logging
import uuid

from botocore.exceptions import ClientError

from app.ai.llm.clients.base import LLMClient
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import (
    LLMResponse,
    LLMUsage,
    MessageStopEvent,
    TextDeltaEvent,
    ToolUseCompleteEvent,
    ToolUseStartEvent,
    UsageEvent,
)
from app.services.model_training.aws import session


def compact_tool_schema(schema):
    """Preserve JSON Schema validation while omitting verbose authoring annotations."""
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key in {"examples", "title", "$comment"}:
            continue
        if key == "description":
            continue
        if key in {"properties", "$defs", "definitions", "patternProperties", "dependentSchemas"}:
            result[key] = {name: compact_tool_schema(child) for name, child in value.items()}
        elif key in {"anyOf", "oneOf", "allOf", "prefixItems"}:
            result[key] = [compact_tool_schema(child) for child in value]
        elif key in {"items", "additionalProperties", "not", "if", "then", "else", "contains"}:
            result[key] = compact_tool_schema(value)
        else:
            result[key] = value
    return result


_STOP_REASON_MAP = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens"}


class SageMakerClient(LLMClient):
    def __init__(self, provider):
        super().__init__()
        self.endpoint = provider.additional_config["endpoint"]
        self.runtime = session(provider).client("sagemaker-runtime")

    def _call(self, component, messages, tools=None, max_tokens=None):
        payload = {"messages": messages, "temperature": 0, "stream": False}
        if tools:
            translated = OpenAi._translate_tools(tools)
            for entry in translated:
                function = entry["function"]
                function["description"] = function.get("description", "").split("\n", 1)[0][:220]
                function["parameters"] = compact_tool_schema(function.get("parameters", {}))
            payload["tools"] = translated
            logging.getLogger(__name__).debug(
                "SageMaker planner request: %d message characters, %d tool characters, %d tools",
                len(json.dumps(messages)),
                len(json.dumps(translated)),
                len(translated),
            )
        if max_tokens:
            payload["max_tokens"] = max_tokens
        try:
            return self._invoke(component, payload)
        except ClientError as exc:
            message = exc.response["Error"].get("Message", "").lower()
            if not tools or "maximum context length" not in message:
                raise
            # Wider enterprise catalogs can exceed the shared base's window
            # even with compact schemas. Keep the evidence and system rules
            # intact; offer the BI tools and the route back to the generalist.
            core = {
                "route_model",
                "read_instruction",
                "search_instructions",
                "inspect_data",
                "describe_tables",
                "create_data",
                "create_artifact",
                "search_tools",
                "call_tool",
                "read_file",
                "clarify",
            }
            selected = [tool for tool in payload["tools"] if tool["function"]["name"] in core]
            if not selected or len(selected) == len(payload["tools"]):
                raise
            payload["tools"] = selected
            return self._invoke(component, payload)

    def _invoke(self, component, payload):
        resp = self.runtime.invoke_endpoint(
            EndpointName=self.endpoint,
            InferenceComponentName=component,
            ContentType="application/json",
            Body=json.dumps(payload),
        )
        with resp["Body"] as body:
            result = json.load(body)
        if "choices" not in result:
            raise ValueError("SageMaker endpoint must serve chat completions")
        choice = result["choices"][0]
        usage = result.get("usage") or {}
        return choice["message"], LLMUsage(
            prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0)
        ), choice.get("finish_reason")

    @staticmethod
    def _messages(prompt, system, images):
        if images:
            raise ValueError("This adapter accepts text only")
        return ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]

    def inference(self, model_id, prompt, images=None, system=None, thinking=None):
        message, usage, _ = self._call(model_id, self._messages(prompt, system, images))
        self._set_last_usage(usage)
        return LLMResponse(text=message.get("content") or "", usage=usage)

    async def inference_stream(self, model_id, prompt, images=None, *, max_output_tokens=None, thinking=None):
        message, usage, finish_reason = await asyncio.to_thread(
            self._call, model_id, self._messages(prompt, None, images), None, max_output_tokens
        )
        self._set_last_usage(usage)
        if max_output_tokens is not None and finish_reason == "length":
            raise ValueError("Model output limit reached")
        yield message.get("content") or ""

    async def inference_stream_v2(
        self, model_id, messages, system=None, tools=None, images=None, thinking=None, disable_parallel_tools=True
    ):
        if images:
            raise ValueError("This adapter accepts text only")
        turns = ([{"role": "system", "content": system}] if system else []) + OpenAi._translate_messages(messages)
        message, usage, finish_reason = await asyncio.to_thread(self._call, model_id, turns, tools)
        self._set_last_usage(usage)
        if message.get("content"):
            yield TextDeltaEvent(text=message["content"])
        calls = message.get("tool_calls") or []
        for call in calls:
            ident = call.get("id") or str(uuid.uuid4())
            fn = call["function"]
            args = fn["arguments"]
            yield ToolUseStartEvent(id=ident, name=fn["name"])
            try:
                parsed = json.loads(args) if isinstance(args, str) else args
            except json.JSONDecodeError:
                if finish_reason != "length":
                    raise
                # Cut off mid-arguments: leave the call unfinished, so the
                # planner reports the output limit instead of running it.
                continue
            yield ToolUseCompleteEvent(id=ident, name=fn["name"], input=parsed)
        yield UsageEvent(input_tokens=usage.prompt_tokens, output_tokens=usage.completion_tokens)
        # Some servers report "stop" (or nothing) alongside tool calls.
        if calls and finish_reason in (None, "stop"):
            stop_reason = "tool_use"
        else:
            stop_reason = _STOP_REASON_MAP.get(finish_reason, "other") if finish_reason else "end_turn"
        yield MessageStopEvent(stop_reason=stop_reason, raw_stop_reason=finish_reason)
