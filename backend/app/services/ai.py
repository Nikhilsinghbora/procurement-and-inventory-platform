"""Controlled AI layer (TRD 6.4) — Google Gemini over its REST API.

Everything that talks to the model goes through `generate_json`, so:
* the API key is only read from settings (env `GEMINI_API_KEY`) and never logged;
* output is always schema-constrained JSON, temperature 0;
* callers treat the result as *untrusted* and validate it deterministically (grounding checks,
  arithmetic, business rules). AI never writes business state directly.

Tests replace `generate_json` with a fake; no network calls are made from the test suite.
"""

import base64
import json
import logging
from typing import Any

import httpx

from app.core.config import get_settings

log = logging.getLogger("apex.ai")


class AIUnavailable(Exception):
    """AI is not configured (no key) — callers fall back to manual / template behaviour."""


class AIError(Exception):
    """The model call failed or returned something unusable."""


def enabled() -> bool:
    return bool(get_settings().gemini_api_key)


def model_name() -> str:
    return get_settings().gemini_model


def text_part(text: str) -> dict:
    return {"text": text}


def file_part(mime_type: str, data: bytes) -> dict:
    return {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(data).decode()}}


def generate_json(
    *, system: str, parts: list[dict], schema: dict, max_output_tokens: int = 8192
) -> dict[str, Any]:
    """Call Gemini with a response schema and return the parsed JSON object."""
    s = get_settings()
    if not s.gemini_api_key:
        raise AIUnavailable("GEMINI_API_KEY is not configured")
    url = f"{s.gemini_base_url.rstrip('/')}/models/{s.gemini_model}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "maxOutputTokens": max_output_tokens,
        },
    }
    try:
        resp = httpx.post(
            url,
            json=payload,
            headers={"x-goog-api-key": s.gemini_api_key},
            timeout=s.gemini_timeout_seconds,
        )
    except httpx.HTTPError as e:
        raise AIError(f"Gemini request failed: {type(e).__name__}") from e
    if resp.status_code != 200:
        # Error bodies from Google don't contain the key; keep only the message.
        try:
            msg = resp.json().get("error", {}).get("message", "")
        except ValueError:
            msg = resp.text[:200]
        raise AIError(f"Gemini returned HTTP {resp.status_code}: {msg[:300]}")
    data: dict = {}
    try:
        data = resp.json()
        cand = data["candidates"][0]
        text = "".join(p.get("text", "") for p in cand["content"]["parts"])
        out = json.loads(text)
    except (KeyError, IndexError, ValueError, TypeError) as e:
        cands = data.get("candidates") if isinstance(data, dict) else None
        reason = (cands or [{}])[0].get("finishReason", "")
        raise AIError(f"Gemini returned no usable JSON ({reason or type(e).__name__})") from e
    if not isinstance(out, dict):
        raise AIError("Gemini returned JSON that is not an object")
    return out
