# Integrar RAG Be So en tu proyecto

Guía para conectar este servicio a una aplicación existente (backend + frontend) que ya trabaja
sobre una base MySQL. El servicio corre **aparte**, como microservicio, y tu aplicación le habla por HTTP.

```
 ┌──────────────┐     ┌──────────────────────┐     ┌────────────────────┐
 │  Frontend    │ ──▶ │  Backend de tu app   │ ──▶ │  RAG Be So (8000)  │ ──▶ MySQL (solo lectura)
 │  (chat UI)   │ ◀── │  auth + proxy /chat  │ ◀── │  FastAPI           │ ──▶ DeepSeek API
 └──────────────┘     └──────────────────────┘     └────────────────────┘
```

> **Importante:** el servicio no tiene autenticación propia. Confía en el `user_id` que recibe, así que
> cualquiera que llegue a él puede leer el historial de otro usuario o recargar el diccionario.
> Déjalo en una red privada y que solo tu backend lo llame, poniendo el `user_id` de la sesión
> (nunca el que mande el navegador).

---

## 1. Preparar MySQL

### 1.1 Usuario dedicado

Crea un usuario solo para el servicio, con lectura en tus esquemas de negocio y control sobre el esquema `rag`:

```sql
CREATE DATABASE IF NOT EXISTS rag CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER 'rag_app'@'%' IDENTIFIED BY 'una_password_larga';

-- lectura de los esquemas de negocio (uno por esquema que pongas en mysql.schemas)
GRANT SELECT ON mi_esquema.* TO 'rag_app'@'%';

-- esquema propio del servicio (historial + diccionario)
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX ON rag.* TO 'rag_app'@'%';

-- leer el código de procedimientos y funciones para documentarlos
GRANT SHOW_ROUTINE ON *.* TO 'rag_app'@'%';
```

Las tablas `rag.chat_messages` y `rag.diccionario` se crean solas al arrancar el servicio.

### 1.2 Esquemas expuestos

Pon en `mysql.schemas` solo los esquemas que el modelo puede consultar. Si hay tablas con datos
sensibles (contraseñas, tokens, datos personales que no deban salir en el chat), no le des `SELECT`
al usuario sobre ellas y márcalas con `activo = 0` en el diccionario (paso 3).

---

## 2. Instalar y configurar el servicio

```bash
git clone <repo> rag-be-so && cd rag-be-so
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp env/config.example.json env/config.json
```

Edita `env/config.json`:

```json
{
  "mysql": {
    "host": "10.0.0.5",
    "port": 3306,
    "user": "rag_app",
    "password": "una_password_larga",
    "rag_schema": "rag",
    "schemas": ["mi_esquema"],
    "ssl": false,
    "ssl_ca": null
  },
  "deepseek": {
    "api_key": "sk-...",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-chat",
    "temperature": 0.2
  },
  "rag": {
    "history_messages": 6,
    "max_tables_in_context": 8,
    "max_routines_in_context": 4,
    "max_rows": 100,
    "statement_timeout_ms": 15000
  }
}
```

Si prefieres guardar la configuración fuera del repo, usa la variable de entorno `RAG_CONFIG_PATH`:

```bash
RAG_CONFIG_PATH=/etc/rag-be-so/config.json .venv/bin/uvicorn app.main:app --port 8000
```

---

## 3. Generar el diccionario de datos

El modelo solo conoce lo que está en `rag.diccionario`. Llénalo a partir de tu base:

```bash
.venv/bin/python -m scripts.build_dictionary --dry-run   # revisar qué haría
.venv/bin/python -m scripts.build_dictionary             # escribir (describe con DeepSeek)
```

Después, revisa la tabla y mejórala a mano. Es lo que más influye en la calidad de las respuestas:

```sql
-- describir mejor una tabla y proteger la descripción frente al script
UPDATE rag.diccionario
SET descripcion = 'Pedidos de clientes. Un pedido pagado tiene estado = ''PAGADO''.',
    descripcion_manual = 1
WHERE esquema = 'mi_esquema' AND objeto = 'pedidos' AND tipo = 'tabla';

-- reglas de negocio que el modelo debe respetar
UPDATE rag.diccionario
SET notas = 'Las ventas se cuentan por fecha_pago, no por fecha_creacion. Excluir anulado = 1.'
WHERE esquema = 'mi_esquema' AND objeto = 'pedidos';

-- ocultar tablas al modelo
UPDATE rag.diccionario SET activo = 0
WHERE esquema = 'mi_esquema' AND objeto IN ('usuarios_tokens', 'logs');
```

Cada vez que cambie la estructura de la base, vuelve a ejecutar el script (solo redescribe lo que cambió)
y luego `POST /dictionary/reload`.

---

## 4. Levantar el servicio

### Desarrollo

```bash
.venv/bin/uvicorn app.main:app --reload --port 8000
curl http://localhost:8000/health
```

### Producción con systemd

`/etc/systemd/system/rag-be-so.service`:

```ini
[Unit]
Description=RAG Be So
After=network.target

[Service]
User=rag
WorkingDirectory=/opt/rag-be-so
Environment=RAG_CONFIG_PATH=/etc/rag-be-so/config.json
ExecStart=/opt/rag-be-so/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 2
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now rag-be-so
```

Escucha en `127.0.0.1` para que solo el backend (en la misma máquina) pueda llamarlo.

### Producción con Docker

`Dockerfile` de ejemplo:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY scripts ./scripts
ENV RAG_CONFIG_PATH=/config/config.json
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
```

```yaml
# docker-compose.yml (fragmento, junto a tu backend)
services:
  rag:
    build: ./rag-be-so
    volumes:
      - ./rag-be-so/env/config.json:/config/config.json:ro
    expose:
      - "8000"          # solo visible en la red interna de compose, sin "ports:"
  backend:
    # ...
    environment:
      RAG_URL: http://rag:8000
```

### CORS

En `app/main.py` está `allow_origins=["*"]`. Si el frontend llama directo al servicio (no recomendado),
cámbialo por la URL real de tu frontend. Si todo pasa por tu backend, CORS no aplica.

---

## 5. Conectar tu backend (proxy)

Tu backend expone sus propias rutas, comprueba la sesión y reenvía al servicio con el `user_id` del usuario autenticado.

### Node / Express

```js
// routes/chat.js
const express = require("express");
const router = express.Router();
const RAG_URL = process.env.RAG_URL || "http://127.0.0.1:8000";

router.post("/chat", requireAuth, async (req, res) => {
  const r = await fetch(`${RAG_URL}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: String(req.user.id), prompt: req.body.prompt }),
    signal: AbortSignal.timeout(90_000), // el modelo puede tardar
  });
  res.status(r.status).json(await r.json());
});

router.get("/chat/history", requireAuth, async (req, res) => {
  const params = new URLSearchParams({ user_id: String(req.user.id), limit: req.query.limit ?? "10" });
  if (req.query.cursor) params.set("cursor", req.query.cursor);
  const r = await fetch(`${RAG_URL}/history?${params}`);
  res.status(r.status).json(await r.json());
});

module.exports = router;
```

### Python / FastAPI

```python
import httpx
from fastapi import APIRouter, Depends

RAG_URL = "http://127.0.0.1:8000"
router = APIRouter(prefix="/chat")


@router.post("")
async def chat(body: dict, user=Depends(current_user)):
    async with httpx.AsyncClient(timeout=90) as client:
        r = await client.post(f"{RAG_URL}/chat", json={"user_id": str(user.id), "prompt": body["prompt"]})
    r.raise_for_status()
    return r.json()


@router.get("/history")
async def history(cursor: int | None = None, limit: int = 10, user=Depends(current_user)):
    params = {"user_id": str(user.id), "limit": limit}
    if cursor is not None:
        params["cursor"] = cursor
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(f"{RAG_URL}/history", params=params)
    r.raise_for_status()
    return r.json()
```

### PHP / Laravel

```php
// routes/api.php
Route::middleware('auth:sanctum')->group(function () {
    Route::post('/chat', function (Request $request) {
        $r = Http::timeout(90)->post(config('services.rag.url') . '/chat', [
            'user_id' => (string) $request->user()->id,
            'prompt'  => $request->input('prompt'),
        ]);
        return response()->json($r->json(), $r->status());
    });

    Route::get('/chat/history', function (Request $request) {
        $r = Http::timeout(15)->get(config('services.rag.url') . '/history', array_filter([
            'user_id' => (string) $request->user()->id,
            'cursor'  => $request->query('cursor'),
            'limit'   => $request->query('limit', 10),
        ]));
        return response()->json($r->json(), $r->status());
    });
});
```

No expongas `/dictionary/reload` al público; llámalo desde un panel de administración o tras desplegar.

---

## 6. Frontend: pantalla de chat

Contrato que devuelve tu backend (el mismo del servicio):

| Llamada | Respuesta |
|---|---|
| `POST /api/chat` `{ prompt }` | `{ id, user_id, question, answer, sql_query, created_at }` |
| `GET /api/chat/history?cursor=&limit=` | `{ items: [...], next_cursor, has_more }` |

- `answer` puede traer **Markdown** (listas, tablas): renderízalo con `marked`, `react-markdown`, etc.,
  sanitizando el HTML (p. ej. `DOMPurify`).
- `history.items` llega del más nuevo al más antiguo: inviértelo para mostrarlo en orden.
- Scroll infinito hacia arriba: guarda `next_cursor` y pídelo al llegar al tope mientras `has_more` sea `true`.
- `sql_query` es útil para depurar o para un botón "ver consulta" visible solo a administradores.

### Ejemplo en React

```jsx
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export default function Chat() {
  const [messages, setMessages] = useState([]);   // orden cronológico
  const [cursor, setCursor] = useState(null);
  const [hasMore, setHasMore] = useState(true);
  const [loading, setLoading] = useState(false);
  const [prompt, setPrompt] = useState("");
  const topRef = useRef(null);

  async function loadOlder() {
    if (!hasMore || loading) return;
    setLoading(true);
    const qs = new URLSearchParams({ limit: "10" });
    if (cursor) qs.set("cursor", cursor);
    const data = await fetch(`/api/chat/history?${qs}`).then((r) => r.json());
    setMessages((prev) => [...data.items.slice().reverse(), ...prev]);
    setCursor(data.next_cursor);
    setHasMore(data.has_more);
    setLoading(false);
  }

  useEffect(() => { loadOlder(); }, []);

  useEffect(() => {
    const obs = new IntersectionObserver(([e]) => e.isIntersecting && loadOlder());
    if (topRef.current) obs.observe(topRef.current);
    return () => obs.disconnect();
  }, [cursor, hasMore, loading]);

  async function send(e) {
    e.preventDefault();
    const text = prompt.trim();
    if (!text) return;
    setPrompt("");
    const tempId = `tmp-${Date.now()}`;
    setMessages((m) => [...m, { id: tempId, question: text, answer: null }]);
    try {
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: text }),
      });
      if (!r.ok) throw new Error((await r.json()).detail ?? r.statusText);
      const msg = await r.json();
      setMessages((m) => m.map((x) => (x.id === tempId ? msg : x)));
    } catch (err) {
      setMessages((m) => m.map((x) => (x.id === tempId ? { ...x, answer: `⚠️ ${err.message}` } : x)));
    }
  }

  return (
    <div className="chat">
      <div className="messages">
        <div ref={topRef} />
        {messages.map((m) => (
          <div key={m.id}>
            <p className="user">{m.question}</p>
            <div className="bot">
              {m.answer === null ? "Pensando…" : <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.answer}</ReactMarkdown>}
            </div>
          </div>
        ))}
      </div>
      <form onSubmit={send}>
        <input value={prompt} onChange={(e) => setPrompt(e.target.value)} maxLength={4000} />
        <button type="submit">Enviar</button>
      </form>
    </div>
  );
}
```

---

## 7. Errores y límites

| Situación | Qué devuelve | Qué hacer |
|---|---|---|
| `prompt` vacío o > 4000 caracteres, `user_id` > 200 | `422` | Validar en el frontend. |
| Fallo de DeepSeek o SQL inválido tras el reintento | `502` con `detail` | Mostrar "no pude responder, reformula la pregunta". |
| Consulta lenta | se corta a los `statement_timeout_ms` | Subir el límite o mejorar índices/diccionario. |
| Muchas filas | se leen como máximo `max_rows` | Preguntas más concretas o subir `max_rows`. |

Una respuesta suele tardar entre 3 y 20 s (dos llamadas al modelo + la consulta). Pon timeouts amplios
en el proxy (60–90 s) y un indicador de "pensando" en el frontend.

---

## 8. Checklist

- [ ] Usuario MySQL con `SELECT` solo en los esquemas expuestos y permisos sobre `rag`.
- [ ] `env/config.json` (o `RAG_CONFIG_PATH`) fuera de git, con la API key de DeepSeek.
- [ ] Diccionario generado, revisado, con `notas` de negocio y tablas sensibles en `activo = 0`.
- [ ] Servicio escuchando solo en red interna (`127.0.0.1` o red de Docker).
- [ ] Backend con rutas `/api/chat` y `/api/chat/history` que ponen el `user_id` de la sesión.
- [ ] `/dictionary/reload` sin exponer al público.
- [ ] Frontend renderiza Markdown sanitizado e invierte `history.items`.
- [ ] `GET /health` monitorizado.
