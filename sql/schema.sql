-- Tabla donde se guarda cada pregunta/respuesta del chat.
-- La app la crea automáticamente al arrancar; este archivo es por si prefieres
-- crearla a mano desde el SQL Editor de Supabase.
create table if not exists public.chat_messages (
    id          bigserial primary key,
    user_id     text        not null,
    question    text        not null,
    answer      text        not null,
    sql_query   text,
    created_at  timestamptz not null default now()
);

create index if not exists chat_messages_user_id_id_idx
    on public.chat_messages (user_id, id desc);
