"""Pool de conexiones a MySQL, tablas propias de la app (esquema rag) y ejecución de consultas."""
import json
import ssl
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import aiomysql

from .config import get_settings

_pool: aiomysql.Pool | None = None


def _ssl_context() -> ssl.SSLContext | None:
    s = get_settings().mysql
    if not s.ssl:
        return None
    return ssl.create_default_context(cafile=s.ssl_ca)


async def create_pool(maxsize: int = 10) -> aiomysql.Pool:
    s = get_settings().mysql
    return await aiomysql.create_pool(
        host=s.host,
        port=s.port,
        user=s.user,
        password=s.password,
        ssl=_ssl_context(),
        charset="utf8mb4",
        autocommit=True,
        minsize=1,
        maxsize=maxsize,
        cursorclass=aiomysql.DictCursor,
    )


async def init_pool(create_tables: bool = True) -> None:
    global _pool
    _pool = await create_pool()
    if create_tables:
        await ensure_tables()


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        await _pool.wait_closed()
        _pool = None


def pool() -> aiomysql.Pool:
    if _pool is None:
        raise RuntimeError("El pool de base de datos no está inicializado")
    return _pool


async def fetchall(sql: str, args: Any = None) -> list[dict]:
    async with pool().acquire() as conn, conn.cursor() as cur:
        await cur.execute(sql, args)
        return list(await cur.fetchall())


async def execute(sql: str, args: Any = None) -> int:
    """Ejecuta una sentencia y devuelve el último id insertado."""
    async with pool().acquire() as conn, conn.cursor() as cur:
        await cur.execute(sql, args)
        return cur.lastrowid


# --- Tablas propias (esquema rag) ---------------------------------------------------------------

def _ddl() -> list[str]:
    s = get_settings().mysql
    return [
        f"""
        create table if not exists {s.chat_table} (
            id          bigint unsigned not null auto_increment primary key,
            user_id     varchar(200)    not null,
            question    text            not null,
            answer      mediumtext      not null,
            sql_query   text            null,
            created_at  datetime(3)     not null default current_timestamp(3),
            key idx_chat_user_id (user_id, id)
        ) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci
        comment='Historial de preguntas y respuestas del chat RAG'
        """,
        f"""
        create table if not exists {s.dictionary_table} (
            id                  int unsigned    not null auto_increment primary key,
            esquema             varchar(64)     not null,
            objeto              varchar(64)     not null,
            tipo                enum('tabla','vista','procedimiento','funcion') not null,
            modulo              varchar(40)     null     comment 'Código de rag.modulo',
            descripcion         text            null     comment 'Qué representa la tabla o qué hace la rutina',
            descripcion_manual  tinyint(1)      not null default 0
                                comment '1 = editada a mano; scripts.build_dictionary no la sobrescribe',
            detalle             json            not null comment 'Columnas, PK y FK; o parámetros y tablas usadas',
            notas               text            null     comment 'Reglas de negocio escritas a mano',
            activo              tinyint(1)      not null default 1 comment '0 = no se envía al modelo',
            filas_aprox         bigint          null,
            firma               char(64)        null     comment 'Hash de la estructura al generar la descripción',
            actualizado_en      datetime        not null default current_timestamp on update current_timestamp,
            unique key uq_diccionario_objeto (esquema, objeto, tipo),
            key idx_diccionario_modulo (modulo)
        ) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci
        comment='Diccionario de datos que usa el RAG como contexto'
        """,
        f"""
        create table if not exists {s.module_table} (
            codigo          varchar(40)     not null primary key,
            nombre          varchar(100)    not null,
            descripcion     text            null comment 'Qué cubre el módulo y significado de sus siglas; se envía al modelo',
            palabras_clave  text            null comment 'Términos con que el usuario pregunta; se usan para elegir tablas',
            actualizado_en  datetime        not null default current_timestamp on update current_timestamp
        ) engine=InnoDB default charset=utf8mb4 collate=utf8mb4_unicode_ci
        comment='Módulos funcionales del sistema para agrupar el diccionario del RAG'
        """,
    ]


async def ensure_tables() -> None:
    """Crea solo las tablas que falten: así basta con SELECT/INSERT/UPDATE/DELETE si ya existen."""
    rag_schema = get_settings().mysql.rag_schema
    existing = {
        r["t"] for r in await fetchall(
            "select table_name t from information_schema.tables where table_schema = %s", (rag_schema,)
        )
    }
    for name, stmt in zip(("chat_messages", "diccionario", "modulo"), _ddl()):
        if name not in existing:
            await execute(stmt)


# --- Chat ---------------------------------------------------------------------------------------

_MSG_COLS = "id, user_id, question, answer, sql_query, created_at"


async def save_message(user_id: str, question: str, answer: str, sql_query: str | None) -> dict:
    t = get_settings().mysql.chat_table
    new_id = await execute(
        f"insert into {t} (user_id, question, answer, sql_query) values (%s, %s, %s, %s)",
        (user_id, question, answer, sql_query),
    )
    rows = await fetchall(f"select {_MSG_COLS} from {t} where id = %s", (new_id,))
    return rows[0]


async def recent_messages(user_id: str, limit: int) -> list[dict]:
    """Últimos `limit` intercambios del usuario, en orden cronológico (antiguo -> reciente)."""
    if limit <= 0:
        return []
    rows = await fetchall(
        f"select {_MSG_COLS} from {get_settings().mysql.chat_table} "
        "where user_id = %s order by id desc limit %s",
        (user_id, limit),
    )
    return list(reversed(rows))


async def history_page(user_id: str, cursor: int | None, limit: int) -> tuple[list[dict], bool]:
    """Página de historial, del más reciente al más antiguo.

    `cursor` es el id del mensaje más antiguo ya cargado; se devuelven los anteriores a él.
    Se pide limit+1 filas para saber si quedan más sin hacer un count.
    """
    rows = await fetchall(
        f"select {_MSG_COLS} from {get_settings().mysql.chat_table} "
        "where user_id = %s and (%s is null or id < %s) order by id desc limit %s",
        (user_id, cursor, cursor, limit + 1),
    )
    has_more = len(rows) > limit
    return rows[:limit], has_more


async def clear_history(user_id: str) -> None:
    """Borra todos los mensajes del usuario: es el contexto que rag.answer usa en la conversación."""
    await execute(f"delete from {get_settings().mysql.chat_table} where user_id = %s", (user_id,))


# --- Diccionario --------------------------------------------------------------------------------

async def dictionary_entries() -> list[dict]:
    """Entradas activas del diccionario (rag.diccionario), con los datos de su módulo (rag.modulo)."""
    s = get_settings().mysql
    rows = await fetchall(
        "select d.esquema, d.objeto, d.tipo, d.descripcion, d.detalle, d.notas, d.filas_aprox, d.modulo, "
        "m.nombre modulo_nombre, m.descripcion modulo_descripcion, m.palabras_clave "
        f"from {s.dictionary_table} d left join {s.module_table} m on m.codigo = d.modulo "
        "where d.activo = 1 order by d.esquema, d.tipo, d.objeto"
    )
    for r in rows:
        if isinstance(r["detalle"], (str, bytes)):
            r["detalle"] = json.loads(r["detalle"])
    return rows


# --- Consultas generadas por el modelo ----------------------------------------------------------

async def run_readonly_query(sql: str, max_rows: int, timeout_ms: int) -> list[dict[str, Any]]:
    """Ejecuta la consulta generada por el modelo en una transacción de solo lectura."""
    # args=None: PyMySQL no interpreta los '%' de la consulta (p. ej. LIKE '%x%').
    wrapped = f"select /*+ MAX_EXECUTION_TIME({int(timeout_ms)}) */ * from (\n{sql}\n) as _rag_q limit {int(max_rows)}"
    async with pool().acquire() as conn, conn.cursor() as cur:
        await cur.execute("start transaction read only")
        try:
            await cur.execute(wrapped)
            rows = await cur.fetchall()
        finally:
            await cur.execute("rollback")
    return [{k: _jsonable(v) for k, v in r.items()} for r in rows]


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, (datetime, date, time)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, timedelta):  # columnas TIME
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        # BIT(n) llega como bytes: b'\x01' -> 1
        if len(v) <= 8 and any(b < 32 or b > 126 for b in v):
            return int.from_bytes(v, "big")
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).hex()
    return str(v)
