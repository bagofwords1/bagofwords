"""Turn an OpenAPI 3.x / Swagger 2.0 document into Custom API endpoint definitions.

The Custom API connector stores its tools as a list of endpoint dicts
(``{name, method, path, description, parameters: [{name, in, type, ...}]}`` —
see ``CustomApiClient``). This module reads a spec (JSON or YAML text, or a URL
fetched through the admin egress policy) and returns one *candidate* per
operation, already converted to that shape, so the connect form can let the
admin pick which operations become tools. Nothing here persists anything.

Conversion rules (kept deliberately conservative — an operation the client
cannot call correctly is returned with ``supported=False`` and a reason, never
silently mangled):

* ``$ref`` — only internal ``#/...`` references are resolved; a cycle or an
  external reference degrades to a plain ``{"type": "object"}`` and a warning.
* parameters — path-level and operation-level are merged (operation wins);
  ``cookie`` parameters are dropped with a warning (the client cannot send
  them; a *required* one makes the operation unsupported).
* request body — a JSON object body is flattened into one ``in: "body"``
  parameter per top-level property, which is exactly how the client rebuilds
  the JSON body. Non-JSON bodies (multipart, form, XML) and JSON bodies whose
  root is not an object (an array, a string) are unsupported.
* names — ``operationId`` sanitized to the tool-name alphabet (FastAPI's
  generated ``<func>_<path>_<method>`` ids are shortened back to ``<func>``),
  else ``<method>_<path>``; de-duplicated with ``_2``, ``_3``…
* write methods keep the connector's default approval policy (no ``confirm``
  key is emitted), so imported POST/PUT/PATCH/DELETE tools still ask first.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import yaml

from app.core.egress import Policy, pinned_async_client

MAX_SPEC_BYTES = 10_000_000
MAX_OPERATIONS = 2_000
MAX_REF_DEPTH = 24
# A single parameter schema larger than this (serialized) is reduced to its
# bare type — a tool input schema that size costs more context than it helps.
MAX_PARAM_SCHEMA_CHARS = 8_000
MAX_DESCRIPTION_CHARS = 1_000
TOOL_NAME_MAX = 64
FETCH_TIMEOUT_SECONDS = 20.0

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
_IGNORED_METHODS = ("head", "options", "trace")
_PARAM_TYPES = ("string", "number", "integer", "boolean", "object", "array")
_NAME_BAD_CHARS = re.compile(r"[^A-Za-z0-9_-]+")


class OpenAPIImportError(ValueError):
    """The input is not a usable OpenAPI/Swagger document (or could not be fetched)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason  # stable short code: not_a_spec | parse_error | too_large | fetch_failed
        self.detail = detail or reason


# ─── parsing ────────────────────────────────────────────────────────────────

class _NoAliasSafeLoader(yaml.SafeLoader):
    """SafeLoader that refuses YAML aliases (``*ref``): specs never need them
    and they are the vector for exponential "billion laughs" expansion."""

    def compose_node(self, parent, index):  # type: ignore[override]
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not supported in imported specs")
        return super().compose_node(parent, index)


def parse_spec_text(text: str) -> Dict[str, Any]:
    """JSON first (fast, exact), then YAML. Returns the document as a dict."""
    if text is None or not str(text).strip():
        raise OpenAPIImportError("not_a_spec", "The spec is empty.")
    if len(text.encode("utf-8", errors="ignore")) > MAX_SPEC_BYTES:
        raise OpenAPIImportError("too_large", f"The spec is larger than {MAX_SPEC_BYTES // 1_000_000} MB.")
    doc: Any = None
    stripped = text.lstrip()
    if stripped[:1] in ("{", "["):
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            doc = None
    if doc is None:
        try:
            doc = yaml.load(text, Loader=_NoAliasSafeLoader)  # noqa: S506 — SafeLoader subclass
        except yaml.YAMLError as e:
            raise OpenAPIImportError("parse_error", f"Not valid JSON or YAML: {str(e)[:200]}") from None
    if not isinstance(doc, dict):
        raise OpenAPIImportError("not_a_spec", "The document is not a JSON/YAML object.")
    if not (_is_v3(doc) or _is_v2(doc)):
        raise OpenAPIImportError(
            "not_a_spec",
            "No 'openapi: 3.x' or 'swagger: \"2.0\"' field — this does not look like an OpenAPI or Swagger document.",
        )
    if not isinstance(doc.get("paths"), dict):
        raise OpenAPIImportError("not_a_spec", "The spec has no 'paths' object.")
    return doc


async def fetch_spec_text(url: str) -> str:
    """GET a spec URL through the admin egress policy (cloud metadata and
    link-local always refused; private ranges per ``block_private_outbound``),
    re-checked on every redirect hop. Size-capped while streaming."""
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise OpenAPIImportError("fetch_failed", "The URL must start with http:// or https://.")
    try:
        async with pinned_async_client(
            Policy.ADMIN, timeout=FETCH_TIMEOUT_SECONDS, follow_redirects=True, max_redirects=5,
        ) as client:
            async with client.stream(
                "GET", url.strip(),
                headers={"Accept": "application/json, application/yaml, text/yaml, */*;q=0.5"},
            ) as resp:
                if resp.status_code >= 400:
                    raise OpenAPIImportError("fetch_failed", f"The server answered HTTP {resp.status_code}.")
                chunks: List[bytes] = []
                size = 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_SPEC_BYTES:
                        raise OpenAPIImportError(
                            "too_large", f"The spec is larger than {MAX_SPEC_BYTES // 1_000_000} MB.",
                        )
                    chunks.append(chunk)
                return b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
    except OpenAPIImportError:
        raise
    except Exception as e:  # network, TLS, egress refusal — all surface as one reason
        raise OpenAPIImportError("fetch_failed", f"Could not fetch the spec: {str(e)[:200]}") from None


def _is_v3(doc: Dict[str, Any]) -> bool:
    return isinstance(doc.get("openapi"), str) and doc["openapi"].startswith("3.")


def _is_v2(doc: Dict[str, Any]) -> bool:
    return str(doc.get("swagger", "")).startswith("2")


# ─── $ref resolution ───────────────────────────────────────────────────────

class _Resolver:
    def __init__(self, doc: Dict[str, Any]):
        self.doc = doc
        self.warnings: List[str] = []

    def _pointer(self, ref: str) -> Any:
        node: Any = self.doc
        for raw in ref[2:].split("/") if ref.startswith("#/") else []:
            key = raw.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict) and key in node:
                node = node[key]
            elif isinstance(node, list) and key.isdigit() and int(key) < len(node):
                node = node[int(key)]
            else:
                return None
        return node

    def deref(self, node: Any) -> Any:
        """Shallow: follow a chain of ``$ref`` at the top of ``node`` only."""
        seen = set()
        while isinstance(node, dict) and isinstance(node.get("$ref"), str):
            ref = node["$ref"]
            if ref in seen or not ref.startswith("#/"):
                return {}
            seen.add(ref)
            target = self._pointer(ref)
            if target is None:
                return {}
            node = target
        return node

    def resolve(self, node: Any, _stack: Tuple[str, ...] = (), _depth: int = 0) -> Any:
        """Deep copy of ``node`` with every internal ``$ref`` inlined."""
        if _depth > MAX_REF_DEPTH:
            return {"type": "object"}
        if isinstance(node, list):
            return [self.resolve(v, _stack, _depth + 1) for v in node]
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str):
            if not ref.startswith("#/"):
                self.warnings.append(f"external $ref not resolved: {ref[:120]}")
                return {"type": "object"}
            if ref in _stack:
                # Recursive schema (a tree node holding children of its own
                # type): stop at the second visit.
                return {"type": "object"}
            target = self._pointer(ref)
            if target is None:
                self.warnings.append(f"$ref target missing: {ref[:120]}")
                return {"type": "object"}
            resolved = self.resolve(target, _stack + (ref,), _depth + 1)
            siblings = {k: v for k, v in node.items() if k != "$ref"}
            if siblings and isinstance(resolved, dict):
                resolved = {**resolved, **self.resolve(siblings, _stack, _depth + 1)}
            return resolved
        return {k: self.resolve(v, _stack, _depth + 1) for k, v in node.items()}


# ─── schema helpers ────────────────────────────────────────────────────────

def _strip_null_variant(schema: Dict[str, Any]) -> Dict[str, Any]:
    """``anyOf: [X, {type: null}]`` (FastAPI's Optional[X]) → X; 3.1
    ``type: [X, "null"]`` → X; ``nullable`` dropped."""
    if not isinstance(schema, dict):
        return {}
    s = dict(schema)
    for key in ("anyOf", "oneOf"):
        variants = s.get(key)
        if isinstance(variants, list):
            non_null = [v for v in variants if not (isinstance(v, dict) and v.get("type") == "null")]
            if len(non_null) == 1 and len(non_null) < len(variants):
                merged = {k: v for k, v in s.items() if k != key}
                merged.update(non_null[0] if isinstance(non_null[0], dict) else {})
                s = merged
    t = s.get("type")
    if isinstance(t, list):
        non_null_t = [x for x in t if x != "null"]
        s["type"] = non_null_t[0] if len(non_null_t) == 1 else (non_null_t or ["string"])[0]
    s.pop("nullable", None)
    return s


def _merge_all_of(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Flatten ``allOf`` of object schemas (common for composed request bodies)."""
    parts = schema.get("allOf")
    if not isinstance(parts, list):
        return schema
    merged: Dict[str, Any] = {k: v for k, v in schema.items() if k != "allOf"}
    props: Dict[str, Any] = dict(merged.get("properties") or {})
    required: List[str] = list(merged.get("required") or [])
    for p in parts:
        p = _merge_all_of(_strip_null_variant(p)) if isinstance(p, dict) else {}
        props.update(p.get("properties") or {})
        required.extend(r for r in (p.get("required") or []) if r not in required)
        for k, v in p.items():
            if k not in ("properties", "required") and k not in merged:
                merged[k] = v
    if props:
        merged["properties"] = props
        merged.setdefault("type", "object")
    if required:
        merged["required"] = required
    return merged


def _schema_type(schema: Dict[str, Any]) -> str:
    t = schema.get("type")
    if t in _PARAM_TYPES:
        return t
    if "properties" in schema or "additionalProperties" in schema:
        return "object"
    if "items" in schema:
        return "array"
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        first = schema["enum"][0]
        if isinstance(first, bool):
            return "boolean"
        if isinstance(first, int):
            return "integer"
        if isinstance(first, float):
            return "number"
    return "string"


_SCHEMA_NOISE_KEYS = ("title", "xml", "externalDocs", "x-originalParamName")


def _clean_schema(schema: Any) -> Any:
    """Drop presentation-only keys (``title`` etc.) recursively — they cost
    context and tell the model nothing the property name doesn't."""
    if isinstance(schema, list):
        return [_clean_schema(v) for v in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for k, v in schema.items():
        if k in _SCHEMA_NOISE_KEYS:
            continue
        if k == "properties" and isinstance(v, dict):
            out[k] = {pk: _clean_schema(pv) for pk, pv in v.items()}
        else:
            out[k] = _clean_schema(v)
    return out


def _param_from_schema(
    name: str, location: str, schema: Dict[str, Any], *, required: bool, description: str,
    warnings: List[str],
) -> Dict[str, Any]:
    schema = _clean_schema(_merge_all_of(_strip_null_variant(schema or {})))
    ptype = _schema_type(schema)
    param: Dict[str, Any] = {"name": name, "in": location, "type": ptype}
    desc = (description or schema.get("description") or "").strip()
    if desc:
        param["description"] = desc[:MAX_DESCRIPTION_CHARS]
    if required:
        param["required"] = True
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        param["enum"] = schema["enum"]
    if "default" in schema and schema["default"] is not None:
        param["default"] = schema["default"]
    example = schema.get("example")
    if example is None and isinstance(schema.get("examples"), list) and schema["examples"]:
        example = schema["examples"][0]
    if example is not None:
        param["example"] = example
    # Anything structured beyond a flat scalar/array-of-scalars keeps its full
    # shape through the client's `schema` escape hatch.
    structured = ptype == "object" or any(k in schema for k in ("oneOf", "anyOf", "allOf"))
    if ptype == "array" and isinstance(schema.get("items"), dict):
        items = schema["items"]
        if _schema_type(items) in ("object", "array") or any(k in items for k in ("oneOf", "anyOf")):
            structured = True
        else:
            param["items"] = items
    if structured:
        full = {k: v for k, v in schema.items() if k != "description"}
        if len(json.dumps(full, default=str)) > MAX_PARAM_SCHEMA_CHARS:
            warnings.append(f"schema of '{name}' was too large and was simplified to '{ptype}'")
        else:
            param["schema"] = full
    return param


# ─── naming ────────────────────────────────────────────────────────────────

def _slug(text: str) -> str:
    return _NAME_BAD_CHARS.sub("_", text).strip("_").lower()


def _path_slug(path: str) -> str:
    segs = []
    for seg in path.strip("/").split("/"):
        if not seg:
            continue
        if seg.startswith("{") and seg.endswith("}"):
            segs.append("by_" + _slug(seg[1:-1]))
        else:
            segs.append(_slug(seg))
    return "_".join(s for s in segs if s)


def _tool_name(method: str, path: str, operation_id: Optional[str]) -> Tuple[str, bool]:
    """Returns (name, generated) — generated=True when there was no operationId."""
    if operation_id and str(operation_id).strip():
        raw = _NAME_BAD_CHARS.sub("_", str(operation_id).strip()).strip("_")
        # FastAPI's default operationId is "<function>" + "<path sanitized>" +
        # "_<method>" (e.g. list_reports_api_reports_get); keep "<function>".
        fastapi_suffix = "_" + re.sub(r"\W", "_", path).strip("_") + "_" + method
        fastapi_suffix = re.sub(r"_+", "_", fastapi_suffix)
        collapsed = re.sub(r"_+", "_", raw)
        if collapsed.lower().endswith(fastapi_suffix.lower()) and len(collapsed) > len(fastapi_suffix):
            raw = collapsed[: -len(fastapi_suffix)]
        return raw[:TOOL_NAME_MAX].rstrip("_-") or f"{method}_op", False
    return (f"{method}_{_path_slug(path)}".rstrip("_") or method)[:TOOL_NAME_MAX], True


def _dedupe(name: str, taken: set) -> str:
    if name not in taken:
        return name
    i = 2
    while True:
        suffix = f"_{i}"
        candidate = name[: TOOL_NAME_MAX - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
        i += 1


# ─── base URL / auth hints ─────────────────────────────────────────────────

def _base_url(doc: Dict[str, Any], source_url: Optional[str]) -> Optional[str]:
    if _is_v3(doc):
        servers = doc.get("servers") or []
        if servers and isinstance(servers[0], dict) and servers[0].get("url"):
            url = str(servers[0]["url"])
            for var, spec in (servers[0].get("variables") or {}).items():
                if isinstance(spec, dict) and "default" in spec:
                    url = url.replace("{" + var + "}", str(spec["default"]))
            if url.startswith(("http://", "https://")):
                return url.rstrip("/")
            if source_url:
                return urljoin(source_url, url).rstrip("/")
            return None
    else:
        host = doc.get("host")
        base_path = (doc.get("basePath") or "").rstrip("/")
        if host:
            schemes = doc.get("schemes") or []
            scheme = "https" if "https" in schemes or not schemes else schemes[0]
            return f"{scheme}://{host}{base_path}"
        if source_url:
            p = urlsplit(source_url)
            return f"{p.scheme}://{p.netloc}{base_path}"
        return None
    if source_url:
        p = urlsplit(source_url)
        return f"{p.scheme}://{p.netloc}"
    return None


def _auth_hint(doc: Dict[str, Any]) -> Dict[str, Any]:
    """Suggest the connector auth type from the spec's security schemes.

    Returns ``{"type": none|bearer|basic|api_key|oauth_app, ...}`` plus
    ``headers``: extra apiKey-in-header names the same requirement needs
    (e.g. an org/tenant header next to a bearer token). Never secrets."""
    schemes = (doc.get("components") or {}).get("securitySchemes") if _is_v3(doc) else doc.get("securityDefinitions")
    schemes = schemes if isinstance(schemes, dict) else {}
    if not schemes:
        return {"type": "none", "headers": []}
    # Order: the global requirement's schemes first, then the rest.
    ordered: List[str] = []
    for req in doc.get("security") or []:
        if isinstance(req, dict):
            ordered.extend(k for k in req if k in schemes and k not in ordered)
    in_requirement = list(ordered)
    ordered.extend(k for k in schemes if k not in ordered)

    hint: Dict[str, Any] = {"type": "none", "headers": []}
    primary = None
    for key in ordered:
        s = schemes.get(key) or {}
        st = (s.get("type") or "").lower()
        scheme = (s.get("scheme") or "").lower()
        if st == "http" and scheme == "bearer":
            primary = {"type": "bearer", "scheme": key}
        elif (st == "http" and scheme == "basic") or st == "basic":
            primary = {"type": "basic", "scheme": key}
        elif st in ("oauth2", "openidconnect"):
            flows = s.get("flows") or {}
            code = flows.get("authorizationCode") if isinstance(flows, dict) else None
            if st == "oauth2" and not flows and s.get("flow") in ("accessCode",):  # Swagger 2
                code = {"authorizationUrl": s.get("authorizationUrl"), "tokenUrl": s.get("tokenUrl"), "scopes": s.get("scopes")}
            if code:
                primary = {
                    "type": "oauth_app", "scheme": key,
                    "authorize_url": code.get("authorizationUrl") or "",
                    "token_url": code.get("tokenUrl") or "",
                    "scopes": " ".join((code.get("scopes") or {}).keys()),
                }
            else:
                # password / clientCredentials / implicit: the admin pastes a token.
                primary = {"type": "bearer", "scheme": key}
        elif st == "apikey" and (s.get("in") or "").lower() == "header":
            primary = {"type": "api_key", "scheme": key, "header_name": s.get("name") or "X-API-Key"}
        if primary:
            break
    if primary:
        hint.update(primary)
    # Other header apiKeys required alongside the primary scheme → suggested
    # custom headers (values left blank for the admin).
    for key in in_requirement:
        if primary and key == primary.get("scheme"):
            continue
        s = schemes.get(key) or {}
        if (s.get("type") or "").lower() == "apikey" and (s.get("in") or "").lower() == "header" and s.get("name"):
            hint["headers"].append(s["name"])
    hint.pop("scheme", None)
    return hint


# ─── operations ────────────────────────────────────────────────────────────

@dataclass
class _OpContext:
    resolver: _Resolver
    is_v3: bool
    warnings: List[str] = field(default_factory=list)


def _json_media(content: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(content, dict):
        return None
    for mt, media in content.items():
        base = mt.split(";")[0].strip().lower()
        if base == "application/json" or base.endswith("+json") or base == "*/*":
            return media if isinstance(media, dict) else {}
    return None


def _body_params(schema: Dict[str, Any], ctx: _OpContext) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    schema = _merge_all_of(_strip_null_variant(schema or {}))
    stype = _schema_type(schema) if schema else "object"
    if stype != "object":
        return None, f"JSON body is not an object ({stype})"
    props = schema.get("properties") or {}
    if not props:
        if schema.get("additionalProperties") not in (None, False):
            ctx.warnings.append("free-form JSON body: extra arguments are sent as body fields")
        return [], None
    required = set(schema.get("required") or [])
    out = []
    for pname, pschema in props.items():
        pschema = pschema if isinstance(pschema, dict) else {}
        if pschema.get("readOnly"):
            continue
        out.append(_param_from_schema(
            # The client always sends a JSON object for body-capable methods
            # (even when the spec calls the body optional), so the schema's own
            # `required` list is what the server will enforce.
            pname, "body", pschema, required=pname in required,
            description=pschema.get("description") or "", warnings=ctx.warnings,
        ))
    return out, None


def _convert_operation(
    path: str, method: str, op: Dict[str, Any], path_params: List[Any], ctx: _OpContext,
) -> Dict[str, Any]:
    res = ctx.resolver
    ctx.warnings = []
    unsupported: Optional[str] = None

    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for raw in list(path_params or []) + list(op.get("parameters") or []):
        p = res.deref(raw)
        if isinstance(p, dict) and p.get("name") and p.get("in"):
            merged[(p["name"], p["in"])] = p

    params: List[Dict[str, Any]] = []
    body_schema_v2 = None
    for (pname, loc), p in merged.items():
        loc = loc.lower()
        if loc == "body":  # Swagger 2 body parameter
            body_schema_v2 = res.resolve(p.get("schema") or {})
            continue
        if loc == "formdata":
            unsupported = "form-data request body"
            continue
        if loc == "cookie":
            if p.get("required"):
                unsupported = f"required cookie parameter '{pname}'"
            else:
                ctx.warnings.append(f"cookie parameter '{pname}' dropped")
            continue
        if loc not in ("query", "path", "header"):
            continue
        if ctx.is_v3 or "schema" in p:
            schema = res.resolve(p.get("schema") or {})
        else:  # Swagger 2: type/items/enum/default live on the parameter itself
            schema = {k: res.resolve(v) for k, v in p.items() if k in ("type", "items", "enum", "default", "format")}
        params.append(_param_from_schema(
            pname, loc, schema, required=bool(p.get("required")) or loc == "path",
            description=p.get("description") or "", warnings=ctx.warnings,
        ))

    taken = {(p["name"]) for p in params}
    body_params: Optional[List[Dict[str, Any]]] = []
    if ctx.is_v3 and op.get("requestBody"):
        rb = res.deref(op["requestBody"])
        content = rb.get("content") or {}
        media = _json_media(content)
        if media is None:
            kinds = ", ".join(sorted(k.split(";")[0] for k in content)) or "unknown"
            unsupported = unsupported or f"non-JSON request body ({kinds})"
        else:
            body_params, why = _body_params(res.resolve(media.get("schema") or {}), ctx)
            unsupported = unsupported or why
    elif body_schema_v2 is not None:
        body_params, why = _body_params(body_schema_v2, ctx)
        unsupported = unsupported or why
    for bp in body_params or []:
        if bp["name"] in taken:
            ctx.warnings.append(f"body field '{bp['name']}' clashes with a parameter of the same name and was skipped")
            continue
        taken.add(bp["name"])
        params.append(bp)

    summary = (op.get("summary") or "").strip()
    description = (op.get("description") or "").strip()
    text = summary
    if description and description != summary:
        text = f"{summary}. {description}" if summary else description
    endpoint: Dict[str, Any] = {
        "method": method.upper(),
        "path": path,
        "description": text[:MAX_DESCRIPTION_CHARS],
    }
    if params:
        endpoint["parameters"] = params
    if op.get("deprecated"):
        ctx.warnings.append("operation is marked deprecated")

    return {
        "operation_id": op.get("operationId"),
        "summary": summary or description[:160],
        "deprecated": bool(op.get("deprecated")),
        "supported": unsupported is None,
        "unsupported_reason": unsupported,
        "warnings": list(dict.fromkeys(ctx.warnings)),
        "endpoint": endpoint,
    }


def convert_spec(doc: Dict[str, Any], *, source_url: Optional[str] = None) -> Dict[str, Any]:
    """The whole conversion: spec dict → {info, base_url, auth, operations, warnings}."""
    resolver = _Resolver(doc)
    ctx = _OpContext(resolver=resolver, is_v3=_is_v3(doc))
    info = doc.get("info") if isinstance(doc.get("info"), dict) else {}
    operations: List[Dict[str, Any]] = []
    taken_names: set = set()
    truncated = False

    for path, item in (doc.get("paths") or {}).items():
        item = resolver.deref(item)
        if not isinstance(item, dict) or not isinstance(path, str):
            continue
        path_params = item.get("parameters") or []
        for method, op in item.items():
            m = str(method).lower()
            if m in _IGNORED_METHODS or m not in HTTP_METHODS or not isinstance(op, dict):
                continue
            if len(operations) >= MAX_OPERATIONS:
                truncated = True
                break
            converted = _convert_operation(path, m, op, path_params, ctx)
            name, generated = _tool_name(m, path, op.get("operationId"))
            name = _dedupe(name, taken_names)
            taken_names.add(name)
            converted["endpoint"] = {"name": name, **converted["endpoint"]}
            converted["name_generated"] = generated
            tags = op.get("tags") if isinstance(op.get("tags"), list) else []
            converted["tag"] = str(tags[0]) if tags else "default"
            converted["key"] = f"{m.upper()} {path}"
            operations.append(converted)
        if truncated:
            break

    warnings = list(dict.fromkeys(resolver.warnings))
    if truncated:
        warnings.append(f"only the first {MAX_OPERATIONS} operations were read")
    return {
        "spec_version": str(doc.get("openapi") or doc.get("swagger")),
        "title": str(info.get("title") or "Untitled API"),
        "version": str(info.get("version") or ""),
        "description": str(info.get("description") or "")[:MAX_DESCRIPTION_CHARS],
        "base_url": _base_url(doc, source_url),
        "auth": _auth_hint(doc),
        "operations": operations,
        "warnings": warnings,
    }


async def import_openapi(*, spec: Optional[str] = None, url: Optional[str] = None) -> Dict[str, Any]:
    """Entry point for the route: exactly one of ``spec`` (text) or ``url``."""
    if bool(spec and spec.strip()) == bool(url and url.strip()):
        raise OpenAPIImportError("not_a_spec", "Provide either the spec text or a URL.")
    text = spec if spec and spec.strip() else await fetch_spec_text(url or "")
    doc = parse_spec_text(text)
    return convert_spec(doc, source_url=(url.strip() if url else None))
