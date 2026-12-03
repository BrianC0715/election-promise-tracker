"""Minimal Gemini REST client tuned for the FREE tier.

* Uses only the models listed in config/agent.json (all free-tier models).
* Tracks per-model daily quota: on a per-day 429 the model is skipped for the
  rest of the run and the next model in the list is tried.
* Honors per-minute limits by pacing calls and waiting on RetryInfo.
* Hard cap on calls per run (budget) so a bad day can never loop.
* The API key is sent in a header (never in the URL) and never logged.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field

import requests

from .common import log

API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


class LLMUnavailable(RuntimeError):
    """No model could serve the request (quota exhausted, budget used, or errors)."""


@dataclass
class LLMResult:
    text: str
    model: str
    grounding_urls: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


class Gemini:
    def __init__(self, cfg: dict, api_key: str | None = None):
        self.cfg = cfg
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.models = cfg.get("models", {})
        budget = cfg.get("budget", {})
        self.max_calls = int(budget.get("maxLlmCallsPerRun", 40))
        self.max_search = int(budget.get("maxSearchCallsPerRun", 4))
        self.min_gap = float(budget.get("minSecondsBetweenCalls", 13))
        self.calls = 0
        self.search_calls = 0
        self.exhausted: dict[str, str] = {}
        self.usage: dict[str, int] = {}
        self.last_ok_model: str | None = None
        self._last_call: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def stats(self) -> dict:
        return {"calls": self.calls, "searchCalls": self.search_calls, "perModel": self.usage,
                "exhausted": self.exhausted, "lastOkModel": self.last_ok_model}

    # ------------------------------------------------------------------ core
    def _pace(self, model: str) -> None:
        wait = self.min_gap - (time.monotonic() - self._last_call.get(model, -1e9))
        if wait > 0:
            time.sleep(wait)

    @staticmethod
    def _retry_delay(err: dict) -> float:
        for d in err.get("error", {}).get("details", []) or []:
            if "RetryInfo" in d.get("@type", "") and d.get("retryDelay"):
                m = re.match(r"([\d.]+)s", d["retryDelay"])
                if m:
                    return min(90.0, float(m.group(1)) + 1)
        return 35.0

    @staticmethod
    def _is_daily_quota(err: dict) -> bool:
        blob = json.dumps(err)
        return bool(re.search(r"PerDay|per day|daily", blob, re.I))

    def generate(self, purpose: str, prompt: str, *, system: str | None = None, schema: dict | None = None,
                 search: bool = False, exclude: tuple[str, ...] = (), temperature: float = 0.1) -> LLMResult:
        if not self.enabled:
            raise LLMUnavailable("GEMINI_API_KEY not set")
        if search and self.search_calls >= self.max_search:
            raise LLMUnavailable("search budget used")
        candidates = [m for m in self.models.get(purpose, []) if m not in self.exhausted and m not in exclude]
        if not candidates and exclude:  # fall back to excluded models rather than nothing
            candidates = [m for m in self.models.get(purpose, []) if m not in self.exhausted]
        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if schema and not search:
            body["generationConfig"]["responseMimeType"] = "application/json"
            body["generationConfig"]["responseSchema"] = schema
        if search:
            body["tools"] = [{"google_search": {}}]
        for model in candidates:
            for attempt in range(2):
                if self.calls >= self.max_calls:
                    raise LLMUnavailable(f"call budget of {self.max_calls} used")
                self._pace(model)
                self.calls += 1
                if search:
                    self.search_calls += 1
                self.usage[model] = self.usage.get(model, 0) + 1
                try:
                    resp = requests.post(
                        f"{API_ROOT}/{model}:generateContent",
                        headers={"x-goog-api-key": self.api_key, "Content-Type": "application/json"},
                        json=body, timeout=120,
                    )
                except requests.RequestException as exc:
                    log.warning("LLM network error on %s: %s", model, type(exc).__name__)
                    self._last_call[model] = time.monotonic()
                    time.sleep(5)
                    continue
                self._last_call[model] = time.monotonic()
                if resp.status_code == 200:
                    result = self._parse(resp.json(), model)
                    self.last_ok_model = model
                    return result
                try:
                    err = resp.json()
                except ValueError:
                    err = {"error": {"message": resp.text[:300]}}
                msg = err.get("error", {}).get("message", "")[:200]
                if resp.status_code == 429:
                    if self._is_daily_quota(err):
                        log.warning("model %s: daily free quota exhausted -> fallback", model)
                        self.exhausted[model] = "daily quota"
                        break
                    delay = self._retry_delay(err)
                    log.info("model %s: per-minute limit, waiting %.0fs", model, delay)
                    time.sleep(delay)
                    continue
                if resp.status_code in (400, 403, 404):
                    # model unavailable on this key/tier, or request not supported
                    log.warning("model %s: HTTP %s %s -> skip model", model, resp.status_code, msg)
                    self.exhausted[model] = f"HTTP {resp.status_code}"
                    break
                log.warning("model %s: HTTP %s %s", model, resp.status_code, msg)
                time.sleep(8)
        raise LLMUnavailable(f"no model available for '{purpose}' (exhausted={self.exhausted})")

    @staticmethod
    def _parse(data: dict, model: str) -> LLMResult:
        cands = data.get("candidates") or []
        if not cands:
            raise LLMUnavailable(f"{model}: empty response ({data.get('promptFeedback', {})})")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        urls = []
        gm = cands[0].get("groundingMetadata") or {}
        for ch in gm.get("groundingChunks", []) or []:
            uri = (ch.get("web") or {}).get("uri")
            if uri:
                urls.append(uri)
        return LLMResult(text=text, model=model, grounding_urls=urls, raw={"usage": data.get("usageMetadata", {})})


def parse_json(text: str) -> dict:
    """Parse model JSON output, tolerating code fences."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            return json.loads(m.group(0))
        raise
