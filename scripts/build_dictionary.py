r"""Analiza las tablas, vistas, procedimientos y funciones de los esquemas configurados y llena rag.diccionario.

Uso (desde la raíz del proyecto):
    .venv/bin/python -m scripts.build_dictionary              # solo objetos nuevos o que cambiaron
    .venv/bin/python -m scripts.build_dictionary --dry-run    # analiza sin escribir ni llamar al LLM
    .venv/bin/python -m scripts.build_dictionary --forzar     # regenera todas las descripciones no manuales
    .venv/bin/python -m scripts.build_dictionary --sin-llm    # solo estructura (descripción = comentario de MySQL)
    .venv/bin/python -m scripts.build_dictionary --esquemas nuevo aniversario
    .venv/bin/python -m scripts.build_dictionary --salida env/rag.sql   # genera un .sql en vez de escribir

Es repetible:
- La estructura (columnas, PK, FK, parámetros) se lee de information_schema y se actualiza siempre.
- La descripción la redacta DeepSeek solo si el objeto es nuevo o su estructura cambió (columna `firma`).
- Las filas con descripcion_manual = 1 nunca se sobrescriben; `notas` y `activo` tampoco se tocan al actualizar.
- Las tablas de respaldo/temporales (bk_*, tmp_*, *_backup, *_copia, sufijos con fecha...) se insertan con activo = 0.
"""
import argparse
import asyncio
import hashlib
import json
import logging
import re
import textwrap
from collections import defaultdict
from pathlib import Path

from pymysql.converters import escape_string

from app import db, llm
from app.config import get_settings
from app.rag import _parse_json

log = logging.getLogger("build_dictionary")

MAX_BODY_CHARS = 8000
LLM_CONCURRENCY = 8

_BACKUP = re.compile(
    r"(^|_)(bk|bak|bkp|backup|copia|copy|old|respaldo|tmp|temp)(_|$)"  # bk_x, x_backup, x_copy_ul, tb_tmp_x
    r"|_\d{6,8}(_\d{4})?$",  # sufijo con fecha: boletas_pago_20260414, boletas_pago_240918_1520
    re.IGNORECASE,
)
# Tablas que aparecen tras estas palabras en el cuerpo de una rutina.
_TABLE_REF = re.compile(
    r"\b(?:from|join|into|update|table|exists)\s+`?(\w+)`?(?:\s*\.\s*`?(\w+)`?)?",
    re.IGNORECASE,
)

TABLE_PROMPT = """Documentas una base de datos MySQL de una empresa peruana. Escribe en español, claro y breve.
Te doy la estructura de una tabla. Responde SOLO con un objeto JSON:
{"descripcion": "<1 o 2 oraciones: qué representa cada fila y para qué se usa en el negocio>",
 "columnas": {"<columna>": "<descripción breve>"}}
En "columnas" incluye solo las columnas cuyo significado no sea obvio por su nombre (códigos, banderas, estados,
montos, fechas con significado especial), como máximo 15. Si algo es una suposición, dilo ("probablemente...").
No inventes valores concretos."""

ROUTINE_PROMPT = """Documentas una base de datos MySQL de una empresa peruana. Escribe en español, claro y breve.
Te doy el código de un procedimiento almacenado o función. Responde SOLO con un objeto JSON:
{"descripcion": "<1 a 3 oraciones: qué hace, qué recibe, qué devuelve o qué tablas modifica>"}"""


def _q(schemas: list[str]) -> str:
    return ", ".join(["%s"] * len(schemas))


def _firma(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def introspect(schemas: list[str]) -> list[dict]:
    """Lee information_schema y devuelve un objeto por tabla, vista, procedimiento o función."""
    ph = _q(schemas)
    tables = await db.fetchall(
        "select table_schema esquema, table_name objeto, table_type tt, table_rows filas, table_comment comentario "
        f"from information_schema.tables where table_schema in ({ph}) order by 1, 2",
        schemas,
    )
    columns = await db.fetchall(
        "select table_schema esquema, table_name objeto, column_name nombre, column_type tipo, is_nullable nulo, "
        "column_key clave, extra as extra, column_comment comentario "
        f"from information_schema.columns where table_schema in ({ph}) order by table_schema, table_name, ordinal_position",
        schemas,
    )
    fks = await db.fetchall(
        "select table_schema esquema, table_name objeto, column_name columna, referenced_table_schema rs, "
        "referenced_table_name rt, referenced_column_name rc "
        f"from information_schema.key_column_usage where table_schema in ({ph}) and referenced_table_name is not null",
        schemas,
    )
    routines = await db.fetchall(
        "select routine_schema esquema, routine_name objeto, routine_type rt, dtd_identifier retorna, "
        "routine_definition cuerpo, routine_comment comentario "
        f"from information_schema.routines where routine_schema in ({ph}) order by 1, 2",
        schemas,
    )
    params = await db.fetchall(
        "select specific_schema esquema, specific_name objeto, parameter_mode modo, parameter_name nombre, "
        "dtd_identifier tipo from information_schema.parameters "
        f"where specific_schema in ({ph}) and ordinal_position > 0 order by specific_schema, specific_name, ordinal_position",
        schemas,
    )

    cols_by = defaultdict(list)
    for c in columns:
        cols_by[(c["esquema"], c["objeto"])].append(
            {
                "nombre": c["nombre"],
                "tipo": c["tipo"],
                "nulo": c["nulo"] == "YES",
                "clave": c["clave"] or "",
                "extra": (c["extra"] or "").replace("DEFAULT_GENERATED", "").strip(),
                "comentario": c["comentario"] or "",
            }
        )
    fks_by = defaultdict(list)
    for f in fks:
        fks_by[(f["esquema"], f["objeto"])].append({"columna": f["columna"], "ref": f"{f['rs']}.{f['rt']}.{f['rc']}"})
    params_by = defaultdict(list)
    for p in params:
        params_by[(p["esquema"], p["objeto"])].append({"modo": p["modo"] or "", "nombre": p["nombre"], "tipo": p["tipo"]})

    known = {(t["esquema"].lower(), t["objeto"].lower()): f"{t['esquema']}.{t['objeto']}" for t in tables}
    out = []
    for t in tables:
        key = (t["esquema"], t["objeto"])
        cols = cols_by[key]
        detalle = {
            "comentario": t["comentario"] or "",
            "columnas": cols,
            "pk": [c["nombre"] for c in cols if c["clave"] == "PRI"],
            "fks": fks_by[key],
        }
        out.append({
            "esquema": t["esquema"],
            "objeto": t["objeto"],
            "tipo": "vista" if t["tt"] == "VIEW" else "tabla",
            "filas_aprox": t["filas"],
            "detalle": detalle,
            "firma": _firma(detalle),
            "cuerpo": None,
        })

    used_by = defaultdict(list)  # tabla -> rutinas que la usan
    for r in routines:
        key = (r["esquema"], r["objeto"])
        cuerpo = r["cuerpo"] or ""
        usadas = set()
        for a, b in _TABLE_REF.findall(cuerpo):
            esquema, nombre = (a, b) if b else (r["esquema"], a)
            real = known.get((esquema.lower(), nombre.lower()))
            if real:
                usadas.add(real)
        detalle = {
            "comentario": r["comentario"] or "",
            "parametros": params_by[key],
            "retorna": r["retorna"] if r["rt"] == "FUNCTION" else None,
            "tablas_usadas": sorted(usadas),
        }
        for u in usadas:
            used_by[u].append(f"{r['esquema']}.{r['objeto']}")
        out.append({
            "esquema": r["esquema"],
            "objeto": r["objeto"],
            "tipo": "funcion" if r["rt"] == "FUNCTION" else "procedimiento",
            "filas_aprox": None,
            "detalle": detalle,
            "firma": _firma({**detalle, "cuerpo": cuerpo}),
            "cuerpo": cuerpo,
        })

    for o in out:
        o["usada_por"] = sorted(used_by.get(f"{o['esquema']}.{o['objeto']}", []))
    return out


def _table_input(o: dict) -> str:
    d = o["detalle"]
    fks = {f["columna"]: f["ref"] for f in d["fks"]}
    lines = [f"Tabla: {o['esquema']}.{o['objeto']} ({o['tipo']}, ~{o['filas_aprox'] or 0} filas)"]
    if d["comentario"]:
        lines.append(f"Comentario: {d['comentario']}")
    lines.append("Columnas:")
    for c in d["columnas"]:
        extra = " ".join(filter(None, [
            "PK" if c["clave"] == "PRI" else "",
            f"-> {fks[c['nombre']]}" if c["nombre"] in fks else "",
            c["extra"],
            "NULL" if c["nulo"] else "NOT NULL",
            f"// {c['comentario']}" if c["comentario"] else "",
        ]))
        lines.append(f"- {c['nombre']} {c['tipo']} {extra}")
    if o["usada_por"]:
        lines.append("Rutinas que la usan: " + ", ".join(o["usada_por"][:20]))
    return "\n".join(lines)


def _routine_input(o: dict) -> str:
    d = o["detalle"]
    params = ", ".join(f"{p['modo']} {p['nombre']} {p['tipo']}".strip() for p in d["parametros"])
    cuerpo = o["cuerpo"] or "(cuerpo no visible)"
    if len(cuerpo) > MAX_BODY_CHARS:
        cuerpo = cuerpo[:MAX_BODY_CHARS] + "\n... (truncado)"
    lines = [f"{o['tipo'].capitalize()}: {o['esquema']}.{o['objeto']}({params})"]
    if d["retorna"]:
        lines.append(f"Retorna: {d['retorna']}")
    if d["comentario"]:
        lines.append(f"Comentario: {d['comentario']}")
    lines.append(f"Código:\n{cuerpo}")
    return "\n".join(lines)


async def describe(o: dict) -> str:
    """Pide a DeepSeek la descripción del objeto; en tablas también rellena columnas[].descripcion."""
    is_routine = o["tipo"] in ("procedimiento", "funcion")
    raw = await llm.chat([
        {"role": "system", "content": ROUTINE_PROMPT if is_routine else TABLE_PROMPT},
        {"role": "user", "content": _routine_input(o) if is_routine else _table_input(o)},
    ])
    data = _parse_json(raw)
    if not is_routine:
        notes = data.get("columnas") or {}
        for c in o["detalle"]["columnas"]:
            if notes.get(c["nombre"]):
                c["descripcion"] = str(notes[c["nombre"]]).strip()
    return str(data.get("descripcion") or "").strip()


def _lit(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, int):
        return str(v)
    return "'" + escape_string(str(v)) + "'"


_UPSERT_COLS = "esquema, objeto, tipo, descripcion, detalle, activo, filas_aprox, firma"
_UPSERT_TAIL = (
    "as nuevo on duplicate key update descripcion = nuevo.descripcion, detalle = nuevo.detalle, "
    "filas_aprox = nuevo.filas_aprox, firma = nuevo.firma"
)


def write_sql(path: Path, table: str, rows: list[tuple]) -> None:
    """Escribe un .sql con el DDL del esquema rag y el upsert de todas las filas del diccionario."""
    rows = sorted(rows, key=lambda r: (r[0], r[2], r[1]))
    parts = ["-- Generado por scripts.build_dictionary. Re-ejecutable: crea las tablas si faltan y hace upsert.",
             "SET NAMES utf8mb4;", ""]
    parts += [textwrap.dedent(stmt).strip() + ";\n" for stmt in db._ddl()]
    for i in range(0, len(rows), 50):
        values = ",\n".join("(" + ", ".join(_lit(v) for v in r) + ")" for r in rows[i : i + 50])
        parts.append(f"\ninsert into {table} ({_UPSERT_COLS}) values\n{values}\n{_UPSERT_TAIL};")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")


def _carry_column_notes(new: dict, old: dict) -> None:
    old_notes = {c["nombre"]: c.get("descripcion") for c in old.get("columnas", []) if c.get("descripcion")}
    for c in new.get("columnas", []):
        if c["nombre"] in old_notes:
            c["descripcion"] = old_notes[c["nombre"]]


async def main() -> None:
    ap = argparse.ArgumentParser(description="Llena rag.diccionario a partir de information_schema.")
    ap.add_argument("--esquemas", nargs="+", help="Esquemas a procesar (por defecto mysql.schemas del config)")
    ap.add_argument("--forzar", action="store_true", help="Regenera todas las descripciones no manuales")
    ap.add_argument("--sin-llm", action="store_true", help="No llama a DeepSeek")
    ap.add_argument("--dry-run", action="store_true", help="Solo analiza: no escribe ni llama al LLM")
    ap.add_argument("--purgar", action="store_true", help="Borra del diccionario objetos que ya no existen")
    ap.add_argument("--salida", type=Path, help="Escribe un .sql (DDL + upserts) en vez de modificar la base")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)

    settings = get_settings()
    schemas = args.esquemas or settings.mysql.schemas
    if not schemas:
        raise SystemExit("No hay esquemas: define mysql.schemas en env/config.json o usa --esquemas")
    use_llm = not (args.sin_llm or args.dry_run)
    table = settings.mysql.dictionary_table

    await db.init_pool(create_tables=not (args.dry_run or args.salida))
    try:
        objects = await introspect(schemas)
        n_routines = sum(o["tipo"] in ("procedimiento", "funcion") for o in objects)
        log.info("Encontrados %s objetos (%s rutinas) en %s", len(objects), n_routines, ", ".join(schemas))
        if n_routines == 0:
            log.warning("0 rutinas visibles: el usuario de MySQL necesita el privilegio SHOW_ROUTINE.")
        if any(o["tipo"] in ("procedimiento", "funcion") and not o["cuerpo"] for o in objects):
            log.warning("Hay rutinas sin cuerpo visible: se describirán solo por nombre y parámetros.")

        try:
            existing_rows = await db.fetchall(
                f"select esquema, objeto, tipo, descripcion, descripcion_manual, detalle, firma from {table} "
                f"where esquema in ({_q(schemas)})",
                schemas,
            )
        except Exception as e:
            if not (args.dry_run or args.salida):
                raise
            log.warning("No se pudo leer %s (%s); se asume vacío.", table, e)
            existing_rows = []
        existing = {}
        for r in existing_rows:
            if isinstance(r["detalle"], (str, bytes)):
                r["detalle"] = json.loads(r["detalle"])
            existing[(r["esquema"], r["objeto"], r["tipo"])] = r

        pending = []
        for o in objects:
            old = existing.get((o["esquema"], o["objeto"], o["tipo"]))
            o["activo"] = 0 if _BACKUP.search(o["objeto"]) else 1
            if old and old["descripcion_manual"]:
                o["descripcion"], o["needs_llm"] = old["descripcion"], False
            elif old and old["descripcion"] and old["firma"] == o["firma"] and not args.forzar:
                o["descripcion"], o["needs_llm"] = old["descripcion"], False
            else:
                o["descripcion"] = (old or {}).get("descripcion") or o["detalle"]["comentario"] or None
                o["needs_llm"] = True
            if old:  # si el LLM vuelve a describir, sus notas de columnas reemplazan a estas
                _carry_column_notes(o["detalle"], old["detalle"])
            pending.append(o)

        current = {(o["esquema"], o["objeto"], o["tipo"]) for o in objects}
        gone = sorted(k for k in existing if k not in current)
        to_llm = sum(o["needs_llm"] for o in pending)
        inactive = sum(not o["activo"] for o in pending if (o["esquema"], o["objeto"], o["tipo"]) not in existing)
        log.info("Para describir con LLM: %s | nuevos marcados como respaldo (activo=0): %s | ya no existen: %s",
                 to_llm, inactive, len(gone))

        if args.dry_run:
            by = defaultdict(int)
            for o in pending:
                by[(o["esquema"], o["tipo"], o["activo"])] += 1
            for (esq, tipo, act), n in sorted(by.items()):
                log.info("  %-12s %-14s %s %4d", esq, tipo, "activo  " if act else "respaldo", n)
            log.info("Respaldo/temporales detectados: %s",
                     ", ".join(f"{o['esquema']}.{o['objeto']}" for o in pending if not o["activo"]))
            sample = next((o for o in pending if o["tipo"] == "tabla" and o["usada_por"]), pending[0])
            log.info("\nEjemplo de entrada al LLM:\n%s", _table_input(sample))
            return

        sem = asyncio.Semaphore(LLM_CONCURRENCY)
        done = 0
        sql_rows: list[tuple] = []

        async def process(o: dict) -> None:
            nonlocal done
            firma = o["firma"]
            if o["needs_llm"]:
                if use_llm:
                    async with sem:
                        try:
                            o["descripcion"] = await describe(o) or o["descripcion"]
                        except Exception as e:
                            log.warning("Sin descripción para %s.%s: %s", o["esquema"], o["objeto"], e)
                            firma = None  # se reintenta en la próxima ejecución
                else:
                    firma = None
            row = (o["esquema"], o["objeto"], o["tipo"], o["descripcion"],
                   json.dumps(o["detalle"], ensure_ascii=False), o["activo"], o["filas_aprox"], firma)
            if args.salida:
                sql_rows.append(row)
            else:
                await db.execute(
                    f"insert into {table} ({_UPSERT_COLS}) values (%s, %s, %s, %s, %s, %s, %s, %s) {_UPSERT_TAIL}",
                    row,
                )
            done += 1
            if done % 25 == 0 or done == len(pending):
                log.info("  %s/%s", done, len(pending))

        await asyncio.gather(*(process(o) for o in pending))

        if args.salida:
            write_sql(args.salida, table, sql_rows)
            log.info("Escrito %s (%s filas). Ejecútalo en MySQL y luego llama a POST /dictionary/reload.",
                     args.salida, len(sql_rows))
            return

        if gone:
            names = ", ".join(f"{e}.{n} ({t})" for e, n, t in gone)
            if args.purgar:
                for e, n, t in gone:
                    await db.execute(f"delete from {table} where esquema = %s and objeto = %s and tipo = %s", (e, n, t))
                log.info("Eliminados del diccionario: %s", names)
            else:
                log.info("Ya no existen (usa --purgar para borrarlos): %s", names)
        log.info("Listo. Llama a POST /dictionary/reload o reinicia el servidor.")
    finally:
        await db.close_pool()


if __name__ == "__main__":
    asyncio.run(main())
