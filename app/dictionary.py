"""Diccionario de datos: se lee de la tabla rag.diccionario y se eligen las entradas relevantes por pregunta.

Recuperación ligera por coincidencia de palabras (sin embeddings). Si el diccionario crece mucho,
este es el lugar para cambiar a embeddings.
"""
import re
import unicodedata
from dataclasses import dataclass, field

from . import db

_STOPWORDS = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al", "a", "en", "y", "o",
    "que", "por", "para", "con", "sin", "se", "su", "sus", "es", "son", "cual", "cuales", "cuanto",
    "cuantos", "cuantas", "como", "donde", "cuando", "mas", "menos", "me", "mi", "lo", "le", "les",
    "hay", "este", "esta", "estos", "estas", "the", "of", "and", "or", "to", "in", "for", "is", "are",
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
        if len(w) < 3 or w in _STOPWORDS:
            prev = set()
            continue
        variants = {w}
        # singular simple: "pedidos" -> "pedido", "ciudades" -> "ciudade"/"ciudad"
        if w.endswith("es") and len(w) > 4:
            variants.add(w[:-2])
        if w.endswith("s") and len(w) > 3:
            variants.add(w[:-1])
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
        if self.notas:
            lines.append(f"Notas: {self.notas}")
        return "\n".join(lines)


class DataDictionary:
    def __init__(self) -> None:
        self.entries: list[Entry] = []

    @property
    def tables(self) -> list[Entry]:
        return [e for e in self.entries if not e.is_routine]

    @property
    def routines(self) -> list[Entry]:
        return [e for e in self.entries if e.is_routine]

    async def reload(self) -> None:
        entries = []
        for r in await db.dictionary_entries():
            e = Entry(**r)
            e.name_tokens = _tokens(_split_name(e.objeto))
            cols = " ".join(c["nombre"] for c in e.detalle.get("columnas", []))
            e.tokens = _tokens(" ".join(filter(None, [_split_name(cols), e.descripcion, e.notas]))) | e.name_tokens
            entries.append(e)
        self.entries = entries

    def relevant(self, text: str, k_tables: int, k_routines: int) -> list[Entry]:
        q = _tokens(text)

        def top(items: list[Entry], k: int, fallback: bool) -> list[Entry]:
            if k <= 0 or not items:
                return []
            # Ante coincidencias parecidas, primero las que tienen datos: las tablas vacías no responden nada.
            scored = sorted(
                ((len(q & e.tokens) + 3 * len(q & e.name_tokens), e) for e in items),
                key=lambda x: (x[0] > 0 and x[1].filas_aprox != 0, x[0]),
                reverse=True,
            )
            picked = [e for s, e in scored[:k] if s > 0]
            return picked or ([e for _, e in scored[:k]] if fallback else [])

        # Las rutinas solo entran si coinciden con la pregunta; las tablas siempre (como contexto mínimo).
        return top(self.tables, k_tables, fallback=True) + top(self.routines, k_routines, fallback=False)
