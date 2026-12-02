import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from . import db, rag
from .schemas import ChatRequest, ClearHistoryRequest, ChatResponse, HistoryResponse, Message

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("rag")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_pool()
    await rag.dictionary().reload()  # carga rag.diccionario al arrancar
    yield
    await db.close_pool()


app = FastAPI(title="RAG Be So", version="0.1.0", lifespan=lifespan)

# Ajusta allow_origins a la URL de tu frontend en producción.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
async def health():
    d = rag.dictionary()
    return {"status": "ok", "tables_in_dictionary": len(d.tables), "routines_in_dictionary": len(d.routines)}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    try:
        result = await rag.answer(req.user_id, req.prompt)
    except Exception as e:
        log.exception("Error generando respuesta")
        raise HTTPException(status_code=502, detail=rag.MENSAJES["servicio"]) from e
    row = await db.save_message(req.user_id, req.prompt, result.answer, result.sql)
    return ChatResponse(**row)


@app.get("/history", response_model=HistoryResponse)
async def history(
    user_id: str = Query(..., min_length=1),
    cursor: int | None = Query(
        None, description="id del mensaje más antiguo ya cargado; omítelo en la primera carga"
    ),
    limit: int = Query(10, ge=1, le=50),
):
    rows, has_more = await db.history_page(user_id, cursor, limit)
    # Respuestas guardadas antes del filtro pueden traer SQL pegado: se limpian al mostrarlas.
    items = [Message(**{**r, "answer": rag.for_user(r["answer"], rag.MENSAJES["sin_datos"])}) for r in rows]
    return HistoryResponse(
        items=items,
        next_cursor=items[-1].id if has_more and items else None,
        has_more=has_more,
    )


@app.post("/history/clear")
async def clear_history(req: ClearHistoryRequest):
    """Elimina todo el historial (y por tanto el contexto) del usuario para empezar un chat nuevo."""
    await db.clear_history(req.user_id)
    return {"cleared": True}


@app.post("/dictionary/reload")
async def reload_dictionary():
    """Recarga rag.diccionario sin reiniciar el servidor (tras editarlo o tras scripts.build_dictionary)."""
    d = rag.dictionary()
    await d.reload()
    return {"tables": len(d.tables), "routines": len(d.routines)}
