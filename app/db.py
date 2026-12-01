"""Pool de conexiones a Supabase (PostgreSQL) y acceso a la tabla del chat."""
from datetime import datetime
from typing import Any

import asyncpg

from .config import get_settings

_pool: asyncpg.Pool | None = None


async def init_pool() -> None:
    global _pool
    settings = get_settings()
    # statement_cache_size=0 es necesario con el pooler de Supabase (pgbouncer en modo transacción).
    _pool = await asyncpg.create_pool(
        dsn=settings.supabase.db_url,
        min_size=1,
        max_size=10,
        statement_cache_size=0,
    )
    await ensure_chat_table()


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("El pool de base de datos no está inicializado")
    return _pool


def _table() -> str:
    return get_settings().supabase.chat_table


async def ensure_chat_table() -> None:
    t = _table()
    idx = t.replace(".", "_") + "_user_id_id_idx"
    async with pool().acquire() as conn:
        await conn.execute(
            f"""
            create table if not exists {t} (
                id          bigserial primary key,
                user_id     text        not null,
                question    text        not null,
                answer      text        not null,
                sql_query   text,
                created_at  timestamptz not null default now()
            );
            create index if not exists {idx} on {t} (user_id, id desc);
            """
        )


async def save_message(user_id: str, question: str, answer: str, sql_query: str | None) -> asyncpg.Record:
    async with pool().acquire() as conn:
        return await conn.fetchrow(
            f"""
            insert into {_table()} (user_id, question, answer, sql_query)
            values ($1, $2, $3, $4)
            returning id, user_id, question, answer, sql_query, created_at
            """,
            user_id, question, answer, sql_query,
        )


async def recent_messages(user_id: str, limit: int) -> list[asyncpg.Record]:
    """Últimos `limit` intercambios del usuario, en orden cronológico (antiguo -> reciente)."""
    if limit <= 0:
        return []
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            f"""
            select id, question, answer, sql_query, created_at
            from {_table()}
            where user_id = $1
            order by id desc
            limit $2
            """,
            user_id, limit,
        )
    return list(reversed(rows))


async def history_page(user_id: str, cursor: int | None, limit: int) -> tuple[list[asyncpg.Record], bool]:
    """Página de historial, del más reciente al más antiguo.

    `cursor` es el id del mensaje más antiguo ya cargado; se devuelven los anteriores a él.
    Se pide limit+1 filas para saber si quedan más sin hacer un count.
    """
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            f"""
            select id, question, answer, sql_query, created_at
            from {_table()}
            where user_id = $1 and ($2::bigint is null or id < $2)
            order by id desc
            limit $3
            """,
            user_id, cursor, limit + 1,
        )
    has_more = len(rows) > limit
    return rows[:limit], has_more


async def run_readonly_query(sql: str, max_rows: int, timeout_ms: int) -> list[dict[str, Any]]:
    """Ejecuta la consulta generada por el modelo en una transacción de solo lectura."""
    wrapped = f"select * from ({sql}) as _rag_q limit {int(max_rows)}"
    async with pool().acquire() as conn:
        async with conn.transaction(readonly=True):
            await conn.execute(f"set local statement_timeout = {int(timeout_ms)}")
            rows = await conn.fetch(wrapped)
    return [{k: _jsonable(v) for k, v in dict(r).items()} for r in rows]


def _jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v)
