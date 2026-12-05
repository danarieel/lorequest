"""OpenAI-compatible chat client: clean, validated replies."""
from __future__ import annotations

import asyncio
import copy
import logging
import re

import aiohttp

from .pack import Pack
from .redaction import redact_sensitive

log = logging.getLogger("lorequest.llm")

def _strict_schema(schema: dict) -> dict:
    """Return a strict JSON schema without mutating the caller's schema."""
    normalized = copy.deepcopy(schema)

    def visit(node: object) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                for child in properties.values():
                    visit(child)
                node["required"] = list(properties)
                node["additionalProperties"] = False
            items = node.get("items")
            if items is not None:
                visit(items)
            for key in ("anyOf", "oneOf", "allOf"):
                variants = node.get(key)
                if isinstance(variants, list):
                    for variant in variants:
                        visit(variant)

    visit(normalized)
    return normalized



_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_CJK_RE = re.compile("[\u3040-\u30ff\u4e00-\u9fff]")


class LLM:
    def __init__(self, pack: Pack, base_url: str, model: str, api_key: str = "", reviewer_model: str = ""):
        self.pack = pack
        self.base = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        # The reviewer is separate only when its model differs from the main model.
        self.reviewer = (
            LLM(pack, base_url, reviewer_model, api_key)
            if reviewer_model and reviewer_model != model
            else self
        )
        v = pack.validation
        self.forbidden = [re.compile(p, re.I) for p in v.get("forbidden_patterns", [])]
        self.reject_cjk = bool(v.get("reject_cjk", True))
        self.max_chars = int(v.get("max_chars", 450))
        self.fewshot = []
        for pair in pack.persona.get("fewshot") or []:
            self.fewshot += [{"role": "user", "content": pair["user"]}, {"role": "assistant", "content": pair["assistant"]}]

    # ---------- server state ----------
    async def wait_ready(self, timeout: int = 90) -> bool:
        """Wait until the OpenAI-compatible endpoint responds (checks /v1/models)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                headers = self._headers()
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as s:
                    async with s.get(f"{self.base}/models", headers=headers) as r:
                        if r.status in (200, 401, 403):  # endpoint is up (auth may fail later)
                            return True
            except Exception:
                pass
            await asyncio.sleep(3)
        return False

    async def ping(self) -> bool:
        """Warm the model up (load it into VRAM if applicable) and check that it exists."""
        return await self._call([{"role": "user", "content": "Say one word."}], 0.7) is not None

    # ---------- requests ----------
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    async def _post_chat(self, payload: dict, timeout: int = 90) -> str | None:
        """POST /chat/completions. Returns the message text, or None if the server is unavailable or refused."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
                async with session.post(f"{self.base}/chat/completions", json=payload, headers=self._headers()) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        choices = data.get("choices") or []
                        if choices:
                            return choices[0].get("message", {}).get("content", "")
                        return ""
                    # Provider error bodies may echo prompts, user data, or credentials.
                    # Keep logs useful without persisting untrusted response content.
                    if resp.status in (400, 404, 422) and (
                        payload.get("response_format", {}).get("type") == "json_schema"
                    ):
                        log.warning(
                            "Provider rejected JSON-schema mode (status=%s); retrying JSON-object mode",
                            resp.status,
                        )
                        fallback_payload = dict(payload)
                        fallback_payload["response_format"] = {"type": "json_object"}
                        resp.release()
                        return await self._post_chat(fallback_payload, timeout)
                    log.error("LLM HTTP request failed (status=%s)", resp.status)
        except Exception as exc:
            log.error("LLM unavailable (error_type=%s)", type(exc).__name__)
        return None

    async def _call(self, messages: list[dict], temperature: float) -> str | None:
        """One in-character request: persona system prompt + few-shot + the given messages."""
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": self.pack.persona["system_prompt"]}, *self.fewshot, *messages],
            "stream": False,
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": 200,
        }
        return await self._post_chat(payload)

    async def chat_text(self, system: str, messages: list[dict], think: bool = True, temperature: float = 0.7,
                        num_predict: int = 6000, timeout: int = 900) -> str | None:
        """A free-form request (used by the generator for planning and reviewing)."""
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": num_predict,
        }
        return await self._post_chat(payload, timeout)

    async def chat_json(self, system: str, messages: list[dict], schema: dict, temperature: float = 0.7,
                        num_predict: int = 1800, timeout: int = 240) -> str | None:
        """A request that must answer with JSON matching `schema` (OpenAI response_format)."""
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": num_predict,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "lorequest_response",
                    "strict": True,
                    "schema": _strict_schema(schema),
                },
            },
        }
        return await self._post_chat(payload, timeout)

    # ---------- reply checks ----------
    def clean(self, text: str) -> str:
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
        text = _EMOJI_RE.sub("", text).replace("*", "").replace("#", "")
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > self.max_chars:
            cut = text[: self.max_chars]
            end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
            text = cut[: end + 1] if end > 100 else cut
        return text

    def valid(self, text: str, required: str | None = None) -> bool:
        required_text = (
            (self.pack.validation.get("required_substring") or "").lower()
            if required is None
            else required.lower()
        )
        return (
            len(text) >= 20
            and (not required_text or required_text in text.lower())
            and not (self.reject_cjk and _CJK_RE.search(text))
            and not any(p.search(text) for p in self.forbidden)
        )

    async def ask(
        self,
        messages: list[dict],
        fallback: str,
        validate: bool = True,
        required: str | None = None,
    ) -> str:
        """Up to three attempts with decreasing temperature; if validation never passes, return the fallback."""
        if not validate:
            raw = await self._call(messages, 0.7)
            return self.clean(raw) if raw else fallback
        for temperature in (0.7, 0.5, 0.4):
            raw = await self._call(messages, temperature)
            if raw is None:
                break  # server unavailable: retries are pointless
            text = self.clean(raw)
            if self.valid(text, required):
                return text
            log.warning("LLM reply failed validation; retrying: %s", redact_sensitive(text[:120]))
        return fallback
