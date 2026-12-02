"""Carga la configuración desde env/config.json."""
import json
import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("RAG_CONFIG_PATH", ROOT_DIR / "env" / "config.json"))

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class MySQLSettings(BaseModel):
    host: str
    port: int = 3306
    user: str
    password: str
    # Esquema propio de la app: historial del chat y diccionario de datos.
    rag_schema: str = "rag"
    # Esquemas de negocio que el modelo puede consultar (y que se documentan en el diccionario).
    schemas: list[str] = Field(default_factory=list)
    # TLS: false = sin cifrar. Para cifrar con verificación, ssl=true y ssl_ca con la CA del servidor.
    ssl: bool = False
    ssl_ca: str | None = None

    @field_validator("rag_schema")
    @classmethod
    def _valid_schema(cls, v: str) -> str:
        if not _IDENT.fullmatch(v):
            raise ValueError("rag_schema debe ser un identificador válido")
        return v

    @field_validator("schemas")
    @classmethod
    def _valid_schemas(cls, v: list[str]) -> list[str]:
        for s in v:
            if not _IDENT.fullmatch(s):
                raise ValueError(f"Esquema no válido: {s!r}")
        return v

    @property
    def chat_table(self) -> str:
        return f"`{self.rag_schema}`.`chat_messages`"

    @property
    def dictionary_table(self) -> str:
        return f"`{self.rag_schema}`.`diccionario`"

    @property
    def module_table(self) -> str:
        return f"`{self.rag_schema}`.`modulo`"


class DeepSeekSettings(BaseModel):
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    temperature: float = 0.2


class RagSettings(BaseModel):
    history_messages: int = Field(6, ge=0, le=50)
    max_tables_in_context: int = Field(8, ge=1)
    max_routines_in_context: int = Field(4, ge=0)
    max_rows: int = Field(100, ge=1, le=5000)
    statement_timeout_ms: int = Field(15000, ge=1000)


class Settings(BaseModel):
    mysql: MySQLSettings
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
