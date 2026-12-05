"""One door to a language model: Gemini (online) or Ollama (local, data stays on the machine).

Settings come from the `ai:` block of the project file:
    ai:
      provider: gemini              # or: ollama
      model: gemini-4-hydrogen      # reasoning model (Gemini free tier)
      fast_model: gemini-3.5-flash-lite
      ollama_url: http://localhost:11434

The Gemini key is read from the GEMINI_API_KEY environment variable, never from a file in the repository.

Guarantees the rest of the code relies on:
  - answers are JSON that follows the given schema (validated, retried once if not);
  - temperature 0 and a disk cache keyed by the full request, so a re-run gives the same answer and costs nothing;
  - `invented_numbers()` lists numbers in a model's text that do not appear in the source text, so callers can
    reject wording that adds facts.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path

import project

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "out" / "ai" / "cache"

DEFAULTS = {"provider": "gemini", "model": "gemini-4-hydrogen", "fast_model": "gemini-3.5-flash-lite",
            "ollama_url": "http://localhost:11434", "ollama_model": "qwen3:8b"}


class LLMError(RuntimeError):
    pass


class QuotaError(LLMError):
    """The provider's daily quota for this model is used up."""


def _key() -> str | None:
    """GEMINI_API_KEY from the environment; on Windows also the user variable set with `setx` after this
    process started (so a running web server picks it up without a restart)."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                key = winreg.QueryValueEx(k, "GEMINI_API_KEY")[0]
        except OSError:
            key = None
    return key or None


def settings() -> dict:
    s = {**DEFAULTS, **(project.project().get("ai") or {})}
    if os.environ.get("DPR_AI_PROVIDER"):
        s["provider"] = os.environ["DPR_AI_PROVIDER"]
    if os.environ.get("DPR_AI_MODEL"):
        s["model"] = os.environ["DPR_AI_MODEL"]
    return s


def available() -> tuple[bool, str]:
    """Whether a model can be called, and a short reason if not (shown in the UI)."""
    s = settings()
    if s["provider"] == "gemini" and not _key():
        return False, "GEMINI_API_KEY is not set in the environment"
    return True, f"{s['provider']} / {s['model'] if s['provider'] == 'gemini' else s['ollama_model']}"


# ------------------------------------------------------------------ providers

_client = None


def client():
    """The shared Gemini API client (key from GEMINI_API_KEY)."""
    global _client
    from google import genai
    if _client is None:
        key = _key()
        if not key:
            raise LLMError("GEMINI_API_KEY is not set")
        _client = genai.Client(api_key=key)
    return _client


def _gemini(system: str, prompt: str, schema: dict, model: str, thinking: str) -> str:
    from google.genai import types
    client()
    if model.startswith("gemma"):
        # Gemma (Google's open model) on the API takes no system instruction or JSON schema: the rules go in the
        # prompt and the answer is checked by ask_json like any other.
        resp = _client.models.generate_content(
            model=model, contents=_inline(system, prompt, schema),
            config=types.GenerateContentConfig(temperature=0))
        return resp.text or ""
    cfg = types.GenerateContentConfig(
        system_instruction=system, temperature=0, response_mime_type="application/json",
        response_json_schema=schema, thinking_config=types.ThinkingConfig(thinking_level=thinking))
    resp = _client.models.generate_content(model=model, contents=prompt, config=cfg)
    return resp.text or ""


def _inline(system: str, prompt: str, schema: dict) -> str:
    return (f"{system}\n\n{prompt}\n\nAnswer with one JSON object only (no other text) that follows this JSON schema:\n"
            f"{json.dumps(schema)}")


def _extract_json(text: str) -> dict:
    """The JSON object in a model's answer (tolerates ```json fences or a sentence around it)."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


def _validate(answer: dict, schema: dict) -> None:
    missing = [k for k in schema.get("required", []) if k not in answer]
    if missing:
        raise ValueError(f"answer lacks {missing}")
    for k, spec in schema.get("properties", {}).items():
        if "enum" in spec and k in answer and answer[k] not in spec["enum"]:
            raise ValueError(f"{k}={answer[k]!r} not one of {spec['enum']}")


def _ollama(system: str, prompt: str, schema: dict, s: dict) -> str:
    body = json.dumps({"model": s["ollama_model"], "stream": False, "format": schema, "options": {"temperature": 0},
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
    req = urllib.request.Request(s["ollama_url"].rstrip("/") + "/api/chat", data=body.encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())["message"]["content"]


_spent: set[str] = set()  # models whose daily quota ran out in this run


def ask_json(system: str, prompt: str, schema: dict, *, fast: bool = False, thinking: str = "medium",
             use_cache: bool = True) -> dict:
    """Ask the model and return its JSON answer (cached on disk). When a Gemini model's daily quota is used up,
    the next model in `ai.fallback` (project file) is used, e.g. the open Gemma model."""
    s = settings()
    first = s["fast_model"] if fast else s["model"]
    chain = [first] + [m for m in (s.get("fallback") or []) if m != first] if s["provider"] == "gemini" else [first]
    for model in chain:
        if model in _spent and model != chain[-1]:
            continue
        try:
            return _ask_one(system, prompt, schema, s, model, thinking, use_cache)
        except QuotaError:
            _spent.add(model)
            if model == chain[-1]:
                raise
    raise QuotaError("every model in the fallback chain is out of quota")


def _ask_one(system: str, prompt: str, schema: dict, s: dict, model: str, thinking: str, use_cache: bool) -> dict:
    ident = json.dumps([s["provider"], model if s["provider"] == "gemini" else s["ollama_model"], thinking,
                        system, prompt, schema], sort_keys=True, ensure_ascii=False)
    path = CACHE / (hashlib.sha256(ident.encode()).hexdigest()[:24] + ".json")
    if use_cache and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))

    last = None
    for attempt in range(6):
        try:
            text = (_gemini(system, prompt, schema, model, thinking) if s["provider"] == "gemini"
                    else _ollama(system, prompt, schema, s))
            answer = _extract_json(text)
            _validate(answer, schema)
            answer["_model"] = model if s["provider"] == "gemini" else s["ollama_model"]
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(answer, ensure_ascii=False, indent=1), encoding="utf-8")
            return answer
        except LLMError:
            raise
        except Exception as exc:  # rate limit, overload, bad JSON: back off and retry
            last = exc
            msg = str(exc)
            if any(c in msg for c in ("API key not valid", "PERMISSION_DENIED", "NOT_FOUND")):
                raise LLMError(msg[:300]) from exc
            if "PerDay" in msg:  # daily free-tier quota: retrying today cannot help
                m = re.search(r"quotaValue'?:\s*'?(\d+)", msg)
                raise QuotaError(f"daily quota of {m.group(1) if m else '?'} requests for {model} used up; "
                                 "switch model (DPR_AI_MODEL) or try tomorrow") from exc
            wait = (20 if ("429" in msg or "RESOURCE_EXHAUSTED" in msg)
                    else 15 if ("503" in msg or "UNAVAILABLE" in msg) else 3 * (attempt + 1))
            time.sleep(wait)
    raise LLMError(f"model call failed after retries: {str(last)[:300]}")


def ask_json_image(system: str, prompt: str, png: bytes, schema: dict, model: str | None = None) -> dict:
    """Ask a vision model about one image (PNG) and return its JSON answer; cached by image and prompt."""
    from google.genai import types
    s = settings()
    model = model or s.get("vision_model") or "gemini-3.1-flash-lite"
    ident = json.dumps([model, system, prompt, schema, hashlib.sha256(png).hexdigest()], sort_keys=True)
    path = CACHE / ("img_" + hashlib.sha256(ident.encode()).hexdigest()[:24] + ".json")
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    last = None
    for attempt in range(5):
        try:
            resp = client().models.generate_content(
                model=model, contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt],
                config=types.GenerateContentConfig(system_instruction=system, temperature=0,
                                                   response_mime_type="application/json", response_json_schema=schema))
            answer = _extract_json(resp.text or "")
            _validate(answer, schema)
            CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
            return answer
        except Exception as exc:
            last, msg = exc, str(exc)
            if "PerDay" in msg:
                raise QuotaError(f"daily quota for {model} used up") from exc
            time.sleep(20 if "429" in msg else 10 if "503" in msg else 3)
    raise LLMError(f"vision call failed: {str(last)[:300]}")


# ------------------------------------------------------------------ guard

NUM_RE = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)*")


def _nums(text: str) -> set[str]:
    out = set()
    for n in NUM_RE.findall(text or ""):
        n = n.replace(",", "")
        try:
            out.add(f"{float(n):g}")
        except ValueError:
            pass
    return out


def invented_numbers(answer_text: str, source_text: str) -> list[str]:
    """Numbers the model wrote that are not in the source (chainages are compared digit-for-digit too)."""
    src = _nums(source_text) | _nums(source_text.replace("+", ""))
    return sorted(n for n in _nums(answer_text) - src if n not in {"0", "1", "2", "3"})
