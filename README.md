# SCRAPERFINAL — Recolector ADO en 8 Bloques (Día por Día, Multipestaña)

Recolecta **horarios reales, marca y precios** (`precio_base` y `precio_promo`, **sin** `asientos_libres`) desde `https://www.ado.com.mx`, **día por día** a partir del **5 de enero de 2027** durante **77 días** (`2027-01-05` al `2027-03-22`).

- **4,500 rutas** (descartando las 249 rutas que solo operaban otras marcas distintas a `ADO`, `ADO GL`, `ADO Platino` y `AU`; conservando las 2,008 con corridas y las 2,492 en 0).
- Dividido en **8 bloques balanceados** (`562`–`563` rutas por persona).
- Cada persona elige **cuántas pestañas en paralelo** quiere usar al iniciar (o con `--workers`).
- **Reanudación automática** por `(ruta_id, fecha_viaje)`: si cierras la ventana o se va el internet, vuelve a correr tu bloque y continúa exactamente donde se quedó.
- **Respaldo automático a Edge / Chrome** en Windows si Chromium falla al abrir.

## Instalación (una sola vez por persona)
```powershell
git clone https://github.com/bryan44b/SCRAPERFINAL.git
cd SCRAPERFINAL
pip install -r requirements.txt
python -m playwright install chromium
```
*(En Windows, si `python` abre Microsoft Store o marca error, usa `py` en lugar de `python`: `py -m playwright install chromium` y `py bloque_1.py`.)*

## Ejecución (1 bloque por persona)
Corre tu bloque asignado (`bloque_1.py` a `bloque_8.py`):
```powershell
py bloque_1.py
```
Al iniciar te preguntará:
```text
¿Cuántas pestañas quieres usar en paralelo? (1=lenta, 2=recomendado, 3=rápida) [Enter = 2]:
```
- `1` → laptops lentas
- `2` → recomendado (buen equilibrio velocidad/estabilidad)
- `3` → PCs rápidas

> **Importante:** Se abrirá una ventana visible de Chromium/Edge. No la cierres mientras corre (`ado.com.mx` requiere ventana visible).

### Opciones avanzadas (opcionales)
- Pasar pestañas directo sin pregunta:
  ```powershell
  py bloque_1.py --workers 3
  ```
- Cambiar el rango de fechas (si el profesor ajusta la fecha final):
  ```powershell
  py bloque_1.py --desde 2027-01-05 --hasta 2027-03-22 --workers 2
  ```
- Prueba rápida de 2 rutas en 1 día:
  ```powershell
  py bloque_1.py --workers 2 --dias 1 --limit 2
  ```

## Unir los 8 bloques al terminar
Coloca los 8 archivos (`ado_bloque_1.db` a `ado_bloque_8.db`) dentro de `salidas/` y ejecuta:
```powershell
py unir_bloques.py
```
Generará `salidas/ado_completo_77dias.db` y `salidas/corridas_reales_4marcas.csv`.
