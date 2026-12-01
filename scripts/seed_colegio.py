r"""Crea las tablas del colegio (esquema test) en Supabase y las llena con datos de prueba.

Uso (desde la raíz del proyecto):
    .\.venv\Scripts\python.exe -m scripts.seed_colegio

Es repetible: vacía las tablas del colegio (no toca chat_messages) y las vuelve a llenar.
Los datos son aleatorios pero deterministas (semilla fija).
"""
import asyncio
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import asyncpg

from app.config import ROOT_DIR, get_settings

ANIO = 2026
rng = random.Random(2026)

NOMBRES_M = ["Mateo", "Santiago", "Sebastián", "Diego", "Thiago", "Lucas", "Gabriel", "Adrián", "Daniel", "Joaquín",
             "Nicolás", "Alejandro", "Samuel", "Leonardo", "Rodrigo", "Emiliano", "Martín", "Andrés", "Fabián", "Bruno",
             "Gael", "Iker", "Tomás", "Benjamín", "Ignacio", "Julián", "Matías", "Renato", "Valentino", "Franco"]
NOMBRES_F = ["Valentina", "Camila", "Sofía", "Isabella", "Lucía", "Mariana", "Valeria", "Gabriela", "Daniela", "Ximena",
             "Fernanda", "Renata", "Antonella", "Luciana", "Victoria", "Martina", "Emilia", "Catalina", "Paula", "Romina",
             "Alessandra", "Micaela", "Abril", "Julieta", "Natalia", "Andrea", "Ariana", "Zoe", "Elena", "Carla"]
APELLIDOS = ["García", "Rodríguez", "Quispe", "Flores", "Sánchez", "Ramírez", "Torres", "Mendoza", "Rojas", "Vargas",
             "Castillo", "Chávez", "Gutiérrez", "Díaz", "Morales", "Huamán", "Espinoza", "Salazar", "Ríos", "Herrera",
             "Paredes", "Cáceres", "Medina", "Reyes", "Aguilar", "Delgado", "Romero", "Vega", "Cruz", "Navarro",
             "Ortiz", "Silva", "Campos", "Fernández", "López", "Ramos", "Benítez", "Palacios", "Zapata", "Cordero"]
DISTRITOS = ["Miraflores", "Santiago de Surco", "San Borja", "La Molina", "Jesús María", "Lince", "Pueblo Libre",
             "San Miguel", "Magdalena", "Surquillo"]

MATERIAS = [
    ("Matemática", "Ciencias"), ("Comunicación", "Letras"), ("Inglés", "Idiomas"),
    ("Ciencia y Tecnología", "Ciencias"), ("Ciencias Sociales", "Letras"), ("Arte y Cultura", "Artes"),
    ("Educación Física", "Deporte"), ("Educación Religiosa", "Formación"),
]
HORAS = {"Matemática": 6, "Comunicación": 5, "Inglés": 4, "Ciencia y Tecnología": 4, "Ciencias Sociales": 3,
         "Arte y Cultura": 2, "Educación Física": 2, "Educación Religiosa": 1}
# Dificultad relativa por materia (se suma a la habilidad del alumno).
DIFICULTAD = {"Matemática": -1.2, "Comunicación": -0.3, "Inglés": -0.6, "Ciencia y Tecnología": -0.8,
              "Ciencias Sociales": 0.0, "Arte y Cultura": 1.2, "Educación Física": 1.5, "Educación Religiosa": 1.0}
# Profesores por especialidad (los de primaria polidocentes se modelan como 'Matemática'/'Comunicación' extra).
PROFES_POR_MATERIA = {"Matemática": 3, "Comunicación": 3, "Inglés": 2, "Ciencia y Tecnología": 2,
                      "Ciencias Sociales": 2, "Arte y Cultura": 1, "Educación Física": 2, "Educación Religiosa": 1}
# Fecha de cierre de cada bimestre ya cerrado (el 4.º termina en diciembre: aún sin notas).
CIERRE_BIMESTRE = {1: date(2026, 5, 8), 2: date(2026, 7, 17), 3: date(2026, 10, 2)}
ALUMNOS_POR_GRADO = 25


def persona(genero: str) -> tuple[str, str]:
    pool = NOMBRES_M if genero == "M" else NOMBRES_F
    nombres = rng.choice(pool) if rng.random() < 0.6 else " ".join(rng.sample(pool, 2))
    return nombres, f"{rng.choice(APELLIDOS)} {rng.choice(APELLIDOS)}"


def dni(usados: set) -> str:
    while True:
        d = str(rng.randint(10_000_000, 99_999_999))
        if d not in usados:
            usados.add(d)
            return d


def telefono() -> str:
    return "9" + "".join(str(rng.randint(0, 9)) for _ in range(8))


def sin_tildes(s: str) -> str:
    return s.translate(str.maketrans("áéíóúñÁÉÍÓÚÑ", "aeiounAEIOUN")).lower()


def dias_habiles(desde: date, hasta: date) -> list[date]:
    feriados = {date(2026, 10, 8), date(2026, 11, 1)}
    out, d = [], desde
    while d <= hasta:
        if d.weekday() < 5 and d not in feriados:
            out.append(d)
        d += timedelta(days=1)
    return out


async def main() -> None:
    conn = await asyncpg.connect(get_settings().supabase.db_url, statement_cache_size=0)
    try:
        await conn.execute((ROOT_DIR / "sql" / "colegio_schema.sql").read_text(encoding="utf-8"))
        await conn.execute(
            "truncate test.asistencia, test.notas, test.matriculas, test.clases, test.materias, "
            "test.estudiantes, test.grados, test.profesores restart identity cascade"
        )
        dnis: set[str] = set()

        # Profesores
        profesores = []
        for materia, n in PROFES_POR_MATERIA.items():
            for _ in range(n):
                g = rng.choice("MF")
                nom, ape = persona(g)
                email = f"{sin_tildes(nom.split()[0])}.{sin_tildes(ape.split()[0])}{rng.randint(1, 99)}@colegio.edu.pe"
                profesores.append((nom, ape, dni(dnis), email, telefono(), materia,
                                   date(rng.randint(2008, 2025), rng.randint(1, 12), rng.randint(1, 28)), True))
        profesores[0] = profesores[0][:-1] + (False,)  # un profesor de Matemática inactivo
        prof_ids = await conn.fetch(
            "insert into test.profesores (nombres, apellidos, dni, email, telefono, especialidad, "
            "fecha_contratacion, activo) select * from unnest($1::text[], $2::text[], $3::char(8)[], $4::text[], "
            "$5::text[], $6::text[], $7::date[], $8::boolean[]) returning id, especialidad, activo",
            *map(list, zip(*profesores)),
        )
        por_materia: dict[str, list[int]] = {}
        for r in prof_ids:
            if r["activo"]:
                por_materia.setdefault(r["especialidad"], []).append(r["id"])

        # Materias
        mat_rows = await conn.fetch(
            "insert into test.materias (nombre, area) select * from unnest($1::text[], $2::text[]) returning id, nombre",
            [m for m, _ in MATERIAS], [a for _, a in MATERIAS],
        )
        materia_id = {r["nombre"]: r["id"] for r in mat_rows}

        # Grados (6 de primaria + 5 de secundaria, sección A) con tutor
        grados = [("Primaria", n) for n in range(1, 7)] + [("Secundaria", n) for n in range(1, 6)]
        activos = [r["id"] for r in prof_ids if r["activo"]]
        tutores = rng.sample(activos, len(grados))
        grado_rows = []
        for i, ((nivel, num), tutor) in enumerate(zip(grados, tutores)):
            gid = await conn.fetchval(
                "insert into test.grados (nivel, numero, seccion, nombre, aula, tutor_id) "
                "values ($1, $2, 'A', $3, $4, $5) returning id",
                nivel, num, f"{num}° {nivel} A", f"{'P' if nivel == 'Primaria' else 'S'}-{100 + i + 1}", tutor,
            )
            grado_rows.append((gid, nivel, num, i))

        # Clases: cada grado lleva las 8 materias
        clases = []  # (grado_id, materia, clase_id)
        rr = {m: 0 for m in por_materia}
        for gid, *_ in grado_rows:
            for materia, _area in MATERIAS:
                profs = por_materia[materia]
                pid = profs[rr[materia] % len(profs)]
                rr[materia] += 1
                cid = await conn.fetchval(
                    "insert into test.clases (grado_id, materia_id, profesor_id, anio_escolar, horas_semanales) "
                    "values ($1, $2, $3, $4, $5) returning id",
                    gid, materia_id[materia], pid, ANIO, HORAS[materia],
                )
                clases.append((gid, materia, cid))

        # Estudiantes y matrículas
        notas, asistencia = [], []
        dias = dias_habiles(date(2026, 8, 31), date(2026, 11, 27))
        total_est = 0
        for gid, nivel, num, idx in grado_rows:
            nacimiento_anio = ANIO - 6 - idx  # 1° primaria nace ~2020
            for _ in range(ALUMNOS_POR_GRADO):
                g = rng.choice("MF")
                nom, ape = persona(g)
                apoderado = f"{rng.choice(NOMBRES_M + NOMBRES_F)} {ape.split()[0]}"
                ingreso = date(ANIO - rng.randint(0, idx), 3, 1)
                eid = await conn.fetchval(
                    "insert into test.estudiantes (nombres, apellidos, dni, fecha_nacimiento, genero, distrito, "
                    "nombre_apoderado, telefono_apoderado, fecha_ingreso, activo) "
                    "values ($1,$2,$3,$4,$5,$6,$7,$8,$9,true) returning id",
                    nom, ape, dni(dnis), date(nacimiento_anio, rng.randint(1, 12), rng.randint(1, 28)), g,
                    rng.choice(DISTRITOS), apoderado, telefono(), ingreso,
                )
                estado = "activa"
                fin = None
                if rng.random() < 0.025:
                    estado, fin = rng.choice(["retirado", "trasladado"]), date(2026, rng.randint(8, 10), 15)
                    await conn.execute("update test.estudiantes set activo = false where id = $1", eid)
                pension = 450.0 if nivel == "Primaria" else 520.0
                if rng.random() < 0.15:
                    pension *= 0.9  # descuento por hermanos
                mid = await conn.fetchval(
                    "insert into test.matriculas (estudiante_id, grado_id, anio_escolar, fecha_matricula, estado, "
                    "pension_mensual) values ($1,$2,$3,$4,$5,$6) returning id",
                    eid, gid, ANIO, date(2026, rng.randint(1, 2), rng.randint(5, 28)), estado, Decimal(f"{pension:.2f}"),
                )
                total_est += 1

                habilidad = rng.gauss(14.2, 2.4)
                tendencia = rng.gauss(0, 0.5)  # mejora o empeora por bimestre
                for c_gid, materia, cid in clases:
                    if c_gid != gid:
                        continue
                    for b, cierre in CIERRE_BIMESTRE.items():
                        if fin and cierre > fin:
                            continue
                        n = habilidad + DIFICULTAD[materia] + tendencia * (b - 2) + rng.gauss(0, 1.3)
                        notas.append((mid, cid, b, Decimal(max(0, min(20, round(n)))), cierre))

                p_falta = min(0.25, max(0.0, rng.gauss(0.04, 0.03)))
                for d in dias:
                    if fin and d > fin:
                        break
                    x = rng.random()
                    if x < p_falta:
                        est = "falta_justificada" if rng.random() < 0.4 else "falta"
                    elif x < p_falta + 0.06:
                        est = "tardanza"
                    else:
                        est = "presente"
                    asistencia.append((mid, d, est))

        await conn.copy_records_to_table("notas", schema_name="test", records=notas,
                                         columns=["matricula_id", "clase_id", "bimestre", "nota", "fecha_registro"])
        await conn.copy_records_to_table("asistencia", schema_name="test", records=asistencia,
                                         columns=["matricula_id", "fecha", "estado"])
        print(f"profesores={len(profesores)} grados={len(grado_rows)} materias={len(MATERIAS)} clases={len(clases)} "
              f"estudiantes={total_est} notas={len(notas)} asistencia={len(asistencia)}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
