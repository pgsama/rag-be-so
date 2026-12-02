"""Diccionario de datos: se lee de la tabla rag.diccionario y se eligen las entradas relevantes por pregunta.

Recuperación ligera por coincidencia de palabras (sin embeddings). Si el diccionario crece mucho,
este es el lugar para cambiar a embeddings.
"""
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from . import db

_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "a", "en", "y", "o",
    "que", "por", "para", "con", "sin", "se", "su", "sus", "es", "son", "cual", "cuales", "cuanto",
    "cuantos", "cuantas", "como", "donde", "cuando", "mas", "menos", "me", "mi", "lo", "le", "les",
    "hay", "este", "esta", "estos", "estas", "the", "of", "and", "or", "to", "in", "for", "is", "are",
    # palabras de dos letras comunes (las demás se conservan: siglas como HE, NM, NF)
    "no", "si", "ya", "tu", "yo", "te", "ti", "ni", "va", "ha", "nos", "id", "by", "on", "at", "it", "be",
    # verbos y pronombres de pregunta
    "quien", "quienes", "tiene", "tienen", "tuvo", "tuvieron", "hubo", "dame", "muestra", "muestrame", "lista",
    # prefijos habituales de rutinas que no aportan al buscar
    "sp", "usp", "fn", "proc", "tmp", "tb",
}

ROUTINE_TYPES = {"procedimiento", "funcion"}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", _normalize(text))
    out = set()
    prev: set[str] = set()
    for w in words:
        if len(w) < 2 or w in _STOPWORDS:
            prev = set()
            continue
        variants = {w}
        # singular simple: "pedidos" -> "pedido", "ciudades" -> "ciudade"/"ciudad"
        if w.endswith("es") and len(w) > 4:
            variants.add(w[:-2])
        if w.endswith("s") and len(w) > 3:
            variants.add(w[:-1])
        # género: "medico"/"medica", "programados"/"programadas" -> "medic", "programad"
        variants |= {v[:-1] for v in list(variants) if len(v) > 4 and v[-1] in "ao"}
        out |= variants
        # palabras seguidas unidas: "horas extras" -> "horaextra", para nombres como horaextra_recuperacion
        out |= {p + v for p in prev for v in variants}
        prev = variants
    return out


def _split_name(name: str) -> str:
    # personal_tipopago, verPlanilla -> "personal tipopago", "ver planilla"
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", name).replace("_", " ").replace(".", " ")


@dataclass
class Entry:
    esquema: str
    objeto: str
    tipo: str
    descripcion: str | None
    detalle: dict
    notas: str | None
    filas_aprox: int | None
    modulo: str | None = None
    modulo_nombre: str | None = None
    modulo_descripcion: str | None = None
    palabras_clave: str | None = None
    tokens: set[str] = field(default_factory=set)
    name_tokens: set[str] = field(default_factory=set)

    @property
    def name(self) -> str:
        return f"{self.esquema}.{self.objeto}"

    @property
    def is_routine(self) -> bool:
        return self.tipo in ROUTINE_TYPES

    def as_context(self) -> str:
        d = self.detalle
        if self.is_routine:
            params = ", ".join(f"{p['modo']} {p['nombre']} {p['tipo']}".strip() for p in d.get("parametros", []))
            head = f"### {self.tipo.upper()} {self.name}({params})"
            if d.get("retorna"):
                head += f" RETURNS {d['retorna']}"
            lines = [head, self.descripcion or "(sin descripción)"]
            if d.get("tablas_usadas"):
                lines.append("Tablas que usa: " + ", ".join(d["tablas_usadas"]))
        else:
            filas = f" (~{self.filas_aprox} filas)" if self.filas_aprox else ""
            lines = [f"### {self.tipo.upper()} {self.name}{filas}", self.descripcion or "(sin descripción)", "Columnas:"]
            fks = {fk["columna"]: fk["ref"] for fk in d.get("fks", [])}
            for c in d.get("columnas", []):
                line = f"- {c['nombre']} {c['tipo']}"
                if c.get("clave") == "PRI":
                    line += " PK"
                if c["nombre"] in fks:
                    line += f" -> {fks[c['nombre']]}"
                desc = c.get("descripcion") or c.get("comentario")
                if desc:
                    line += f": {desc}"
                lines.append(line)
        if self.modulo_nombre:
            lines.insert(1, f"Módulo: {self.modulo_nombre}")
        if self.notas:
            lines.append(f"Notas: {self.notas}")
        return "\n".join(lines)


class DataDictionary:
    def __init__(self) -> None:
        self.entries: list[Entry] = []
        self._idf: dict[str, float] = {}

    @property
    def tables(self) -> list[Entry]:
        return [e for e in self.entries if not e.is_routine]

    @property
    def routines(self) -> list[Entry]:
        return [e for e in self.entries if e.is_routine]

    async def reload(self) -> None:
        self.load(await db.dictionary_entries())

    def load(self, rows: list[dict]) -> None:
        entries = []
        for r in rows:
            e = Entry(**r)
            e.name_tokens = _tokens(_split_name(e.objeto))
            cols = " ".join(c["nombre"] for c in e.detalle.get("columnas", []))
            text = " ".join(filter(None, [_split_name(cols), e.descripcion, e.notas, e.modulo_nombre, e.palabras_clave]))
            e.tokens = _tokens(text) | e.name_tokens
            entries.append(e)
        self.entries = entries
        # Peso por rareza (IDF): "lsgh" distingue más que "dias", que aparece en cientos de objetos.
        df = Counter(t for e in entries for t in e.tokens)
        self._idf = {t: math.log(1 + len(entries) / n) for t, n in df.items()}

    def relevant(self, text: str, k_tables: int, k_routines: int) -> list[Entry]:
        q = _tokens(text)
        idf = self._idf

        def score(e: Entry) -> float:
            return sum(idf.get(t, 0) for t in q & e.tokens) + 2 * sum(idf.get(t, 0) for t in q & e.name_tokens)

        def top(items: list[Entry], k: int, fallback: bool) -> list[Entry]:
            if k <= 0 or not items:
                return []
            scored = sorted(((score(e), e) for e in items), key=lambda x: x[0], reverse=True)
            picked = [e for s, e in scored[:k] if s > 0]
            return picked or ([e for _, e in scored[:k]] if fallback else [])

        # Las rutinas solo entran si coinciden con la pregunta; las tablas siempre (como contexto mínimo).
        return top(self.tables, k_tables, fallback=True) + top(self.routines, k_routines, fallback=False)
