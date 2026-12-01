"""Carga la configuración desde env/config.json."""
import json
import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("RAG_CONFIG_PATH", ROOT_DIR / "env" / "config.json"))
DICTIONARY_DIR = Path(os.getenv("RAG_DICTIONARY_DIR", ROOT_DIR / "data_dictionary"))


class SupabaseSettings(BaseModel):
    db_url: str
    chat_table: str = "chat_messages"

    @field_validator("chat_table")
    @classmethod
    def _valid_identifier(cls, v: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?", v):
            raise ValueError("chat_table debe ser un identificador válido (ej. 'chat_messages' o 'public.chat_messages')")
        return v


class DeepSeekSettings(BaseModel):
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    temperature: float = 0.2


class RagSettings(BaseModel):
    history_messages: int = Field(6, ge=0, le=50)
    max_tables_in_context: int = Field(8, ge=1)
    max_rows: int = Field(100, ge=1, le=5000)
    statement_timeout_ms: int = Field(15000, ge=1000)


class Settings(BaseModel):
    supabase: SupabaseSettings
    deepseek: DeepSeekSettings
    rag: RagSettings = RagSettings()


@lru_cache
def get_settings() -> Settings:
    if not CONFIG_PATH.exists():
        raise RuntimeError(
            f"No existe {CONFIG_PATH}. Copia env/config.example.json a env/config.json y rellena tus credenciales."
        )
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return Settings.model_validate(json.load(f))
