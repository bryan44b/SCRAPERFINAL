# -*- coding: utf-8 -*-
"""
Une salidas/ado_bloque_1.db .. salidas/ado_bloque_8.db en una sola base SQLite
y exporta un CSV limpio de corridas reales de las 4 marcas (ADO, ADO GL, ADO PLATINO, AU).
"""
import csv
import glob
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SALIDAS_DIR = os.path.join(BASE_DIR, "salidas")
OUT_DB = os.path.join(SALIDAS_DIR, "ado_completo_77dias.db")
OUT_CSV = os.path.join(SALIDAS_DIR, "corridas_reales_4marcas.csv")


def main():
    db_files = sorted(glob.glob(os.path.join(SALIDAS_DIR, "ado_bloque_*.db")))
    if not db_files:
        print(f"No se encontraron archivos ado_bloque_*.db en {SALIDAS_DIR}")
        return

    if os.path.exists(OUT_DB):
        os.remove(OUT_DB)

    out = sqlite3.connect(OUT_DB)
    cur = out.cursor()
    cur.execute("""
        CREATE TABLE progreso (
            ruta_id       INTEGER NOT NULL,
            fecha_viaje   TEXT NOT NULL,
            status        TEXT NOT NULL,
            trips_found   INTEGER NOT NULL DEFAULT 0,
            last_error    TEXT,
            updated_at    TEXT NOT NULL,
            PRIMARY KEY (ruta_id, fecha_viaje)
        )
    """)
    cur.execute("""
        CREATE TABLE corridas_reales (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            ruta_id             INTEGER NOT NULL,
            origen_terminal_id  INTEGER,
            destino_terminal_id INTEGER,
            origen_terminal     TEXT,
            destino_terminal    TEXT,
            fecha_viaje         TEXT NOT NULL,
            hora_salida         TEXT NOT NULL,
            hora_llegada        TEXT,
            duracion            TEXT,
            marca               TEXT,
            es_4_marcas         INTEGER NOT NULL DEFAULT 0,
            precio_base         REAL,
            precio_promo        REAL,
            scraped_at          TEXT NOT NULL,
            UNIQUE(ruta_id, fecha_viaje, hora_salida, marca, precio_base, precio_promo)
        )
    """)

    for path in db_files:
        src = sqlite3.connect(path)
        p_rows = src.execute("SELECT ruta_id, fecha_viaje, status, trips_found, last_error, updated_at FROM progreso").fetchall()
        c_rows = src.execute("""
            SELECT ruta_id, origen_terminal_id, destino_terminal_id, origen_terminal, destino_terminal,
                   fecha_viaje, hora_salida, hora_llegada, duracion, marca, es_4_marcas,
                   precio_base, precio_promo, scraped_at
            FROM corridas_reales
        """).fetchall()
        src.close()

        cur.executemany("INSERT OR REPLACE INTO progreso VALUES (?,?,?,?,?,?)", p_rows)
        cur.executemany("""
            INSERT OR IGNORE INTO corridas_reales (
                ruta_id, origen_terminal_id, destino_terminal_id, origen_terminal, destino_terminal,
                fecha_viaje, hora_salida, hora_llegada, duracion, marca, es_4_marcas,
                precio_base, precio_promo, scraped_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, c_rows)
        out.commit()
        print(f"Cargado {os.path.basename(path)}: {len(p_rows):,} estados, {len(c_rows):,} corridas")

    total_all = cur.execute("SELECT COUNT(*) FROM corridas_reales").fetchone()[0]
    total_4 = cur.execute("SELECT COUNT(*) FROM corridas_reales WHERE es_4_marcas=1").fetchone()[0]
    fechas_cnt = cur.execute("SELECT COUNT(DISTINCT fecha_viaje) FROM corridas_reales WHERE es_4_marcas=1").fetchone()[0]
    rutas_cnt = cur.execute("SELECT COUNT(DISTINCT ruta_id) FROM corridas_reales WHERE es_4_marcas=1").fetchone()[0]

    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow([
            "ruta_id", "origen_terminal_id", "destino_terminal_id",
            "origen_terminal", "destino_terminal", "fecha_viaje",
            "hora_salida", "hora_llegada", "duracion", "marca",
            "precio_base", "precio_promo",
        ])
        for row in cur.execute("""
            SELECT ruta_id, origen_terminal_id, destino_terminal_id,
                   origen_terminal, destino_terminal, fecha_viaje,
                   hora_salida, hora_llegada, duracion, marca,
                   precio_base, precio_promo
            FROM corridas_reales
            WHERE es_4_marcas = 1
            ORDER BY fecha_viaje, hora_salida, ruta_id
        """):
            w.writerow(row)

    out.close()
    print("\n=== UNIÓN COMPLETA ===")
    print(f"Total corridas extraídas: {total_all:,}")
    print(f"Total 4 marcas (ADO/GL/Platino/AU): {total_4:,} en {rutas_cnt:,} rutas y {fechas_cnt} días")
    print(f"SQLite unido: {OUT_DB}")
    print(f"CSV 4 marcas: {OUT_CSV}")


if __name__ == "__main__":
    main()
