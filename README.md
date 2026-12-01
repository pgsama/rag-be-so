# RAG Be So

Servicio FastAPI que responde preguntas en lenguaje natural sobre una base de datos PostgreSQL de Supabase,
usando un modelo de DeepSeek y un diccionario de datos en JSON como contexto.

## Cómo funciona

1. `POST /chat` recibe `user_id` y `prompt`.
2. Se cargan los últimos mensajes del usuario (historial) para entender preguntas de seguimiento.
3. Se eligen las tablas relevantes de `data_dictionary/` (coincidencia de palabras) y se pasan al modelo.
4. DeepSeek genera una consulta `SELECT`, que se ejecuta en una **transacción de solo lectura**, con
   `statement_timeout` y un límite de filas.
5. DeepSeek redacta la respuesta a partir de los resultados. Si el SQL falla, se reintenta una vez
   pasándole el error.
6. Pregunta, respuesta y SQL se guardan en la tabla `chat_messages` para restaurar el chat.

```
app/
  main.py         endpoints FastAPI
  rag.py          flujo RAG (prompts, validación de SQL, reintento)
  dictionary.py   carga y búsqueda en el diccionario de datos
  db.py           conexión a Supabase, historial y ejecución de consultas
  llm.py          cliente DeepSeek (API compatible con OpenAI)
  config.py       lectura de env/config.json
data_dictionary/  un .json por tabla (lo rellenas tú)
env/              credenciales (ignorado por git)
sql/schema.sql    tabla del chat, por si quieres crearla a mano
sql/colegio_schema.sql   tablas de ejemplo del colegio
scripts/seed_colegio.py  crea esas tablas y carga datos de prueba
```

## Requisitos

- Python 3.10 o superior
- Un proyecto de Supabase y una API key de DeepSeek

## Instalación

```powershell
cd C:\Users\Paolo\Desktop\Proyectos\python\rag-be-so
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Configuración

Edita `env/config.json` (está en `.gitignore`; `env/config.example.json` es la plantilla que sí se sube):

| Campo | Qué poner |
|---|---|
| `supabase.db_url` | Connection string de Supabase: *Project Settings → Database → Connection string → URI*. Sirve el pooler (puerto 6543) o la conexión directa (5432). Sustituye `[YOUR-PASSWORD]`. |
| `supabase.chat_table` | Tabla donde se guarda el chat. Se crea sola al arrancar. |
| `deepseek.api_key` | Tu API key de https://platform.deepseek.com |
| `deepseek.model` | `deepseek-chat` (rápido, recomendado) o `deepseek-reasoner` (razona más, más lento). |
| `deepseek.temperature` | 0 a 1. Bajo = SQL más estable. Se ignora con `deepseek-reasoner`. |
| `rag.history_messages` | Cuántos intercambios previos se pasan como contexto. |
| `rag.max_tables_in_context` | Máximo de tablas del diccionario que se envían por pregunta. |
| `rag.max_rows` | Filas máximas que se leen de cada consulta. |
| `rag.statement_timeout_ms` | Tiempo máximo de cada consulta. |

> **Recomendado:** usa en `db_url` un usuario de Postgres con permisos solo de lectura sobre tus tablas
> (más permiso de escritura únicamente en `chat_messages`). La app ya ejecuta las consultas del modelo en
> modo solo lectura, pero un usuario limitado es la protección más sólida.

## Datos de prueba: colegio

El proyecto incluye un ejemplo de colegio en el esquema `test` de Postgres (`sql/colegio_schema.sql`): `grados`, `profesores`,
`estudiantes`, `materias`, `clases`, `matriculas`, `notas` (0 a 20, por bimestre) y `asistencia`. Para
crearlo y llenarlo con datos de prueba en tu Supabase:

```powershell
.\.venv\Scripts\python.exe -m scripts.seed_colegio
```

Se puede repetir: vacía esas tablas (no toca `chat_messages`) y las vuelve a llenar con los mismos datos.

## Diccionario de datos

Crea un archivo `.json` por tabla en `data_dictionary/` (ahora contiene las 8 tablas del colegio; cámbialos
cuando uses tus propias tablas). Formato:

```json
{
  "table": "public.pedidos",
  "description": "Qué representa cada fila.",
  "columns": [
    { "name": "estado", "type": "text", "description": "Estado del pedido.",
      "allowed_values": ["pendiente", "pagado"] }
  ],
  "relationships": ["public.pedidos.cliente_id -> public.clientes.id"],
  "notes": "Reglas de negocio útiles para el modelo.",
  "example_questions": ["¿Cuánto vendimos la semana pasada?"]
}
```

Solo `table`, `description` y `columns` son importantes; el resto ayuda. Un archivo también puede contener
una lista de tablas. Cuanto mejores sean las descripciones, mejores serán las consultas. Tras editar los
archivos, llama a `POST /dictionary/reload` o reinicia el servidor.

## Ejecutar

```powershell
uvicorn app.main:app --reload --port 8000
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
  "sql_query": "select count(*) from public.pedidos where ...",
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

### Otros

- `GET /health` comprueba que el servicio está vivo y cuántas tablas tiene el diccionario.
- `POST /dictionary/reload` recarga los JSON del diccionario.

## Prueba rápida

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/chat -ContentType "application/json" -Body '{"user_id":"demo","prompt":"¿Cuántos clientes hay?"}'
```

```powershell
Invoke-RestMethod "http://localhost:8000/history?user_id=demo"
```
