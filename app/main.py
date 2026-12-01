import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from . import db, rag
from .schemas import ChatRequest, ChatResponse, HistoryResponse, Message

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("rag")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_pool()
    rag.dictionary()  # carga el diccionario al arrancar
    yield
    await db.close_pool()


app = FastAPI(title="RAG Be So", version="0.1.0", lifespan=lifespan)

# Ajusta allow_origins a la URL de tu frontend en producción.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
async def health():
    return {"status": "ok", "tables_in_dictionary": len(rag.dictionary().tables)}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest):
    try:
        result = await rag.answer(req.user_id, req.prompt)
    except Exception as e:
        log.exception("Error generando respuesta")
        raise HTTPException(status_code=502, detail=f"Error al generar la respuesta: {e}") from e
    row = await db.save_message(req.user_id, req.prompt, result.answer, result.sql)
    return ChatResponse(**dict(row))


@app.get("/history", response_model=HistoryResponse)
async def history(
    user_id: str = Query(..., min_length=1),
    cursor: int | None = Query(
        None, description="id del mensaje más antiguo ya cargado; omítelo en la primera carga"
    ),
    limit: int = Query(10, ge=1, le=50),
):
    rows, has_more = await db.history_page(user_id, cursor, limit)
    items = [Message(**dict(r)) for r in rows]
    return HistoryResponse(
        items=items,
        next_cursor=items[-1].id if has_more and items else None,
        has_more=has_more,
    )


@app.post("/dictionary/reload")
async def reload_dictionary():
    """Recarga los .json de data_dictionary/ sin reiniciar el servidor."""
    rag.dictionary().reload()
    return {"tables": [t.name for t in rag.dictionary().tables]}
