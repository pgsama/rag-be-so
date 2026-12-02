# RAG Be So

Servicio FastAPI que responde preguntas en lenguaje natural sobre una base de datos MySQL,
usando un modelo de DeepSeek y un diccionario de datos (tabla `rag.diccionario`) como contexto.

## Cómo funciona

1. `POST /chat` recibe `user_id` y `prompt`.
2. Se cargan los últimos mensajes del usuario (historial) para entender preguntas de seguimiento.
3. Se eligen las tablas y rutinas relevantes de `rag.diccionario` (coincidencia de palabras) y se pasan al modelo.
4. DeepSeek genera una consulta `SELECT`, que se ejecuta en una **transacción de solo lectura**, con
   `MAX_EXECUTION_TIME` y un límite de filas.
5. DeepSeek redacta la respuesta a partir de los resultados. Si el SQL falla, se reintenta una vez
   pasándole el error.
6. Pregunta, respuesta y SQL se guardan en `rag.chat_messages` para restaurar el chat.

```
app/
  main.py         endpoints FastAPI
  rag.py          flujo RAG (prompts, validación de SQL, reintento)
  dictionary.py   carga de rag.diccionario y búsqueda de entradas relevantes
  db.py           conexión a MySQL, tablas del esquema rag, historial y ejecución de consultas
  llm.py          cliente DeepSeek (API compatible con OpenAI)
  config.py       lectura de env/config.json
scripts/build_dictionary.py   analiza los esquemas y llena rag.diccionario
env/              credenciales (ignorado por git)
```

## Requisitos

- Python 3.10 o superior
- MySQL 8.0.20 o superior y una API key de DeepSeek

## Instalación

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Configuración

Edita `env/config.json` (está en `.gitignore`; `env/config.example.json` es la plantilla que sí se sube):

| Campo | Qué poner |
|---|---|
| `mysql.host`, `port`, `user`, `password` | Conexión a MySQL. |
| `mysql.rag_schema` | Esquema propio de la app (por defecto `rag`): `chat_messages` y `diccionario`. Se crean solas al arrancar. |
| `mysql.schemas` | Esquemas de negocio que se documentan y que el modelo puede consultar. |
| `mysql.ssl` / `mysql.ssl_ca` | `false` = sin TLS. Para TLS verificado: `true` y la ruta a la CA del servidor. |
| `deepseek.api_key` | Tu API key de https://platform.deepseek.com |
| `deepseek.model` | `deepseek-chat` (rápido, recomendado) o `deepseek-reasoner` (razona más, más lento). |
| `deepseek.temperature` | 0 a 1. Bajo = SQL más estable. Se ignora con `deepseek-reasoner`. |
| `rag.history_messages` | Cuántos intercambios previos se pasan como contexto. |
| `rag.max_tables_in_context` | Máximo de tablas/vistas del diccionario que se envían por pregunta. |
| `rag.max_routines_in_context` | Máximo de procedimientos/funciones (solo si coinciden con la pregunta). |
| `rag.max_rows` | Filas máximas que se leen de cada consulta. |
| `rag.statement_timeout_ms` | Tiempo máximo de cada consulta. |

### Permisos del usuario de MySQL

```sql
-- lectura de los esquemas de negocio
GRANT SELECT ON nuevo.* TO 'usuario'@'%';            -- uno por esquema de mysql.schemas
-- esquema propio de la app
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX ON rag.* TO 'usuario'@'%';
-- leer el código de procedimientos y funciones (para documentarlos)
GRANT SHOW_ROUTINE ON *.* TO 'usuario'@'%';
```

Las consultas del modelo se ejecutan en `START TRANSACTION READ ONLY`, así que aunque el usuario pueda
escribir en `rag`, el SQL generado no puede modificar nada.

## Diccionario de datos (`rag.diccionario`)

Una fila por tabla, vista, procedimiento o función:

| Columna | Contenido |
|---|---|
| `esquema`, `objeto`, `tipo` | Identifican el objeto (`tabla`, `vista`, `procedimiento`, `funcion`). |
| `descripcion` | Qué representa la tabla o qué hace la rutina. |
| `detalle` (JSON) | Columnas (tipo, PK, comentario, `descripcion`), FK; o parámetros, retorno y tablas que usa. |
| `notas` | Reglas de negocio escritas a mano. El script nunca las toca. |
| `descripcion_manual` | Pon `1` si editas la descripción a mano: el script ya no la sobrescribe. |
| `activo` | `0` = no se envía al modelo (las tablas de respaldo/temporales entran con `0`). |

Para llenarlo o actualizarlo tras cambios en la base:

```bash
.venv/bin/python -m scripts.build_dictionary --dry-run   # ver qué haría, sin escribir
.venv/bin/python -m scripts.build_dictionary             # describe con DeepSeek lo nuevo o modificado
```

Lee `information_schema` (columnas, PK, FK, parámetros y código de las rutinas) y pide a DeepSeek una
descripción breve de cada objeto. Solo vuelve a describir los objetos cuya estructura cambió. Otras
opciones: `--forzar`, `--sin-llm`, `--esquemas a b`, `--purgar`. Después llama a `POST /dictionary/reload`
o reinicia el servidor.

## Ejecutar

```bash
.venv/bin/uvicorn app.main:app --reload --port 8000
```

Documentación interactiva: http://localhost:8000/docs

## Endpoints

### `POST /chat`

```json
{ "user_id": "usuario-123", "prompt": "¿Cuántos pedidos pagados hubo este mes?" }
```

Respuesta:

```json
{
  "id": 42,
  "user_id": "usuario-123",
  "question": "¿Cuántos pedidos pagados hubo este mes?",
  "answer": "Este mes hubo 318 pedidos pagados.",
  "sql_query": "select count(*) from nuevo.pedidos where ...",
  "created_at": "2026-11-30T18:30:00Z"
}
```

### `GET /history?user_id=...&cursor=...&limit=10`

Paginación por cursor para scroll infinito, del mensaje más reciente al más antiguo:

- Primera carga: `GET /history?user_id=usuario-123` (sin `cursor`).
- Siguiente página: pasa el `next_cursor` de la respuesta anterior.
- Cuando `has_more` es `false`, no hay más mensajes.

```json
{
  "items": [ { "id": 42, "question": "...", "answer": "...", "sql_query": "...", "created_at": "..." } ],
  "next_cursor": 33,
  "has_more": true
}
```

Los `items` llegan del más nuevo al más antiguo; en el frontend inviértelos para mostrarlos en orden
cronológico. Se usa cursor (id) en lugar de `offset` para que los mensajes nuevos no desplacen las páginas.

### `POST /history/clear`

Botón "Nuevo chat": borra físicamente todo el historial del usuario, que es también el contexto que el
agente usa en la conversación. Es idempotente (responde 200 aunque no haya mensajes).

```json
{ "user_id": "usuario-123" }
```

Respuesta: `{ "cleared": true }`. Devuelve 422 si `user_id` está vacío o falta. Se usa `POST` con cuerpo
(y no `DELETE`) porque el proxy de Trismegisto solo hace GET/POST; ese proxy toma el `user_id` de la
sesión, nunca del navegador.

### Otros

- `GET /health` comprueba que el servicio está vivo y cuántas tablas y rutinas tiene el diccionario.
- `POST /dictionary/reload` recarga `rag.diccionario`.

## Prueba rápida

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/chat -ContentType "application/json" -Body '{"user_id":"demo","prompt":"¿Cuántos clientes hay?"}'
```

```powershell
Invoke-RestMethod "http://localhost:8000/history?user_id=demo"
```
