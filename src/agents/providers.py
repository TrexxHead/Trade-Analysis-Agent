"""Model providers for the agent council.

OpenAIProvider talks to the OpenAI Responses API (POST /v1/responses) with Python's standard library, so nothing
new needs installing on the PC. The key is read from OPENAI_API_KEY in your .env and never logged or stored.
Atlas's model is KORA_ATLAS_MODEL (default gpt-6-luna, the cheapest current model).

FakeProvider returns canned JSON for tests: no test ever reaches the network (tests/conftest.py enforces it).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_MODEL = "gpt-6-luna"
URL = "https://api.openai.com/v1/responses"
TIMEOUT_S = 45


class ProviderError(Exception):
    """kind: auth | quota | rate | model | bad_request | server | network | format."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def atlas_model(settings: dict | None = None) -> str:
    return ((settings or {}).get("atlas") or {}).get("model") or os.environ.get("KORA_ATLAS_MODEL") or DEFAULT_MODEL


def key_present() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY", "").strip())


class OpenAIProvider:
    name = "openai"

    def __init__(self, model: str | None = None, key: str | None = None, url: str = URL):
        self.model = model or DEFAULT_MODEL
        self._key = key if key is not None else os.environ.get("OPENAI_API_KEY", "").strip()
        self.url = url

    def available(self) -> bool:
        return bool(self._key)

    def complete(self, instructions: str, user: str, schema: dict | None = None, max_output_tokens: int = 700,
                 schema_name: str = "assessment") -> dict:
        """One call. Returns {text, json, usage:{input, output, cached}, model}. Raises ProviderError."""
        if not self._key:
            raise ProviderError("auth", "OPENAI_API_KEY isn't set in your .env, so Atlas can't run.")
        body = {"model": self.model, "instructions": instructions, "input": user,
                "max_output_tokens": max_output_tokens, "store": False}
        if schema:
            body["text"] = {"format": {"type": "json_schema", "name": schema_name, "schema": schema, "strict": True}}
        try:
            data = self._post(body)
        except ProviderError as e:
            if schema and e.kind == "bad_request" and ("format" in str(e) or "schema" in str(e)):
                # this model can't do strict structured output: ask for plain JSON and validate it ourselves
                body.pop("text", None)
                body["instructions"] = instructions + "\n\nReply with one JSON object only, matching this schema:\n" + json.dumps(schema)
                data = self._post(body)
            else:
                raise
        text = _output_text(data)
        u = data.get("usage") or {}
        usage = {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                 "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)}
        out = {"text": text, "json": None, "usage": usage, "model": data.get("model") or self.model,
               "status": data.get("status")}
        if schema:
            out["json"] = parse_json(text)
            if out["json"] is None:
                raise _FormatError(usage)
        return out

    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise _http_error(e) from None
        except TimeoutError:
            raise ProviderError("timeout", f"OpenAI didn't answer within {TIMEOUT_S} s.") from None
        except urllib.error.URLError as e:
            if isinstance(getattr(e, "reason", None), TimeoutError):
                raise ProviderError("timeout", f"OpenAI didn't answer within {TIMEOUT_S} s.") from None
            raise ProviderError("network", f"Couldn't reach OpenAI ({e.__class__.__name__}).") from None
        except OSError as e:
            raise ProviderError("network", f"Couldn't reach OpenAI ({e.__class__.__name__}).") from None


class _FormatError(ProviderError):
    """Bad JSON but tokens were spent: carries usage so the spend is still logged."""

    def __init__(self, usage: dict):
        super().__init__("format", "Atlas's reply wasn't valid JSON.")
        self.usage = usage


QUOTA_CODES = {"credit_balance_exhausted", "organization_spend_limit_exceeded", "project_spend_limit_exceeded",
               "api_key_spend_limit_exceeded", "organization_usage_limit_exceeded", "insufficient_quota"}


def _http_error(e) -> ProviderError:
    try:
        err = (json.loads(e.read().decode()) or {}).get("error") or {}
    except Exception:
        err = {}
    code, typ, msg = err.get("code") or "", err.get("type") or "", (err.get("message") or "")[:200]
    if e.code == 401:
        return ProviderError("auth", "OpenAI rejected the API key (401). Check OPENAI_API_KEY in your .env.")
    if e.code == 404 or code == "model_not_found":
        return ProviderError("model", f"OpenAI doesn't offer that model to your key ({msg or 'model not found'}). "
                                      "Set KORA_ATLAS_MODEL or pick another model in Settings.")
    if e.code == 429 and (typ == "insufficient_quota" or code in QUOTA_CODES):
        return ProviderError("quota", "Your OpenAI credit or spend limit is used up (429 " + (code or typ) + "). "
                                      "Atlas pauses until it's topped up; Kora carries on without it.")
    if e.code == 429:
        return ProviderError("rate", "OpenAI rate limit (429); Atlas will try again later.")
    if e.code == 400:
        return ProviderError("bad_request", f"OpenAI rejected the request (400): {msg}")
    if e.code == 403:
        return ProviderError("auth", f"OpenAI refused access (403): {msg}")
    return ProviderError("server", f"OpenAI error {e.code}: {msg or 'try again later'}")


def _output_text(data: dict) -> str:
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    parts = []
    for item in data.get("output") or []:
        for c in item.get("content") or []:
            if c.get("type") == "output_text" and isinstance(c.get("text"), str):
                parts.append(c["text"])
    return "".join(parts)


def parse_json(text: str):
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):] if "{" in t else t
    try:
        return json.loads(t)
    except ValueError:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            try:
                return json.loads(t[a:b + 1])
            except ValueError:
                return None
    return None


class FakeProvider:
    """For tests and the sandbox: replies with whatever `reply(instructions, user)` returns (a dict or a string)."""
    name = "fake"

    def __init__(self, reply, model: str = "gpt-6-luna", usage=(1200, 300)):
        self.reply, self.model, self.calls, self._usage = reply, model, [], usage

    def available(self) -> bool:
        return True

    def complete(self, instructions, user, schema=None, max_output_tokens=700, schema_name="assessment"):
        self.calls.append({"instructions": instructions, "user": user, "schema": schema_name})
        r = self.reply(instructions, user) if callable(self.reply) else self.reply
        if isinstance(r, Exception):
            raise r
        text = r if isinstance(r, str) else json.dumps(r)
        return {"text": text, "json": parse_json(text) if schema else None, "status": "completed", "model": self.model,
                "usage": {"input": self._usage[0], "output": self._usage[1], "cached": 0}}
