"""Diccionario de datos: carga los .json de data_dictionary/ y elige los relevantes para cada pregunta.

Recuperación ligera por coincidencia de palabras (sin embeddings): suficiente para decenas de
tablas. Si el diccionario crece mucho, este es el lugar para cambiar a embeddings (pgvector).
"""
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .config import DICTIONARY_DIR

_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "a", "en", "y", "o",
    "que", "por", "para", "con", "sin", "se", "su", "sus", "es", "son", "cual", "cuales", "cuanto",
    "cuantos", "cuantas", "como", "donde", "cuando", "mas", "menos", "me", "mi", "lo", "le", "les",
    "hay", "este", "esta", "estos", "estas", "the", "of", "and", "or", "to", "in", "for", "is", "are",
}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", _normalize(text))
    out = set()
    for w in words:
        if len(w) < 3 or w in _STOPWORDS:
            continue
        out.add(w)
        # singular simple: "pedidos" -> "pedido", "ciudades" -> "ciudade"/"ciudad"
        if w.endswith("es") and len(w) > 4:
            out.add(w[:-2])
        if w.endswith("s") and len(w) > 3:
            out.add(w[:-1])
    return out


@dataclass
class TableDoc:
    name: str
    raw: dict
    tokens: set[str] = field(default_factory=set)
    name_tokens: set[str] = field(default_factory=set)

    def as_context(self) -> str:
        return json.dumps(self.raw, ensure_ascii=False, indent=2)


class DataDictionary:
    def __init__(self, directory: Path = DICTIONARY_DIR):
        self.directory = directory
        self.tables: list[TableDoc] = []
        self.reload()

    def reload(self) -> None:
        tables = []
        for path in sorted(self.directory.glob("*.json")):
            with path.open(encoding="utf-8") as f:
                data = json.load(f)
            # Un archivo puede describir una tabla (objeto) o varias (lista).
            for item in data if isinstance(data, list) else [data]:
                name = item.get("table") or path.stem
                name_tokens = _tokens(name.replace(".", " ").replace("_", " "))
                tables.append(TableDoc(name=name, raw=item, tokens=_tokens(json.dumps(item, ensure_ascii=False).replace("_", " ")), name_tokens=name_tokens))
        self.tables = tables

    def relevant(self, text: str, k: int) -> list[TableDoc]:
        if len(self.tables) <= k:
            return list(self.tables)
        q = _tokens(text)
        scored = []
        for t in self.tables:
            score = len(q & t.tokens) + 3 * len(q & t.name_tokens)
            scored.append((score, t))
        scored.sort(key=lambda x: x[0], reverse=True)
        picked = [t for s, t in scored[:k] if s > 0]
        return picked or [t for _, t in scored[:k]]
