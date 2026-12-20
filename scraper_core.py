# -*- coding: utf-8 -*-
"""
SCRAPERFINAL — Motor multipestaña día por día para https://www.ado.com.mx
Extrae: ruta_id, origen, destino, fecha_viaje, hora_salida, hora_llegada, duracion,
        marca, es_4_marcas, precio_base y precio_promo (sin asientos libres).
Guarda progreso incremental en SQLite por (ruta_id, fecha_viaje) para pausar y reanudar.
"""
import argparse
import asyncio
import csv
import os
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta
from playwright.async_api import async_playwright, TimeoutError as PWTimeout

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SALIDAS_DIR = os.path.join(BASE_DIR, "salidas")
os.makedirs(SALIDAS_DIR, exist_ok=True)

DEFAULT_START_DATE = "2027-01-05"
DEFAULT_NUM_DAYS = 77  # 2027-01-05 a 2027-03-22
DELAY_SECONDS = 1.0
MAX_WAIT_SECONDS = 28.0

BRAND_ID_MAP = {
    1: "ADO",
    2: "AU",
    4: "ADO PLATINO",
    5: "ADO GL",
    6: "ADO CONECTA / DIAMANTE",
    20: "OCC",
}

# Mapa de nombres de nuestra BD -> slug oficial exacto en ado.com.mx
# Evita que ADO caiga en su fallback silencioso a Ciudad del Carmen (id=1).
SLUG_OVERRIDES = {
    "campeche-alterna-galerias": "alterna-galerias",
    "caseta-vieja-cdmx": "caseta-vieja",
    "chalco-de-diaz-covarrubias": "caseta-vieja",
    "chicontepec": "chicontepec-de-tejeda",
    "coatzacoalcos-ex-caseta": "ex-caseta",
    "emiliano-zapata-intermedio": "emiliano-zapata",
    "emiliano-zapata-tab": "emiliano-zapata",
    "felipe-carrillo-puerto": "carrillo-puerto",
    "frontera-comalapa": "comalapa",
    "huatusco": "huatusco-de-chicuellar",
    "isla": "villa-isla",
    "jose-cardel": "cardel",
    "la-minera-puebla": "la-minera",
    "lerdo-de-tejada": "ciudad-lerdo",
    "restaurante-paraiso-2": "rest-paraiso-2",
    "san-juan-cacahuatepec": "cacahuatepec",
    "san-juan-teposcolula": "teposcolula",
    "san-martin-texmelucan": "san-martin",
    "san-salvador-el-seco": "el-seco",
    "santa-maria-tecomavaca": "tecomavaca",
    "santiago-niltepec": "santiago-jilotepec",
    "santo-domingo-zanatepec": "zanatepec",
    "tapanatepec": "san-pedro-tapanatepec",
    "tekax-de-alvaro-obregon": "tekax",
    "tempoal": "tempoal-de-sanchez",
    "teotitlan-de-flores-magon": "teotitlan-del-camino",
    "tezoatlan-de-segura-y-luna": "tezoatlan-de-segura",
    "tonala": "tonala-ado",
    "xicotepec": "villa-juarez",
}

# Terminales que antes no coincidían con el catálogo oficial de ADO (para limpieza segura única)
AFFECTED_LEGACY_SLUGS = set(SLUG_OVERRIDES.keys()) | {
    "carlos-a-carrillo", "chiapa-de-corzo", "el-carmen-tequexquitla",
    "grajales", "gran-cenote-tulum", "paraiso-intermedio",
    "poza-rica-alterna-petrolera", "quecholac-santa-cruz", "reynosa-alterna",
    "san-felipe-ixtacuixtla", "san-miguel-huejotzingo", "tampico-alto",
    "tecolutilla-comalcalco", "terminal-alterna-las-choapas",
    "villa-tejupam-de-la-union", "xplor",
}


def slugify(text: str) -> str:
    s = text.strip().lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def resolve_slug(terminal_name: str) -> str:
    raw = slugify(terminal_name)
    return SLUG_OVERRIDES.get(raw, raw)


def terminal_matches(expected_slug: str, api_desc: str) -> bool:
    """Valida estrictamente que la terminal devuelta por la API de ADO corresponda a la solicitada."""
    if not api_desc or not expected_slug:
        return False
    actual = slugify(api_desc)
    if not actual:
        return False
    if actual == expected_slug:
        return True

    # Calificadores que distinguen terminales distintas dentro de la misma ciudad
    qualifiers = {
        "norte", "sur", "tapo", "poniente", "t1", "t2", "periferico", "centro",
        "alterna", "turistica", "intermedio", "aeropuerto", "aicm", "caucel",
        "galerias", "petrolera", "juarez", "historico", "unica", "caseta", "capu",
    }
    exp_parts = set(expected_slug.split("-"))
    act_parts = set(actual.split("-"))
    exp_q = exp_parts & qualifiers
    act_q = act_parts & qualifiers
    # Si ambas tienen calificadores y no coinciden (ej. mexico-tapo vs central-mexico-norte), rechazar
    if exp_q and act_q and not (exp_q & act_q):
        return False
    # Si una pide un calificador específico de otra terminal (ej. merida-periferico vs merida), rechazar
    if (exp_q ^ act_q) and (exp_q & {"norte", "sur", "tapo", "t1", "t2", "periferico", "alterna", "turistica", "aeropuerto", "aicm", "caucel"}):
        return False

    if expected_slug in actual or actual in expected_slug:
        return True

    stop = {
        "terminal", "central", "ciudad", "de", "del", "la", "las", "los",
        "san", "santa", "alterna", "ado", "mexico", "cdmx",
    }
    exp_toks = {t for t in exp_parts if len(t) >= 3 and t not in stop}
    act_toks = {t for t in act_parts if len(t) >= 3 and t not in stop}
    if not exp_toks or not act_toks:
        return actual == expected_slug
    return len(exp_toks & act_toks) >= 1


def fecha_matches(dmy_target: str, corrida_obj: dict) -> bool:
    """Valida que la corrida devuelta por la API corresponda exactamente a la fecha solicitada (DD/MM/YYYY)."""
    sal = str(corrida_obj.get("fecHorSal") or "").strip()
    fcor = str(corrida_obj.get("fechaCorrida") or "").strip()
    if sal:
        return sal.startswith(dmy_target) or (dmy_target in sal)
    if fcor:
        return fcor.startswith(dmy_target) or (dmy_target in fcor)
    return False


def format_fecha_ado(fecha_viaje: str) -> tuple[str, str]:
    dt = datetime.strptime(fecha_viaje, "%Y-%m-%d")
    dmy = dt.strftime("%d/%m/%Y")
    return dmy, f"{dmy}%2000:00:00"


def build_date_list(desde: str, hasta: str | None, dias: int) -> list[str]:
    d0 = date.fromisoformat(desde)
    if hasta:
        d1 = date.fromisoformat(hasta)
        if d1 < d0:
            raise ValueError("--hasta no puede ser menor que --desde")
        total = (d1 - d0).days + 1
    else:
        total = max(1, int(dias))
    return [(d0 + timedelta(days=i)).isoformat() for i in range(total)]


def init_db(db_path: str, csv_path: str) -> tuple[sqlite3.Connection, list[dict]]:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS rutas (
            ruta_id             INTEGER PRIMARY KEY,
            nombre_ruta         TEXT NOT NULL,
            origen_terminal_id  INTEGER,
            origen_terminal     TEXT NOT NULL,
            origen_ciudad       TEXT,
            origen_estado       TEXT,
            destino_terminal_id INTEGER,
            destino_terminal    TEXT NOT NULL,
            destino_ciudad      TEXT,
            destino_estado      TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS progreso (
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
        CREATE TABLE IF NOT EXISTS corridas_reales (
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
    cur.execute("CREATE INDEX IF NOT EXISTS idx_corridas_fecha ON corridas_reales(fecha_viaje);")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_corridas_ruta ON corridas_reales(ruta_id);")
    cur.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    cur.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('csv_origen', ?)", (os.path.basename(csv_path),))

    rutas = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            r = {
                "ruta_id": int(row["ruta_id"]),
                "nombre_ruta": row["nombre_ruta"],
                "origen_terminal_id": int(row["origen_terminal_id"]),
                "origen_terminal": row["origen_terminal"],
                "origen_ciudad": row["origen_ciudad"],
                "origen_estado": row["origen_estado"],
                "destino_terminal_id": int(row["destino_terminal_id"]),
                "destino_terminal": row["destino_terminal"],
                "destino_ciudad": row["destino_ciudad"],
                "destino_estado": row["destino_estado"],
            }
            rutas.append(r)
            cur.execute("""
                INSERT OR IGNORE INTO rutas (
                    ruta_id, nombre_ruta, origen_terminal_id, origen_terminal,
                    origen_ciudad, origen_estado, destino_terminal_id,
                    destino_terminal, destino_ciudad, destino_estado
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r["ruta_id"], r["nombre_ruta"], r["origen_terminal_id"], r["origen_terminal"],
                r["origen_ciudad"], r["origen_estado"], r["destino_terminal_id"],
                r["destino_terminal"], r["destino_ciudad"], r["destino_estado"],
            ))
    conn.commit()

    # Limpieza única y segura: si ya había progreso previo con slugs rotos,
    # borra SOLO esas rutas afectadas para volver a scrapearlas bien sin perder el resto.
    fix_flag = cur.execute("SELECT value FROM meta WHERE key='slug_fix_v2'").fetchone()
    if not fix_flag:
        prev_prog = cur.execute("SELECT COUNT(*) FROM progreso").fetchone()[0]
        if prev_prog > 0:
            affected_rids = [
                r["ruta_id"]
                for r in rutas
                if slugify(r["origen_terminal"]) in AFFECTED_LEGACY_SLUGS
                or slugify(r["destino_terminal"]) in AFFECTED_LEGACY_SLUGS
            ]
            if affected_rids:
                placeholders = ",".join("?" for _ in affected_rids)
                cur.execute(f"DELETE FROM corridas_reales WHERE ruta_id IN ({placeholders})", affected_rids)
                del_c = cur.rowcount
                cur.execute(f"DELETE FROM progreso WHERE ruta_id IN ({placeholders})", affected_rids)
                del_p = cur.rowcount
                if del_p > 0 or del_c > 0:
                    print(
                        f"[Ajuste slugs v2] Se limpiaron {del_p} registros de progreso ({del_c} corridas) "
                        f"solo de rutas con slug corregido; el resto de tu avance ({prev_prog - del_p}) sigue intacto.",
                        flush=True,
                    )
        cur.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('slug_fix_v2', '1')")
        conn.commit()

    return conn, rutas


def normalizar_marca(raw: str, id_marca=None) -> tuple[str, int]:
    if id_marca is not None:
        try:
            im = int(id_marca)
            if im == 1:
                return "ADO", 1
            if im == 2:
                return "AU", 1
            if im == 4:
                return "ADO PLATINO", 1
            if im == 5:
                return "ADO GL", 1
            return BRAND_ID_MAP.get(im, f"MARCA_{im}"), 0
        except (TypeError, ValueError):
            pass

    t = (raw or "").upper().strip()
    if "PLATINO" in t:
        return "ADO PLATINO", 1
    if "ADO GL" in t or "EJECUTIVO" in t:
        return "ADO GL", 1
    if t == "AU" or "AUTOBUSES UNIDOS" in t or re.search(r"\bAU\b", t):
        return "AU", 1
    if "AEROPUERTO" in t:
        return "ADO AEROPUERTO", 0
    if "CONECTA" in t:
        return "ADO CONECTA", 0
    if "ADO" in t:
        return "ADO", 1
    return (raw.strip() if raw else "SIN_MARCA"), 0


def parse_price(txt: str):
    if not txt:
        return None
    m = re.search(r"\$\s*([\d,]+(?:\.\d{1,2})?)", txt)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    return val if val > 0 else None


def parse_api_corridas(corridas_list: list) -> list[dict]:
    trips = []
    for c in corridas_list:
        if not isinstance(c, dict):
            continue
        sal_raw = str(c.get("fecHorSal") or c.get("horaCorrida") or "").strip()
        lleg_raw = str(c.get("fecHorLlegada") or "").strip()
        m_sal = re.search(r"\b(\d{2}:\d{2})\b", sal_raw)
        m_lleg = re.search(r"\b(\d{2}:\d{2})\b", lleg_raw)
        if not m_sal:
            continue
        hora_salida = m_sal.group(1)
        hora_llegada = m_lleg.group(1) if m_lleg else ""
        duracion = str(c.get("duracion") or "").strip()

        marca, es_4 = normalizar_marca(str(c.get("marca") or ""), c.get("idMarca"))

        precio_base = None
        precio_promo = None
        precios = c.get("precio")
        if isinstance(precios, list) and precios and isinstance(precios[0], dict):
            p0 = precios[0]
            for k in ("tarifaNormal", "tarifaBase", "precioNormal", "precio", "tarifa"):
                if p0.get(k) not in (None, "", 0, "0"):
                    try:
                        precio_base = float(p0[k])
                        break
                    except (TypeError, ValueError):
                        pass
            for k in ("tarifa", "precio", "tarifaPromo", "tarifaDescuento"):
                if p0.get(k) not in (None, "", 0, "0"):
                    try:
                        precio_promo = float(p0[k])
                        break
                    except (TypeError, ValueError):
                        pass
            if precio_base is None:
                precio_base = precio_promo
            if precio_promo is None:
                precio_promo = precio_base
            if precio_base is not None and precio_promo is not None and precio_promo > precio_base:
                precio_base, precio_promo = precio_promo, precio_base

        if precio_base is None:
            continue
        trips.append({
            "hora_salida": hora_salida,
            "hora_llegada": hora_llegada,
            "duracion": duracion,
            "marca": marca,
            "es_4_marcas": es_4,
            "precio_base": precio_base,
            "precio_promo": precio_promo,
        })
    return trips


async def extract_trips_from_dom(page) -> list[dict]:
    """Respaldo desde el DOM visible si la respuesta JSON no se capturó."""
    try:
        raw_cards = await page.evaluate("""() => {
            const results = [];
            const candidates = Array.from(document.querySelectorAll('article, [class*="trip"], [class*="corrida"], [class*="card"], [class*="result"], li, div'));
            const seen = new Set();
            for (const el of candidates) {
                const txt = (el.innerText || '').trim();
                if (txt.length < 20 || txt.length > 900) continue;
                const times = txt.match(/\\b\\d{2}:\\d{2}\\b/g);
                const prices = txt.match(/\\$\\s*[\\d,]+(?:\\.\\d{1,2})?/g);
                if (!times || times.length < 2 || !prices || prices.length < 1) continue;
                if (times.length > 4) continue;
                const key = times.slice(0, 2).join('|') + '|' + prices.join('|');
                if (seen.has(key)) continue;
                seen.add(key);

                let brand = '';
                for (const im of el.querySelectorAll('img')) {
                    const alt = (im.getAttribute('alt') || '') + ' ' + (im.getAttribute('src') || '');
                    if (/platino|gl|au|ado|occ|estrella|diamante|colon|texcoco/i.test(alt)) {
                        brand = alt;
                        break;
                    }
                }
                const durMatch = txt.match(/(\\d{1,2}\\s*h\\s*\\d{0,2}\\s*m|\\d{1,2}:\\d{2}\\s*h)/i);
                results.push({
                    hora_salida: times[0],
                    hora_llegada: times[1],
                    duracion: durMatch ? durMatch[0] : '',
                    prices: prices,
                    brand_raw: brand,
                    snippet: txt.slice(0, 240)
                });
            }
            return results;
        }""")
    except Exception:
        return []

    trips = []
    for c in raw_cards:
        p_vals = [parse_price(p) for p in c["prices"]]
        p_vals = [v for v in p_vals if v is not None]
        if not p_vals:
            continue
        precio_base = max(p_vals)
        precio_promo = min(p_vals) if len(p_vals) > 1 else precio_base
        marca, es_4 = normalizar_marca(c["brand_raw"] or c["snippet"])
        trips.append({
            "hora_salida": c["hora_salida"],
            "hora_llegada": c["hora_llegada"],
            "duracion": c["duracion"],
            "marca": marca,
            "es_4_marcas": es_4,
            "precio_base": precio_base,
            "precio_promo": precio_promo,
        })
    return trips


async def check_captcha_or_block(page) -> bool:
    try:
        txt = (await page.content() or "").lower()
    except Exception:
        return False
    signals = ["captcha", "verify you are human", "cf-turnstile", "access denied"]
    return any(s in txt for s in signals)


async def launch_browser_with_fallback(p, headless: bool):
    last_err = None
    for ch in (None, "msedge", "chrome"):
        try:
            if ch is None:
                return await p.chromium.launch(headless=headless)
            print(f"[Aviso] Chromium falló, intentando con navegador del sistema ({ch})...")
            return await p.chromium.launch(channel=ch, headless=headless)
        except Exception as ex:
            last_err = ex
    raise last_err


async def scrape_route_day(page, route: dict, fecha_viaje: str) -> tuple[str, list[dict], str | None]:
    """Devuelve (status, trips, error_msg). status en {'done', 'no_trips', 'error', 'captcha'}."""
    dmy_target, fecha_param = format_fecha_ado(fecha_viaje)
    orig_slug = resolve_slug(route["origen_terminal"])
    dest_slug = resolve_slug(route["destino_terminal"])
    url = (
        f"https://www.ado.com.mx/viajes/"
        f"terminal-{orig_slug}-a-terminal-{dest_slug}/"
        f"?fechaIda={fecha_param}"
    )

    api_state = {"received": False, "corridas": [], "rate_limited": False, "accept": False}

    async def handle_resp(resp):
        if not api_state["accept"]:
            return
        if "alt/corridas" in resp.url and "filtros" not in resp.url and "mobilityado.com" in resp.url:
            if resp.status == 200:
                try:
                    data = await resp.json()
                    corr = (((data or {}).get("contenido") or {}).get("salida") or {}).get("corridas")
                    if isinstance(corr, list):
                        api_state["corridas"] = corr
                    api_state["received"] = True
                except Exception:
                    api_state["received"] = True
            elif resp.status in (204, 404):
                api_state["received"] = True
            elif resp.status in (429, 500, 502, 503, 504):
                api_state["rate_limited"] = True
                api_state["received"] = True

    def on_response(resp):
        asyncio.create_task(handle_resp(resp))

    page.on("response", on_response)
    try:
        api_state["accept"] = True
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        t0 = time.monotonic()
        saw_no_trips_dom = False
        while not api_state["received"] and (time.monotonic() - t0) < MAX_WAIT_SECONDS:
            await asyncio.sleep(0.4)
            # Corte rápido si el DOM ya muestra "sin corridas" / "no encontramos"
            if (time.monotonic() - t0) >= 3.0:
                try:
                    done_dom = await page.evaluate("""() => {
                        const t = (document.body && document.body.innerText) ? document.body.innerText : '';
                        return /no tiene disponibilidad|sin corridas|no encontramos|no hay corridas/i.test(t);
                    }""")
                    if done_dom:
                        saw_no_trips_dom = True
                        break
                except Exception:
                    pass

        if api_state["received"]:
            await asyncio.sleep(0.2)

        if await check_captcha_or_block(page):
            return "captcha", [], "captcha"

        if api_state["rate_limited"]:
            await asyncio.sleep(20.0)
            return "error", [], "rate_limit_429_503"

        if not api_state["received"]:
            if saw_no_trips_dom:
                return "no_trips", [], None
            return "error", [], "timeout_api"

        # Validación estricta: origen, destino Y fecha exacta (sin respaldo por DOM)
        if api_state["corridas"]:
            date_matched = [
                c for c in api_state["corridas"]
                if isinstance(c, dict) and fecha_matches(dmy_target, c)
            ]
            if not date_matched:
                # La API devolvió corridas de OTRA fecha (respaldo silencioso de ADO): NO guardar
                return "error", [], "fecha_distinta"

            valid_corr = [
                c for c in date_matched
                if terminal_matches(orig_slug, str(c.get("descOrigenTerminal") or ""))
                and terminal_matches(dest_slug, str(c.get("descDestinoTerminal") or ""))
            ]
            if valid_corr:
                trips = parse_api_corridas(valid_corr)
                if trips:
                    return "done", trips, None

        return "no_trips", [], None

    except PWTimeout:
        return "error", [], "timeout"
    except Exception as ex:
        return "error", [], str(ex)[:200]
    finally:
        try:
            page.remove_listener("response", on_response)
        except Exception:
            pass


async def run_block_async(
    block_num: int,
    fechas: list[str],
    workers: int = 2,
    headless: bool = False,
    limit: int = 0,
):
    csv_path = os.path.join(BASE_DIR, "bloques", f"bloque_{block_num}.csv")
    db_path = os.path.join(SALIDAS_DIR, f"ado_bloque_{block_num}.db")
    if not os.path.exists(csv_path):
        print(f"ERROR: No existe {csv_path}")
        sys.exit(1)

    conn, rutas = init_db(db_path, csv_path)
    cur = conn.cursor()

    print(
        f"=== BLOQUE {block_num} | {len(rutas)} rutas | {len(fechas)} días "
        f"({fechas[0]} -> {fechas[-1]}) | {workers} pestaña(s) ===",
        flush=True,
    )

    stop_event = asyncio.Event()
    db_lock = asyncio.Lock()

    async with async_playwright() as p:
        browser = await launch_browser_with_fallback(p, headless=headless)
        contexts = [
            await browser.new_context(locale="es-MX", viewport={"width": 1280, "height": 800})
            for _ in range(workers)
        ]
        pages = [await ctx.new_page() for ctx in contexts]

        for day_idx, fecha_viaje in enumerate(fechas, start=1):
            if stop_event.is_set():
                break

            done_set = {
                row[0]
                for row in cur.execute(
                    "SELECT ruta_id FROM progreso WHERE fecha_viaje=? AND status IN ('done', 'no_trips')",
                    (fecha_viaje,),
                ).fetchall()
            }
            pending = [r for r in rutas if r["ruta_id"] not in done_set]
            if limit > 0:
                pending = pending[:limit]

            print(
                f"\n--- DÍA {day_idx}/{len(fechas)}: {fecha_viaje} | "
                f"Completadas: {len(done_set)}/{len(rutas)} | Pendientes: {len(pending)} ---",
                flush=True,
            )
            if not pending:
                continue

            q: asyncio.Queue = asyncio.Queue()
            for r in pending:
                q.put_nowait(r)

            day_counter = {"done": 0, "trips": 0, "total": len(pending)}

            async def worker_loop(w_id: int, page):
                if w_id > 1:
                    await asyncio.sleep(1.5 * (w_id - 1))
                while not stop_event.is_set():
                    try:
                        route = q.get_nowait()
                    except asyncio.QueueEmpty:
                        break

                    status, trips, err = await scrape_route_day(page, route, fecha_viaje)
                    now_iso = datetime.now().isoformat(timespec="seconds")

                    if status == "captcha":
                        stop_event.set()
                        print(
                            f"\n[DETENIDO] Se detectó CAPTCHA o bloqueo en pestaña {w_id} "
                            f"(ruta_id={route['ruta_id']}, fecha={fecha_viaje}).\n"
                            "Espera unos minutos y vuelve a ejecutar el script; reanudará donde se quedó.",
                            flush=True,
                        )
                        q.task_done()
                        break

                    async with db_lock:
                        inserted = 0
                        for t in trips:
                            cur.execute("""
                                INSERT OR IGNORE INTO corridas_reales (
                                    ruta_id, origen_terminal_id, destino_terminal_id,
                                    origen_terminal, destino_terminal, fecha_viaje,
                                    hora_salida, hora_llegada, duracion, marca, es_4_marcas,
                                    precio_base, precio_promo, scraped_at
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """, (
                                route["ruta_id"], route["origen_terminal_id"], route["destino_terminal_id"],
                                route["origen_terminal"], route["destino_terminal"], fecha_viaje,
                                t["hora_salida"], t["hora_llegada"], t["duracion"],
                                t["marca"], t["es_4_marcas"], t["precio_base"], t["precio_promo"], now_iso,
                            ))
                            inserted += cur.rowcount

                        cur.execute("""
                            INSERT OR REPLACE INTO progreso (ruta_id, fecha_viaje, status, trips_found, last_error, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                        """, (route["ruta_id"], fecha_viaje, status, len(trips), err, now_iso))
                        conn.commit()

                        day_counter["done"] += 1
                        day_counter["trips"] += len(trips)
                        n_done = day_counter["done"]
                        n_tot = day_counter["total"]

                    if status == "error":
                        print(
                            f"[P{w_id} | {n_done}/{n_tot}] ruta_id={route['ruta_id']} -> ERROR: {err}",
                            flush=True,
                        )
                    else:
                        sample = (
                            f" (ej. {trips[0]['hora_salida']} {trips[0]['marca']} ${trips[0]['precio_base']:.0f})"
                            if trips
                            else ""
                        )
                        print(
                            f"[P{w_id} | {n_done}/{n_tot}] {fecha_viaje} ruta_id={route['ruta_id']} "
                            f"({route['origen_terminal']} -> {route['destino_terminal']}) -> "
                            f"{len(trips)} corridas ({inserted} nuevas){sample}",
                            flush=True,
                        )

                    q.task_done()
                    await asyncio.sleep(DELAY_SECONDS)

            tasks = [asyncio.create_task(worker_loop(i + 1, pages[i])) for i in range(workers)]
            await asyncio.gather(*tasks)

        await browser.close()

    conn.close()
    print(f"\nBase guardada en: {db_path}", flush=True)


def ask_workers_interactive() -> int:
    if not sys.stdin.isatty():
        return 2
    try:
        raw = input("¿Cuántas pestañas quieres usar en paralelo? (1=lenta, 2=recomendado, 3=rápida) [Enter = 2]: ").strip()
        if not raw:
            return 2
        val = int(raw)
        if val < 1:
            return 1
        if val > 6:
            print("Máximo recomendado: 6 pestañas. Usando 6.")
            return 6
        return val
    except (ValueError, EOFError):
        return 2


def cli_main(default_block: int):
    ap = argparse.ArgumentParser(description=f"SCRAPERFINAL ADO — Bloque {default_block} (de 8)")
    ap.add_argument("--desde", default=DEFAULT_START_DATE, help=f"Fecha inicio YYYY-MM-DD (default: {DEFAULT_START_DATE})")
    ap.add_argument("--hasta", default=None, help="Fecha fin YYYY-MM-DD (opcional; si se omite usa --dias)")
    ap.add_argument("--dias", type=int, default=DEFAULT_NUM_DAYS, help=f"Cantidad de días a scrapear (default: {DEFAULT_NUM_DAYS})")
    ap.add_argument("--workers", type=int, default=None, help="Número de pestañas en paralelo (1 a 6). Si se omite, pregunta al iniciar.")
    ap.add_argument("--headless", action="store_true", help="Ocultar ventana (no recomendado en ado.com.mx)")
    ap.add_argument("--limit", type=int, default=0, help="Límite de rutas por día para prueba rápida (0 = todas)")
    ap.add_argument("--reset-desde", default=None, help="Opcional: borra progreso y corridas desde YYYY-MM-DD en adelante para re-scrapear limpio")
    args = ap.parse_args()

    if args.reset_desde:
        db_path = os.path.join(SALIDAS_DIR, f"ado_bloque_{default_block}.db")
        if os.path.exists(db_path):
            c = sqlite3.connect(db_path, timeout=30)
            r1 = c.execute("DELETE FROM corridas_reales WHERE fecha_viaje >= ?", (args.reset_desde,)).rowcount
            r2 = c.execute("DELETE FROM progreso WHERE fecha_viaje >= ?", (args.reset_desde,)).rowcount
            c.commit()
            c.close()
            print(f"[Reset] Borrados {r2} registros de progreso y {r1} corridas desde {args.reset_desde} en adelante.")

    workers = args.workers if args.workers is not None else ask_workers_interactive()
    workers = max(1, min(6, workers))
    fechas = build_date_list(args.desde, args.hasta, args.dias)
    asyncio.run(
        run_block_async(
            default_block,
            fechas=fechas,
            workers=workers,
            headless=args.headless,
            limit=args.limit,
        )
    )
