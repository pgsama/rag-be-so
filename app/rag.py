"""Flujo RAG: diccionario de datos + historial -> SQL -> resultados -> respuesta."""
import json
import logging
import re
from dataclasses import dataclass

from . import db, llm
from .config import get_settings
from .dictionary import DataDictionary

log = logging.getLogger(__name__)

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|rename|grant|revoke|call|do|"
    r"handler|load|into|outfile|dumpfile|lock|unlock|set|flush|kill|shutdown|install|uninstall|"
    r"sleep|benchmark|get_lock|release_lock|load_file)\b",
    re.IGNORECASE,
)

# Mensajes fijos que ve el usuario final; nunca deben incluir detalles técnicos.
MENSAJES = {
    "error": "No fue posible completar tu solicitud en este momento. Por favor, inténtalo nuevamente más tarde.",
    "sin_datos": "No encontramos información relacionada con tu consulta.",
    "faltan_datos": "Para continuar, necesitamos que nos proporciones algunos datos adicionales.",
    "servicio": "Estamos experimentando inconvenientes con el servicio. Por favor, inténtalo nuevamente más tarde.",
}

ESTILO_RESPUESTA = """Reglas para cualquier texto que vea el usuario:
- Lenguaje sencillo, natural y profesional, sin tecnicismos ni términos informáticos.
- Nunca menciones bases de datos, tablas, columnas, consultas, SQL, procedimientos, API, código,
  errores técnicos ni cómo funciona el sistema por dentro.
- No inventes información que no esté en los datos. Si no la tienes, di: "No encontramos información
  relacionada con tu consulta". Si falta un dato para responder, pídelo con amabilidad.
- Respuestas breves, directas y enfocadas solo en lo que el usuario necesita saber."""

# Restos técnicos que el modelo a veces copia del historial a su respuesta.
_INTERNAL_NOTE = re.compile(r"\s*\[\s*SQL usado\s*:[\s\S]*$", re.IGNORECASE)
_SQL_BLOCK = re.compile(r"```\s*sql\b[\s\S]*?(```|$)", re.IGNORECASE)

PLANNER_PROMPT = """Eres un asistente que responde preguntas sobre los datos de una base MySQL 8.
Solo puedes usar las tablas y columnas descritas en el DICCIONARIO DE DATOS. No inventes tablas ni columnas.
Los procedimientos y funciones del diccionario sirven para entender la lógica del negocio y para responder
preguntas sobre ellos; no los ejecutes (nada de CALL).

Responde SIEMPRE con un único objeto JSON, sin texto adicional, con esta forma:
{{"needs_query": true|false, "sql": "<consulta o null>", "answer": "<respuesta o null>"}}

- Si para responder hace falta consultar datos: needs_query=true y en "sql" una sola sentencia SELECT
  (puede empezar con WITH) válida para MySQL 8, sin punto y coma final. Usa nombres calificados
  (esquema.tabla) y alias de columna únicos (la consulta se envuelve en una subconsulta). No modifiques datos.
- Si la pregunta se responde sin consultar (saludo, aclaración, algo que ya está en la conversación,
  o algo que no está en el diccionario): needs_query=false y en "answer" la respuesta.
- Usa la conversación previa para resolver referencias como "¿y el mes pasado?" o "de esos, ¿cuáles...?".
- El texto de "answer" lo lee el usuario final y debe cumplir las REGLAS DE ESTILO.
- Las notas "[SQL usado: ...]" del historial son internas, solo para ti: nunca las copies en "answer".

REGLAS DE ESTILO:
{estilo}

DICCIONARIO DE DATOS:
{dictionary}
"""

ANSWER_PROMPT = f"""Eres un asistente que atiende a usuarios finales. Responde la pregunta del usuario en el
mismo idioma en que la hizo, basándote ÚNICAMENTE en los datos proporcionados. Puedes usar Markdown
(listas o tablas) cuando ayude a leer la información; usa encabezados en lenguaje natural, no nombres técnicos.

{ESTILO_RESPUESTA}"""


@dataclass
class RagResult:
    answer: str
    sql: str | None


_dictionary = DataDictionary()


def dictionary() -> DataDictionary:
    return _dictionary


def _parse_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("El modelo no devolvió JSON")
    return json.loads(text[start : end + 1])


def _clean_sql(sql: str) -> str:
    sql = sql.strip().rstrip(";").strip()
    if ";" in sql:
        raise ValueError("Solo se permite una sentencia SQL")
    if not re.match(r"^(select|with)\b", sql, re.IGNORECASE):
        raise ValueError("Solo se permiten consultas SELECT")
    # Se quitan los literales de texto antes de buscar palabras prohibidas,
    # para no rechazar algo como WHERE estado = 'update'.
    if _FORBIDDEN.search(re.sub(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"", "''", sql)):
        raise ValueError("La consulta contiene palabras no permitidas")
    return sql


def for_user(text: str | None, fallback: str) -> str:
    """Quita del texto del modelo cualquier SQL o nota interna antes de mostrarlo al usuario."""
    text = _SQL_BLOCK.sub("", _INTERNAL_NOTE.sub("", text or "")).strip()
    return text or fallback


def _history_messages(history, include_sql: bool = True) -> list[dict]:
    msgs = []
    for h in history:
        # Se limpia también lo guardado: respuestas antiguas pueden traer la nota pegada.
        assistant = for_user(h["answer"], MENSAJES["sin_datos"])
        if include_sql and h["sql_query"]:
            assistant += f"\n\n[SQL usado: {h['sql_query']}]"
        msgs.append({"role": "user", "content": h["question"]})
        msgs.append({"role": "assistant", "content": assistant})
    return msgs


async def answer(user_id: str, prompt: str) -> RagResult:
    settings = get_settings().rag
    history = await db.recent_messages(user_id, settings.history_messages)

    # Para elegir tablas se usa la pregunta actual + las últimas preguntas (para preguntas de seguimiento).
    retrieval_text = " ".join([h["question"] for h in history[-2:]] + [prompt])
    entries = dictionary().relevant(retrieval_text, settings.max_tables_in_context, settings.max_routines_in_context)
    dict_context = "\n\n".join(e.as_context() for e in entries) or "(vacío)"
    # Descripción y siglas de cada módulo una sola vez, no repetidas en cada tabla.
    modulos = {e.modulo_nombre: e.modulo_descripcion for e in entries if e.modulo_nombre and e.modulo_descripcion}
    if modulos:
        dict_context = "MÓDULOS:\n" + "\n".join(f"- {n}: {d}" for n, d in modulos.items()) + "\n\n" + dict_context

    messages = [
        {"role": "system", "content": PLANNER_PROMPT.format(dictionary=dict_context, estilo=ESTILO_RESPUESTA)},
        *_history_messages(history),
        {"role": "user", "content": prompt},
    ]

    sql: str | None = None
    rows = None
    last_error = None
    for attempt in range(2):  # un reintento si el SQL falla
        raw = await llm.chat(messages)
        try:
            plan = _parse_json(raw)
        except (ValueError, json.JSONDecodeError):
            # El modelo respondió en texto libre: se toma como respuesta directa.
            return RagResult(answer=for_user(raw, MENSAJES["error"]), sql=None)

        if not plan.get("needs_query"):
            return RagResult(answer=for_user(plan.get("answer"), MENSAJES["sin_datos"]), sql=None)

        try:
            sql = _clean_sql(plan.get("sql") or "")
            rows = await db.run_readonly_query(sql, settings.max_rows, settings.statement_timeout_ms)
            break
        except Exception as e:  # SQL inválido o error de MySQL
            last_error = str(e)
            log.warning("Fallo de SQL (intento %s): %s | %s", attempt + 1, last_error, plan.get("sql"))
            messages += [
                {"role": "assistant", "content": raw},
                {
                    "role": "user",
                    "content": f"La consulta falló con este error: {last_error}. "
                    "Corrígela y responde de nuevo solo con el JSON.",
                },
            ]

    if rows is None:
        return RagResult(answer=MENSAJES["error"], sql=sql)

    if not rows:
        return RagResult(answer=MENSAJES["sin_datos"], sql=sql)

    results_json = json.dumps(rows, ensure_ascii=False, default=str)
    answer_messages = [
        {"role": "system", "content": ANSWER_PROMPT},
        *_history_messages(history, include_sql=False),
        {
            "role": "user",
            "content": f"Pregunta: {prompt}\n\n"
            f"Datos encontrados ({len(rows)} registros, máximo {settings.max_rows}):\n{results_json}",
        },
    ]
    text = await llm.chat(answer_messages)
    return RagResult(answer=for_user(text, MENSAJES["error"]), sql=sql)
