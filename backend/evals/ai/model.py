"""Instrumentation around the production Gemini client (app/services/ai.py).

`ai.generate_json` calls `httpx.post` through the module-level name `ai.httpx`. The eval swaps
that name for a small proxy, so every production call path runs unchanged while we record
latency, HTTP status, token usage (Gemini `usageMetadata`) and the raw model text.

* live: the proxy forwards to the real `httpx.post`. HTTP 429 (rate limit) is retried with
  backoff and counted separately, so free-tier throttling doesn't show up as model errors.
* offline: the proxy never touches the network; a responder function returns a canned
  Gemini-shaped response for the case being evaluated.

The API key is only ever read by app code from settings; nothing here reads, prints or
stores it (request headers are not recorded).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace

import httpx

from app.core.config import get_settings
from app.services import ai

# USD per 1M tokens. Thinking tokens are billed as output. Verify against
# https://ai.google.dev/gemini-api/docs/pricing before quoting costs externally.
PRICING_USD_PER_M = {
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
}


@dataclass
class Call:
    suite: str
    case_id: str
    latency_s: float
    status: int
    prompt_tokens: int = 0
    output_tokens: int = 0
    thoughts_tokens: int = 0
    finish_reason: str | None = None
    raw_text: str | None = None
    rate_limit_retries: int = 0
    transport_error: str | None = None
    billable: bool = True  # False for the offline fake

    @property
    def cost_usd(self) -> float:
        p = PRICING_USD_PER_M.get(get_settings().gemini_model)
        if not p or not self.billable:
            return 0.0
        return (
            self.prompt_tokens * p["input"]
            + (self.output_tokens + self.thoughts_tokens) * p["output"]
        ) / 1_000_000


@dataclass
class Recorder:
    """Install with `with Recorder(mode, responder) as rec:`; set rec.current before each call."""

    mode: str  # "live" | "offline"
    responder: Callable[[str, str, dict], dict] | None = None
    max_429_retries: int = 4
    calls: list[Call] = field(default_factory=list)
    current: tuple[str, str] = ("", "")  # (suite, case_id)
    _orig: object = None

    def __enter__(self):
        self._orig = ai.httpx
        ai.httpx = SimpleNamespace(post=self._post, HTTPError=httpx.HTTPError)
        if self.mode == "offline":
            s = get_settings()
            self._orig_key = s.gemini_api_key
            s.gemini_api_key = "offline-fake-model"  # makes ai.enabled() true; never sent
        return self

    def __exit__(self, *exc):
        ai.httpx = self._orig
        if self.mode == "offline":
            get_settings().gemini_api_key = self._orig_key

    def last_for(self, suite: str, case_id: str) -> Call | None:
        for c in reversed(self.calls):
            if (c.suite, c.case_id) == (suite, case_id):
                return c
        return None

    def _post(self, url, *, json: dict, headers: dict, timeout: float):  # noqa: A002
        suite, case_id = self.current
        retries = 0
        t0 = time.perf_counter()
        while True:
            try:
                if self.mode == "live":
                    resp = httpx.post(url, json=json, headers=headers, timeout=timeout)
                else:
                    resp = _fake_response(self.responder(suite, case_id, json))
            except httpx.HTTPError as e:
                self.calls.append(
                    Call(
                        suite,
                        case_id,
                        time.perf_counter() - t0,
                        0,
                        transport_error=type(e).__name__,
                        rate_limit_retries=retries,
                    )
                )
                raise
            if resp.status_code == 429 and retries < self.max_429_retries:
                retries += 1
                time.sleep(_retry_delay(resp, retries))
                t0 = time.perf_counter()  # latency excludes throttling waits
                continue
            break
        latency = time.perf_counter() - t0
        call = Call(
            suite,
            case_id,
            latency,
            resp.status_code,
            rate_limit_retries=retries,
            billable=self.mode == "live",
        )
        try:
            data = resp.json()
            um = data.get("usageMetadata") or {}
            call.prompt_tokens = int(um.get("promptTokenCount") or 0)
            call.output_tokens = int(um.get("candidatesTokenCount") or 0)
            call.thoughts_tokens = int(um.get("thoughtsTokenCount") or 0)
            cand = (data.get("candidates") or [{}])[0]
            call.finish_reason = cand.get("finishReason")
            call.raw_text = "".join(
                p.get("text", "") for p in (cand.get("content") or {}).get("parts") or []
            )
        except (ValueError, AttributeError, TypeError):
            pass
        self.calls.append(call)
        return resp


def _retry_delay(resp: httpx.Response, attempt: int) -> float:
    try:
        for d in resp.json()["error"].get("details", []):
            if str(d.get("@type", "")).endswith("RetryInfo"):
                return min(float(str(d["retryDelay"]).rstrip("s")) + 1, 65)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return min(5 * 2**attempt, 60)


def _fake_response(out: dict) -> httpx.Response:
    """Wrap a fake model output dict as a Gemini generateContent response."""
    text = out.get("_raw_text") if "_raw_text" in out else json.dumps(out, ensure_ascii=False)
    body = {
        "candidates": [
            {"content": {"parts": [{"text": text}]}, "finishReason": out.get("_finish", "STOP")}
        ],
        "usageMetadata": {
            "promptTokenCount": 1000,
            "candidatesTokenCount": max(1, len(text) // 4),
            "thoughtsTokenCount": 0,
        },
    }
    return httpx.Response(200, json=body, request=httpx.Request("POST", "https://offline.fake"))
