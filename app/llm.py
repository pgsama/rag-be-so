"""Cliente de DeepSeek (API compatible con OpenAI)."""
from functools import lru_cache

from openai import AsyncOpenAI

from .config import get_settings


@lru_cache
def client() -> AsyncOpenAI:
    s = get_settings().deepseek
    return AsyncOpenAI(api_key=s.api_key, base_url=s.base_url)


async def chat(messages: list[dict]) -> str:
    s = get_settings().deepseek
    kwargs = {"model": s.model, "messages": messages}
    # deepseek-reasoner ignora/rechaza temperature
    if "reasoner" not in s.model:
        kwargs["temperature"] = s.temperature
    resp = await client().chat.completions.create(**kwargs)
    return (resp.choices[0].message.content or "").strip()
