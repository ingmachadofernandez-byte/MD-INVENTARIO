from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from core.database import DB_PATH, get_connection, init_db
from core.sheets_sync import sincronizar_todo_a_sheets

TABLAS_TRANSACCIONALES = (
    "log_escaneos",
    "despachos_evidencia",
    "devoluciones",
    "pedido_items",
    "pedidos",
    "movimientos",
    "novedades_ruta",
    "liquidaciones_caja",
)


def ejecutar_respaldo_y_reset(sincronizar_sheets: bool = True) -> dict:
    """
    1. Realiza copia de seguridad de `data/nextura_control.db` y respaldo JSON
       de registros transaccionales en `backups_internos/`.
    2. Deja en cero las tablas transaccionales y `inventario.cantidad_reservada`,
       conservando catálogo real, existencias, ubicaciones, clientes y domiciliarios.
    3. Sincroniza el estado limpio con Google Sheets.
    """
    init_db()
    backups_dir = BASE_DIR / "backups_internos"
    backups_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 1. Checkpoint WAL + copia física de SQLite
    conn_chk = get_connection()
    try:
        conn_chk.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    finally:
        conn_chk.close()

    db_backup = backups_dir / f"nextura_control_pre_reset_{ts}.db"
    if DB_PATH.exists():
        shutil.copy2(DB_PATH, db_backup)

    # 2. Respaldo JSON legible de tablas transaccionales
    snapshot = {}
    conn = get_connection()
    try:
        cur = conn.cursor()
        for tabla in TABLAS_TRANSACCIONALES:
            rows = cur.execute(f"SELECT * FROM {tabla}").fetchall()
            snapshot[tabla] = [dict(r) for r in rows]

        json_backup = backups_dir / f"respaldo_transaccional_{ts}.json"
        json_backup.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

        # 3. Limpiar a cero tablas transaccionales
        cur.execute("PRAGMA foreign_keys=OFF")
        for tabla in TABLAS_TRANSACCIONALES:
            cur.execute(f"DELETE FROM {tabla}")
        cur.execute("UPDATE inventario SET cantidad_reservada = 0")
        cur.execute("PRAGMA foreign_keys=ON")
        conn.commit()

        # Conteos posteriores
        conteos = {}
        for tabla in TABLAS_TRANSACCIONALES + ("productos", "inventario", "ubicaciones", "clientes", "domiciliarios"):
            conteos[tabla] = int(cur.execute(f"SELECT COUNT(*) FROM {tabla}").fetchone()[0])
    finally:
        conn.close()

    sheets_res = (False, "Sincronización omitida.", {})
    if sincronizar_sheets:
        sheets_res = sincronizar_todo_a_sheets()

    return {
        "db_backup": str(db_backup),
        "json_backup": str(json_backup),
        "conteos": conteos,
        "sheets_ok": sheets_res[0],
        "sheets_msg": sheets_res[1],
        "sheets_stats": sheets_res[2],
    }


if __name__ == "__main__":
    resultado = ejecutar_respaldo_y_reset(sincronizar_sheets=True)
    print("DB Backup:", resultado["db_backup"])
    print("JSON Backup:", resultado["json_backup"])
    print("Conteos post-reset:", json.dumps(resultado["conteos"], ensure_ascii=False))
    print("Google Sheets:", resultado["sheets_ok"], "|", resultado["sheets_msg"], "|", resultado["sheets_stats"])
