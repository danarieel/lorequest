"""OpenAI-compatible chat client: clean, validated replies."""
from __future__ import annotations

import asyncio
import logging
import re

import aiohttp

from .pack import Pack

log = logging.getLogger("lorequest.llm")

_EMOJI_RE = re.compile("[\\U0001F300-\\U0001FAFF\\u2600-\\u27BF]")
_CJK_RE = re.compile("[\\u3040-\\u30ff\\u4e00-\\u9fff]")


class LLM:
    def __init__(self, pack: Pack, base_url: str, model: str, api_key: str = "", reviewer_model: str = ""):
        self.pack = pack
        self.base = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        # The reviewer is a separate client without another reviewer, preventing recursion.
        self.reviewer = self if not reviewer_model else LLM(pack, base_url, reviewer_model, api_key)
        v = pack.validation
        self.required = (v.get("required_substring") or "").lower()
        self.forbidden = [re.compile(p, re.I) for p in v.get("forbidden_patterns", [])]
        self.reject_cjk = bool(v.get("reject_cjk", True))
        self.max_chars = int(v.get("max_chars", 450))
        self.fewshot = []
        for pair in pack.persona.get("fewshot") or []:
            self.fewshot += [{"role": "user", "content": pair["user"]}, {"role": "assistant", "content": pair["assistant"]}]

    async def wait_ready(self, timeout: int = 90) -> bool:
        """Wait until the OpenAI-compatible endpoint responds (checks /models)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session:
                    async with session.get(f"{self.base}/models", headers=self._headers()) as response:
                        if response.status in (200, 401, 403):
                            return True
            except Exception:
                pass
            await asyncio.sleep(3)
        return False

    async def ping(self) -> bool:
        """Warm the model up and check that it exists."""
        return await self._call([{"role": "user", "content": "Say one word."}], 0.7) is not None

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    async def _post_chat(self, payload: dict, timeout: int = 90, fallback_payload: dict | None = None) -> str | None:
        """POST /chat/completions. Return message text, or None on transport/API failure."""
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
                async with session.post(f"{self.base}/chat/completions", json=payload, headers=self._headers()) as response:
                    if response.status == 200:
                        data = await response.json()
                        choices = data.get("choices") or []
                        if choices:
                            return choices[0].get("message", {}).get("content", "")
                        return ""
                    error_body = await response.text()
                    if fallback_payload is not None and response.status in (400, 404, 422):
                        log.warning("LLM rejected structured output (%s); retrying with JSON mode", response.status)
                        async with session.post(
                            f"{self.base}/chat/completions",
                            json=fallback_payload,
                            headers=self._headers(),
                        ) as fallback_response:
                            if fallback_response.status == 200:
                                data = await fallback_response.json()
                                choices = data.get("choices") or []
                                return choices[0].get("message", {}).get("content", "") if choices else ""
                            log.error("LLM JSON-mode fallback HTTP %s: %s",
                                      fallback_response.status, await fallback_response.text())
                    else:
                        log.error("LLM HTTP %s: %s", response.status, error_body)
        except Exception:
            log.exception("LLM unavailable")
        return None

    async def _call(self, messages: list[dict], temperature: float) -> str | None:
        """One in-character request: persona system prompt + few-shot + given messages."""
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
        """Request output constrained by the supplied JSON schema."""
        messages_payload = [{"role": "system", "content": system}, *messages]
        payload = {
            "model": self.model,
            "messages": messages_payload,
            "stream": False,
            "temperature": temperature,
            "top_p": 0.9,
            "max_tokens": num_predict,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "lorequest_response",
                    "strict": True,
                    "schema": schema,
                },
            },
        }
        fallback_payload = {**payload, "response_format": {"type": "json_object"}}
        return await self._post_chat(payload, timeout, fallback_payload=fallback_payload)

    def clean(self, text: str) -> str:
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
        text = _EMOJI_RE.sub("", text).replace("*", "").replace("#", "")
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > self.max_chars:
            cut = text[: self.max_chars]
            end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
            text = cut[: end + 1] if end > 100 else cut
        return text

    def valid(self, text: str, required_substring: str | None = None) -> bool:
        required = self.required if required_substring is None else required_substring.lower()
        return (
            len(text) >= 20
            and (not required or required in text.lower())
            and not (self.reject_cjk and _CJK_RE.search(text))
            and not any(pattern.search(text) for pattern in self.forbidden)
        )

    async def ask(self, messages: list[dict], fallback: str, validate: bool = True,
                  required_substring: str | None = None) -> str:
        """Try up to three temperatures; use the authored fallback if validation fails."""
        if not validate:
            raw = await self._call(messages, 0.7)
            return self.clean(raw) if raw else fallback
        for temperature in (0.7, 0.5, 0.4):
            raw = await self._call(messages, temperature)
            if raw is None:
                break
            text = self.clean(raw)
            if self.valid(text, required_substring=required_substring):
                return text
            log.warning("Reply failed validation, retrying: %r", text[:120])
        return fallback
