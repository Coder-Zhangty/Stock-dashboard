"""Normalize provider protocols to chat messages; pin proxy requests to public DNS results."""
import asyncio
from contextlib import aclosing
from dataclasses import dataclass
import ipaddress
import json
import re
import socket
from time import monotonic
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import uuid4

import httpx

from app.services.alert_webhook import public_address

SUFFIX = {"openai_compatible": "/chat/completions", "openai_responses": "/responses",
          "anthropic_messages": "/messages", "gemini_native": "/models/{model}:{operation}"}
RETRY = {429, 502, 504}
PROBE = {"type": "function", "function": {"name": "canvas_probe", "description": "Return an inert chart compatibility marker",
         "parameters": {"type": "object", "properties": {"supported": {"type": "boolean"}}, "required": ["supported"]}}}
HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
BLOCKED_HEADERS = {"authorization", "x-api-key", "x-goog-api-key", "host", "origin", "connection", "content-length",
                   "transfer-encoding", "cookie", "upgrade", "expect", "trailer", "te", "accept-encoding", "content-type"}


class ProviderFailure(RuntimeError):
    def __init__(self, status, reason):
        self.status = status
        self.reason = reason
        super().__init__(f"AI provider ({status}): {reason}")


class DeviceBackup(ProviderFailure):
    def __init__(self):
        super().__init__(422, "The backup profile must be opened on this device.")


def is_device_direct(profile):
    mode = profile["routeMode"]
    if mode != "AUTO":
        return mode == "CLIENT_DIRECT"
    return urlsplit(profile["baseUrl"].strip()).hostname in {"localhost", "127.0.0.1", "::1"}


def endpoint(base, protocol, model="{model}", *, operation="generateContent"):
    base = base.strip()
    raw = base.endswith("#")
    parsed = urlsplit(base[:-1] if raw else base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.fragment
            or "\\" in base or any(char.isspace() for char in base)):
        raise ValueError("Use an HTTP(S) URL without credentials or fragments (a trailing # selects the exact endpoint)")
    if parsed.query:
        raise ValueError("Configure credentials with API keys or headers, not URL query parameters")
    _ = parsed.port
    escaped = quote(model, safe="") if model != "{model}" else model
    path = parsed.path.rstrip("/")
    if raw:
        path = parsed.path.replace("{model}", escaped)
        if not path or path == "/":
            raise ValueError("Provide a complete endpoint path before #")
    else:
        suffix = SUFFIX[protocol]
        if protocol == "gemini_native":
            path = re.sub(r"/models/[^/]+(?::(?:generateContent|streamGenerateContent))?$", "", path)
            if path.endswith("/models"):
                path = path[:-7]
        elif path.endswith(suffix):
            return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
        if not re.search(r"/v\d+(?:(?:beta|alpha)\d*)?(?:/|$)", path):
            path += "/v1beta" if protocol == "gemini_native" else "/v1"
        path += suffix.format(model=escaped, operation=operation)
    query = "alt=sse" if protocol == "gemini_native" and operation == "streamGenerateContent" else ""
    return urlunsplit((parsed.scheme, parsed.netloc, path, query, ""))


def models_url(profile):
    url = endpoint(profile["baseUrl"], profile["protocol"])
    parsed = urlsplit(url)
    suffix = SUFFIX[profile["protocol"]].split("/{model}")[0]
    if parsed.path.endswith(suffix):
        path = parsed.path[:-len(suffix)]
    elif "/models/" in parsed.path:
        path = parsed.path.split("/models/", 1)[0]
    elif re.search(r"/v\d+(?:beta|alpha)?$", parsed.path):
        path = parsed.path
    else:
        path = parsed.path.rsplit("/", 1)[0]
    return urlunsplit((parsed.scheme, parsed.netloc, path + "/models", "", ""))


def secret_values(keys, headers):
    values = {}
    if keys is not None:
        values["apiKeys"] = list(dict.fromkeys(item.get_secret_value().strip() for item in keys if item.get_secret_value().strip()))
        if any(len(key) > 2048 or not key.isascii() or any(c.isspace() or ord(c) < 32 for c in key) for key in values["apiKeys"]):
            raise ValueError("API keys must be single-line ASCII values")
    if headers is not None:
        clean = {}
        for name, secret in headers.items():
            value = secret.get_secret_value()
            lower = name.lower()
            if (not HEADER_NAME.fullmatch(name) or len(name) > 128 or lower in clean or lower in BLOCKED_HEADERS
                    or lower.startswith(("proxy-", "forwarded", "x-forwarded-", "sec-"))
                    or len(value) > 2048 or not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
                raise ValueError("Invalid or reserved custom request header")
            clean[lower] = value
        values["customHeaders"] = clean
    return values


async def approved_addresses(url):
    if url.scheme != "https":
        raise ProviderFailure(400, "Server proxy requires a public HTTPS endpoint; use device-direct for local HTTP")
    try:
        direct = ipaddress.ip_address(url.host)
    except ValueError:
        direct = None
    if direct is not None:
        addresses = [str(direct)]
    else:
        try:
            resolver = asyncio.get_running_loop()
            rows = await asyncio.wait_for(resolver.getaddrinfo(url.host, url.port or 443, type=socket.SOCK_STREAM), 3)
        except (OSError, TimeoutError) as exc:
            raise ProviderFailure(502, "Could not resolve the provider hostname") from exc
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
    if not addresses or any(not public_address(ipaddress.ip_address(ip)) for ip in addresses):
        raise ProviderFailure(400, "Server proxy only connects to public addresses")
    return addresses


def headers_for(profile, key):
    headers = dict(profile.get("customHeaders", {}))
    protocol = profile["protocol"]
    if protocol == "anthropic_messages":
        headers.setdefault("anthropic-version", "2023-06-01")
    if key:
        name, value = {"anthropic_messages": ("x-api-key", key), "gemini_native": ("x-goog-api-key", key)}.get(
            protocol, ("Authorization", f"Bearer {key}"))
        headers[name] = value
    return headers


def content_text(content):
    if isinstance(content, str):
        return content
    return "\n".join(item.get("text", "") for item in content or [] if isinstance(item, dict) and item.get("type") == "text")


def call_item(name, args, id_=None):
    return {"id": id_ or f"call_{uuid4().hex}", "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)}}


def arguments(call):
    try:
        result = json.loads(call["function"].get("arguments", "{}"))
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def request_body(protocol, body, stream):
    model, messages = body["model"], body["messages"]
    maximum = body.get("max_tokens", 2048)
    tools = [item["function"] for item in body.get("tools", [])]
    force = body.get("tool_choice")
    if force == "none":
        tools = []
    name = force.get("function", {}).get("name") if isinstance(force, dict) else None
    if protocol == "openai_compatible":
        result = {**body, "stream": stream, "messages": [
            {**turn, "tool_calls": [{k: call[k] for k in ("id", "type", "function")} for call in turn["tool_calls"]]}
            if turn.get("tool_calls") else turn for turn in messages
        ]}
        if force == "none":
            result.pop("tool_choice", None)
            result.pop("tools", None)
        if re.match(r"^(?:gpt-5|o[134])(?:-|$)", model) and "max_tokens" in result:
            result["max_completion_tokens"] = result.pop("max_tokens")
        return result
    system = "\n\n".join(content_text(m["content"]) for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if protocol == "openai_responses":
        items = []
        for turn in turns:
            if turn["role"] == "tool":
                items.append({"type": "function_call_output", "call_id": turn["tool_call_id"], "output": content_text(turn["content"])})
                continue
            if turn.get("content"):
                value = turn["content"]
                if isinstance(value, list):
                    value = [{"type": "input_text", "text": p["text"]} if p["type"] == "text" else
                             {"type": "input_image", "image_url": p["image_url"]["url"]} for p in value if p["type"] in {"text", "image_url"}]
                items.append({"role": turn["role"], "content": value})
            for call in turn.get("tool_calls", []):
                items.append({"type": "function_call", "call_id": call["id"], **call["function"]})
        result = {"model": model, "input": items, "max_output_tokens": max(16, maximum), "stream": stream}
        if system:
            result["instructions"] = system
        if tools:
            result["tools"] = [{"type": "function", **tool, "strict": False} for tool in tools]
        if name:
            result["tool_choice"] = {"type": "function", "name": name}
        return result
    anthropic = protocol == "anthropic_messages"
    group = []
    calls_by_id = {}
    for turn in turns:
        role = "user" if turn["role"] == "tool" else ("model" if not anthropic and turn["role"] == "assistant" else turn["role"])
        text = content_text(turn.get("content"))
        parts = [{"type": "text", "text": text} if anthropic else {"text": text}] if text else []
        if isinstance(turn.get("content"), list):
            for image in (item["image_url"]["url"] for item in turn["content"] if item["type"] == "image_url"):
                match = re.fullmatch(r"data:(image/[\w.+-]+);base64,([a-zA-Z0-9+/=]+)", image)
                if not match:
                    raise ProviderFailure(422, "This protocol requires an inline image")
                media, encoded = match.groups()
                parts.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": encoded}}
                             if anthropic else {"inlineData": {"mimeType": media, "data": encoded}})
        if turn["role"] == "tool":
            id_ = turn["tool_call_id"]
            parts = [{"type": "tool_result", "tool_use_id": id_, "content": text} if anthropic else
                     {"functionResponse": {"name": calls_by_id.get(id_, id_), "response": {"result": text}}}]
        for call in turn.get("tool_calls", []):
            label = call["function"]["name"]
            calls_by_id[call["id"]] = label
            if anthropic:
                parts.append({"type": "tool_use", "id": call["id"], "name": label, "input": arguments(call)})
            else:
                part = {"functionCall": {"name": label, "args": arguments(call)}}
                if signature := call.get("thought_signature"):
                    part["thoughtSignature"] = signature
                parts.append(part)
        if parts:
            field = "content" if anthropic else "parts"
            if group and group[-1]["role"] == role:
                group[-1][field].extend(parts)
            else:
                group.append({"role": role, field: parts})
    if anthropic:
        result = {"model": model, "messages": group, "max_tokens": maximum, "stream": stream}
        if system:
            result["system"] = system
        if tools:
            result["tools"] = [{"name": tool["name"], "description": tool.get("description", ""),
                               "input_schema": tool["parameters"]} for tool in tools]
        if name:
            result["tool_choice"] = {"type": "tool", "name": name}
    else:
        result = {"contents": group, "generationConfig": {"maxOutputTokens": maximum}}
        if system:
            result["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            result["tools"] = [{"functionDeclarations": [{"name": tool["name"], "description": tool.get("description", ""),
                                                         "parametersJsonSchema": tool["parameters"]} for tool in tools]}]
        if name:
            result["toolConfig"] = {"functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": [name]}}
    return result


def parse_response(protocol, data):
    if protocol == "openai_compatible":
        return data["choices"][0]["message"]
    if protocol == "openai_responses":
        parts = [p for item in data.get("output", []) if item["type"] == "message" for p in item.get("content", [])]
        text = "".join(p.get("text", "") for p in parts if p["type"] == "output_text")
        calls = [call_item(item["name"], item.get("arguments"), item.get("call_id")) for item in data.get("output", [])
                 if item["type"] == "function_call"]
    elif protocol == "anthropic_messages":
        parts = data.get("content", [])
        text = "".join(p.get("text", "") for p in parts if p["type"] == "text")
        calls = [call_item(p["name"], p.get("input"), p.get("id")) for p in parts if p["type"] == "tool_use"]
    else:
        parts = (data.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        calls = [call_item(call["name"], call.get("args"), call.get("id")) |
                 ({"thought_signature": p["thoughtSignature"]} if p.get("thoughtSignature") else {})
                 for p in parts if (call := p.get("functionCall"))]
    return {"role": "assistant", "content": text, "tool_calls": calls}


def stream_text(protocol, data):
    if data.get("error") or data.get("type") in {"error", "response.failed"}:
        raise ProviderFailure(502, "Provider stream returned an error")
    if protocol == "openai_compatible":
        return (data.get("choices") or [{}])[0].get("delta", {}).get("content")
    if protocol == "openai_responses":
        return data.get("delta") if data.get("type") == "response.output_text.delta" else None
    if protocol == "anthropic_messages":
        return data.get("delta", {}).get("text") if data.get("type") == "content_block_delta" else None
    return parse_response(protocol, data)["content"]


@dataclass
class UniversalLLMRouter:
    primary: dict
    fallback: dict | None = None
    switched: str | None = None
    effective: dict | None = None

    @property
    def api_key(self):
        return "configured"

    @property
    def base_url(self):
        return self.primary["baseUrl"]

    @property
    def supports_tools(self):
        status = self.primary.get("healthStatus") or {}
        return (status.get("supportsToolCalling") is not False or status.get("model") != self.primary["model"]
                or bool(self.fallback and (self.fallback.get("healthStatus") or {}).get("supportsToolCalling") is not False))

    async def _exchange(self, profile, verb, address, data=None, *, stream=False):
        if is_device_direct(profile):
            raise ProviderFailure(422, "This profile is configured for device-direct only")
        started = monotonic()
        url = httpx.URL(address)
        addresses = await approved_addresses(url)
        timeout = profile.get("timeoutSeconds", 30)
        keys = profile.get("apiKeys") or [""]
        for index, key in enumerate(keys):
            headers = headers_for(profile, key)
            headers.update({"Host": url.netloc.decode("ascii"), "Accept": "text/event-stream" if stream else "application/json"})
            try:
                async with asyncio.timeout(timeout), httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout) as client:
                    async with client.stream(verb, url.copy_with(host=addresses[index % len(addresses)]), headers=headers,
                                             json=data, extensions={"sni_hostname": url.host}) as response:
                        status = response.status_code
                        if status == 429 and index + 1 < len(keys):
                            continue
                        if not 200 <= status < 300:
                            if status in {502, 503, 504}:
                                status = 502
                            raise ProviderFailure(status, "Upstream rejected the request")
                        if stream:
                            size = 0
                            if "text/event-stream" not in response.headers.get("content-type", ""):
                                raise ProviderFailure(502, "Provider did not return an SSE stream")
                            buffer = b""
                            async for chunk in response.aiter_bytes():
                                size += len(chunk)
                                if size > 2_000_000:
                                    raise ProviderFailure(502, "Provider stream is too large")
                                buffer += chunk
                                lines = buffer.split(b"\n")
                                buffer = lines.pop()
                                for line in lines:
                                    if line.startswith(b"data:") and (payload := line[5:].strip()) and payload != b"[DONE]":
                                        message = stream_text(profile["protocol"], json.loads(payload))
                                        if isinstance(message, str) and message:
                                            yield message, round((monotonic() - started) * 1000), status
                        else:
                            content = bytearray()
                            latency = None
                            async for chunk in response.aiter_bytes():
                                if latency is None:
                                    latency = round((monotonic() - started) * 1000)
                                content.extend(chunk)
                                if len(content) > 2_000_000:
                                    raise ProviderFailure(502, "Provider response is too large")
                            yield json.loads(content), latency, status
                        return
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise ProviderFailure(504, "Provider timed out") from exc
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                raise ProviderFailure(502, "Provider returned an invalid or interrupted response") from exc

    async def dispatch(self, body, *, stream=False):
        # Keep the selected backup for subsequent tool rounds in the same request.
        attempts = [self.fallback] if self.switched else ([self.primary, self.primary, self.fallback] if self.fallback else [self.primary])
        for attempt, profile in enumerate(attempts):
            if profile is self.fallback and is_device_direct(profile):
                raise DeviceBackup()
            emitted = False
            try:
                protocol = profile["protocol"]
                model = profile["model"]
                url = endpoint(profile["baseUrl"], protocol, model,
                               operation="streamGenerateContent" if stream else "generateContent")
                current = {**body, "model": model}
                health = profile.get("healthStatus") or {}
                if health.get("model") == model and health.get("supportsToolCalling") is False:
                    current.pop("tools", None)
                    current.pop("tool_choice", None)
                async with aclosing(self._exchange(profile, "POST", url, request_body(protocol, current, stream), stream=stream)) as source:
                    async for data, _, _ in source:
                        try:
                            message = data if stream else parse_response(protocol, data)
                        except (KeyError, ValueError, IndexError, TypeError) as exc:
                            raise ProviderFailure(502, "Provider sent an invalid response") from exc
                        if not message:
                            continue
                        emitted = True
                        self.effective = profile
                        if profile is self.fallback:
                            self.switched = profile["profileName"]
                        yield message
                if not emitted:
                    raise ProviderFailure(502, "Provider sent no usable output")
                return
            except ProviderFailure as exc:
                if emitted or exc.status not in RETRY or attempt == len(attempts) - 1:
                    raise

    async def completion(self, body):
        async with aclosing(self.dispatch(body)) as source:
            return await anext(source)

    async def research_probe(self, model):
        """Exercise research output using only a public, synthetic control fact."""
        protocol = self.primary["protocol"]
        messages = [
            {"role": "system", "content": 'Return only JSON with "answer": "amber" or "violet", '
             'and "citation": "probe-fact". Use the latest correction to the fact.'},
            {"role": "user", "content": "Synthetic evidence probe-fact: the color is amber. Give the color and citation."},
        ]
        scoped = UniversalLLMRouter({**self.primary, "model": model})
        started = monotonic()
        checks = {"structured": None, "correction": None}
        issue = None
        try:
            async with asyncio.timeout(30):
                response = await scoped.completion({"messages": messages, "max_tokens": 96})
                checks["structured"] = json.loads(response["content"]) == {"answer": "amber", "citation": "probe-fact"}
                if checks["structured"]:
                    follow_up = [*messages, {"role": "assistant", "content": response["content"]},
                                 {"role": "user", "content": "Correction to probe-fact: the color is violet. Return the corrected response."}]
                    response = await scoped.completion({"messages": follow_up, "max_tokens": 96})
                    checks["correction"] = json.loads(response["content"]) == {"answer": "violet", "citation": "probe-fact"}
        except TimeoutError:
            issue = "timeout"
        except ProviderFailure as exc:
            issue = "timeout" if exc.status == 504 else "provider_failure"
        except (KeyError, TypeError, ValueError):
            checks["correction" if checks["structured"] else "structured"] = False
        return {"method": "research-json-probe-v1", "model": model, "protocol": protocol, "checks": checks,
                "durationMs": round((monotonic()-started)*1000), "issue": issue}

    async def models(self):
        address = httpx.URL(models_url(self.primary))
        protocol = self.primary["protocol"]
        names = []
        seen = set()
        for _ in range(8):
            async with aclosing(self._exchange(self.primary, "GET", str(address))) as source:
                data, _, _ = await anext(source)
            records = data.get("models" if protocol == "gemini_native" else "data", []) if isinstance(data, dict) else None
            if not isinstance(records, list):
                raise ProviderFailure(502, "Invalid model catalog")
            for row in records:
                if not isinstance(row, dict):
                    continue
                name = row.get("id") or row.get("name")
                if isinstance(name, str):
                    name = name.removeprefix("models/") if protocol == "gemini_native" else name
                    if 0 < len(name) <= 128 and not any(char.isspace() for char in name):
                        names.append(name)
            token, field = None, ""
            if protocol == "gemini_native":
                token, field = data.get("nextPageToken"), "pageToken"
            elif protocol == "anthropic_messages" and data.get("has_more") is True:
                token, field = data.get("last_id"), "after_id"
            if not isinstance(token, str) or not 0 < len(token) <= 1024 or token in seen or len(names) >= 500:
                break
            seen.add(token)
            address = address.copy_set_param(field, token)
        return list(dict.fromkeys(names))[:500]

    async def probe(self, model):
        p = self.primary
        protocol = p["protocol"]
        control = {"model": model, "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 24}
        try:
            url = endpoint(p["baseUrl"], protocol, model, operation="streamGenerateContent")
            async with asyncio.timeout(p.get("timeoutSeconds", 30)):
                source = self._exchange(p, "POST", url, request_body(protocol, control, True), stream=True)
                try:
                    _, latency, status = await anext(source)
                finally:
                    await source.aclose()
        except (StopAsyncIteration, TimeoutError) as exc:
            return {"ok": False, "status": 504 if isinstance(exc, TimeoutError) else 502, "errorMessage": "No first token", "model": model}
        except ProviderFailure as exc:
            return {"ok": False, "status": exc.status, "errorMessage": exc.reason, "model": model}
        supports = False
        try:
            tool = control | {"messages": [{"role": "user", "content": "Call canvas_probe with supported=true."}],
                              "tools": [PROBE], "tool_choice": {"type": "function", "function": {"name": "canvas_probe"}}, "max_tokens": 96}
            async with aclosing(self._exchange(p, "POST", endpoint(p["baseUrl"], protocol, model),
                                               request_body(protocol, tool, False))) as source:
                raw, _, _ = await anext(source)
            supports = any(call["function"]["name"] == "canvas_probe" and arguments(call).get("supported") is True
                           for call in parse_response(protocol, raw).get("tool_calls") or [])
        except (ProviderFailure, KeyError, IndexError, TypeError, ValueError):
            pass
        return {"ok": True, "status": status, "latencyMs": latency, "supportsToolCalling": supports, "model": model}
