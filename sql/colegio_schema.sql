-- Esquema de ejemplo: colegio (primaria y secundaria).
-- Escala de notas vigesimal (0 a 20, aprobado desde 11). Año escolar por bimestres.

create schema if not exists test;

create table if not exists test.grados (
    id          smallserial primary key,
    nivel       text     not null check (nivel in ('Primaria', 'Secundaria')),
    numero      smallint not null check (numero between 1 and 6),
    seccion     text     not null default 'A',
    nombre      text     not null,              -- ej. '3° Secundaria A'
    aula        text,
    tutor_id    integer,                         -- FK a profesores (se agrega abajo)
    unique (nivel, numero, seccion)
);

create table if not exists test.profesores (
    id                  serial primary key,
    nombres             text not null,
    apellidos           text not null,
    dni                 char(8) unique not null,
    email               text unique not null,
    telefono            text,
    especialidad        text not null,
    fecha_contratacion  date not null,
    activo              boolean not null default true
);

do $$ begin
    alter table test.grados
        add constraint grados_tutor_fk foreign key (tutor_id) references test.profesores(id);
exception when duplicate_object then null; end $$;

create table if not exists test.estudiantes (
    id                serial primary key,
    nombres           text not null,
    apellidos         text not null,
    dni               char(8) unique not null,
    fecha_nacimiento  date not null,
    genero            char(1) not null check (genero in ('M', 'F')),
    distrito          text,
    nombre_apoderado  text,
    telefono_apoderado text,
    fecha_ingreso     date not null,
    activo            boolean not null default true
);

create table if not exists test.materias (
    id      smallserial primary key,
    nombre  text unique not null,
    area    text not null
);

-- Qué profesor dicta qué materia en qué grado y año.
create table if not exists test.clases (
    id               serial primary key,
    grado_id         smallint not null references test.grados(id),
    materia_id       smallint not null references test.materias(id),
    profesor_id      integer  not null references test.profesores(id),
    anio_escolar     smallint not null,
    horas_semanales  smallint not null,
    unique (grado_id, materia_id, anio_escolar)
);

create table if not exists test.matriculas (
    id               serial primary key,
    estudiante_id    integer  not null references test.estudiantes(id),
    grado_id         smallint not null references test.grados(id),
    anio_escolar     smallint not null,
    fecha_matricula  date not null,
    estado           text not null check (estado in ('activa', 'retirado', 'trasladado')),
    pension_mensual  numeric(8,2) not null,
    unique (estudiante_id, anio_escolar)
);

create table if not exists test.notas (
    id              bigserial primary key,
    matricula_id    integer  not null references test.matriculas(id),
    clase_id        integer  not null references test.clases(id),
    bimestre        smallint not null check (bimestre between 1 and 4),
    nota            numeric(4,2) not null check (nota between 0 and 20),
    fecha_registro  date not null,
    unique (matricula_id, clase_id, bimestre)
);

create table if not exists test.asistencia (
    id            bigserial primary key,
    matricula_id  integer not null references test.matriculas(id),
    fecha         date not null,
    estado        text not null check (estado in ('presente', 'tardanza', 'falta', 'falta_justificada')),
    unique (matricula_id, fecha)
);

create index if not exists notas_clase_idx       on test.notas (clase_id, bimestre);
create index if not exists asistencia_fecha_idx  on test.asistencia (fecha);
create index if not exists matriculas_grado_idx  on test.matriculas (grado_id, anio_escolar);
