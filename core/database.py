from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nextura_control.db"
EVIDENCIAS_DIR = DATA_DIR / "evidencias"


def get_connection() -> sqlite3.Connection:
    """Devuelve conexión a la base de datos SQLite con WAL y Foreign Keys."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EVIDENCIAS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    """Crea todas las tablas del flujo de posta operativa por estaciones y asegura base limpia."""
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Catálogo de Usuarios y Operarios por Estación
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS usuarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        nombre TEXT NOT NULL,
        rol TEXT NOT NULL,
        estacion TEXT NOT NULL,
        pin TEXT NOT NULL
    )
    """)

    # 2. Domiciliarios activos (solo reales)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS domiciliarios (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre TEXT UNIQUE NOT NULL,
        telefono TEXT,
        vehiculo TEXT DEFAULT 'Moto',
        activo INTEGER DEFAULT 1
    )
    """)

    # 3. Directorio de Clientes para Autocompletado Recurrente
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS clientes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre TEXT UNIQUE NOT NULL,
        direccion TEXT,
        telefono TEXT,
        fecha_registro TEXT
    )
    """)

    # 4. Catálogo Maestro de Productos
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS productos (
        sku TEXT PRIMARY KEY,
        codigo_barras TEXT UNIQUE NOT NULL,
        nombre TEXT NOT NULL,
        categoria TEXT DEFAULT 'Medicamentos',
        unidad TEXT DEFAULT 'UND',
        precio_unitario REAL DEFAULT 0.0,
        requiere_lote INTEGER DEFAULT 1
    )
    """)

    # 5. Ubicaciones Físicas de Bodega
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ubicaciones (
        codigo_qr TEXT PRIMARY KEY,
        zona TEXT NOT NULL,
        pasillo TEXT NOT NULL,
        nivel TEXT NOT NULL,
        descripcion TEXT
    )
    """)

    # 6. Inventario con soporte FEFO (lote, fecha_vencimiento, reserva y disponible)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS inventario (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sku TEXT NOT NULL,
        ubicacion_qr TEXT NOT NULL,
        lote TEXT DEFAULT 'SIN-LOTE',
        fecha_vencimiento TEXT,
        cantidad INTEGER NOT NULL DEFAULT 0,
        cantidad_reservada INTEGER NOT NULL DEFAULT 0,
        UNIQUE(sku, ubicacion_qr, lote),
        FOREIGN KEY (sku) REFERENCES productos(sku),
        FOREIGN KEY (ubicacion_qr) REFERENCES ubicaciones(codigo_qr)
    )
    """)

    # 7. Pedidos y Facturas con Estado Operativo por Estación
    # Estados: 'FACTURADO', 'EN_PICKING', 'PICKED', 'VERIFICADO', 'EN_RUTA', 'ENTREGADO', 'DEVUELTO'
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS pedidos (
        numero_factura TEXT PRIMARY KEY,
        cliente TEXT NOT NULL,
        direccion TEXT,
        telefono TEXT,
        estado TEXT NOT NULL DEFAULT 'FACTURADO',
        oleada TEXT DEFAULT 'Despacho 1',
        domiciliario TEXT,
        jornada TEXT NOT NULL DEFAULT 'AM',
        fecha_creacion TEXT NOT NULL,
        fecha_entrega TEXT,
        usuario_creacion TEXT,
        usuario_picking TEXT,
        usuario_empaque TEXT,
        total_unidades INTEGER NOT NULL DEFAULT 0,
        valor_total REAL NOT NULL DEFAULT 0.0,
        metodo_pago TEXT DEFAULT 'EFECTIVO',
        motivo_devolucion TEXT
    )
    """)

    # 8. Líneas de detalle de Pedidos
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS pedido_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        numero_factura TEXT NOT NULL,
        sku TEXT NOT NULL,
        lote_sugerido TEXT,
        ubicacion_sugerida TEXT,
        fecha_vencimiento TEXT,
        cantidad_solicitada INTEGER NOT NULL,
        cantidad_recogida INTEGER NOT NULL DEFAULT 0,
        lote_recogido TEXT,
        cantidad_verificada INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY (numero_factura) REFERENCES pedidos(numero_factura) ON DELETE CASCADE,
        FOREIGN KEY (sku) REFERENCES productos(sku)
    )
    """)

    # 9. Evidencia Fotográfica y Auditoría de Empaque
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS despachos_evidencia (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fecha_hora TEXT NOT NULL,
        jornada TEXT NOT NULL,
        numero_factura TEXT NOT NULL,
        cliente TEXT,
        usuario TEXT NOT NULL,
        total_unidades INTEGER NOT NULL,
        ruta_foto_factura TEXT,
        ruta_foto_bolsa TEXT,
        verificacion_visual_ok INTEGER NOT NULL DEFAULT 1,
        observaciones TEXT
    )
    """)

    # 10. Trazabilidad de Movimientos Físicos y Contables
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS movimientos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fecha_hora TEXT NOT NULL,
        usuario TEXT,
        tipo_movimiento TEXT,
        sku TEXT,
        ubicacion TEXT,
        lote TEXT,
        cantidad INTEGER,
        detalle TEXT
    )
    """)

    # 11. Bandeja de Revisión de Devoluciones
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS devoluciones (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        numero_factura TEXT NOT NULL,
        sku TEXT NOT NULL,
        lote TEXT,
        cantidad INTEGER NOT NULL,
        motivo TEXT NOT NULL,
        domiciliario TEXT,
        estado TEXT NOT NULL DEFAULT 'EN_REVISION',
        fecha_devolucion TEXT NOT NULL,
        fecha_revision TEXT,
        usuario_revision TEXT,
        observaciones_revision TEXT
    )
    """)

    # 12. Liquidaciones de Caja y Domiciliarios
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS liquidaciones_caja (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fecha TEXT NOT NULL,
        jornada TEXT NOT NULL,
        domiciliario TEXT NOT NULL,
        usuario_cierre TEXT NOT NULL,
        total_pedidos INTEGER NOT NULL,
        pedidos_entregados INTEGER NOT NULL,
        pedidos_devueltos INTEGER NOT NULL,
        efectivo_declarado REAL NOT NULL DEFAULT 0.0,
        transferencias_declaradas REAL NOT NULL DEFAULT 0.0,
        recibos_caja_declarados REAL NOT NULL DEFAULT 0.0,
        total_recaudado REAL NOT NULL DEFAULT 0.0,
        total_esperado REAL NOT NULL DEFAULT 0.0,
        diferencia REAL NOT NULL DEFAULT 0.0,
        cuadre_ok INTEGER NOT NULL DEFAULT 0,
        fecha_hora TEXT NOT NULL,
        observaciones TEXT
    )
    """)

    # 13. Auditoría de Escaneos Scan-First
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS log_escaneos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fecha_hora TEXT NOT NULL,
        usuario TEXT NOT NULL,
        contexto TEXT NOT NULL,
        codigo_leido TEXT NOT NULL,
        tipo_codigo TEXT NOT NULL,
        resultado TEXT NOT NULL,
        mensaje TEXT NOT NULL
    )
    """)

    # -------------------------------------------------------------------------
    # LIMPIEZA RIGUROSA DE DATOS FICTICIOS / DEMO
    # Desactivamos FK temporalmente para borrar en cualquier orden sin errores
    # -------------------------------------------------------------------------
    cursor.execute("PRAGMA foreign_keys=OFF")

    # Hijos primero → luego padres
    try:
        cursor.execute("DELETE FROM log_escaneos WHERE 1=1")
    except sqlite3.OperationalError:
        pass
    cursor.execute(
        """DELETE FROM movimientos
           WHERE sku IN ('SKU-1001', 'SKU-1002', 'SKU-1003', 'SKU-1004', 'SKU-1005')"""
    )
    cursor.execute(
        """DELETE FROM despachos_evidencia
           WHERE numero_factura IN ('FAC-00099', 'FAC-00101', 'FAC-00102', 'FAC-00103')"""
    )
    cursor.execute(
        """DELETE FROM devoluciones
           WHERE numero_factura IN ('FAC-00099', 'FAC-00101', 'FAC-00102', 'FAC-00103')
              OR sku IN ('SKU-1001', 'SKU-1002', 'SKU-1003', 'SKU-1004', 'SKU-1005')"""
    )
    cursor.execute(
        """DELETE FROM pedido_items
           WHERE numero_factura IN ('FAC-00101', 'FAC-00102', 'FAC-00103')"""
    )
    cursor.execute(
        """DELETE FROM pedidos
           WHERE numero_factura IN ('FAC-00101', 'FAC-00102', 'FAC-00103')"""
    )
    cursor.execute(
        """DELETE FROM inventario
           WHERE sku IN ('SKU-1001', 'SKU-1002', 'SKU-1003', 'SKU-1004', 'SKU-1005')"""
    )
    cursor.execute(
        """DELETE FROM productos
           WHERE sku IN ('SKU-1001', 'SKU-1002', 'SKU-1003', 'SKU-1004', 'SKU-1005')
              OR nombre IN ('Aceite Vegetal 1000ml', 'Arroz Blanco Premium 5kg',
                            'Café Molido Tradicional 500g', 'Azúcar Refinada 2500g',
                            'Leche Entera Larga Vida 1L')"""
    )
    cursor.execute(
        """DELETE FROM domiciliarios
           WHERE nombre IN ('Carlos Moto 1', 'Juan Moto 2', 'Andrea Furgón 1', 'Pedro Moto 3')"""
    )

    cursor.execute("PRAGMA foreign_keys=ON")

    # Ubicaciones operativas base
    cursor.executemany(
        "INSERT OR IGNORE INTO ubicaciones (codigo_qr, zona, pasillo, nivel, descripcion) VALUES (?, ?, ?, ?, ?)",
        [
            ("LOC-A01-N1", "Zona A", "Pasillo 01", "Nivel 1", "Estantería Principal Baja"),
            ("LOC-A01-N2", "Zona A", "Pasillo 01", "Nivel 2", "Estantería Principal Media"),
            ("LOC-B01-N1", "Zona B", "Pasillo 02", "Nivel 1", "Estantería Bodega"),
            ("LOC-REC-01", "Recepción", "Muelle 1", "Piso", "Bahía de Descargue / Ingreso"),
            ("LOC-DES-01", "Despacho", "Muelle 2", "Piso", "Bahía de Embalaje y Manifiestos"),
            ("LOC-DEV-01", "Devoluciones", "Bandeja de Revisión", "Piso", "Bandeja de Inspección Técnica"),
        ],
    )

    # Clientes reales preexistentes
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        """INSERT OR IGNORE INTO clientes (nombre, direccion, telefono, fecha_registro)
           VALUES ('NORMA ROSIO MACHADO', 'Drogueria', '3209891038', ?)""",
        (ahora,),
    )

    for col_name, col_type in [
        ("hora_salida_ruta", "TEXT"),
        ("hora_entrega", "TEXT"),
        ("tiempo_entrega_min", "INTEGER"),
        ("novedad_tipo", "TEXT"),
        ("novedad_detalle", "TEXT"),
        ("novedad_fecha", "TEXT"),
    ]:
        try:
            cursor.execute(f"ALTER TABLE pedidos ADD COLUMN {col_name} {col_type}")
        except Exception:
            pass

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS novedades_ruta (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            numero_factura TEXT NOT NULL,
            cliente TEXT NOT NULL,
            direccion TEXT,
            telefono TEXT,
            domiciliario TEXT NOT NULL,
            jornada TEXT DEFAULT 'AM',
            tipo_novedad TEXT NOT NULL,
            detalle TEXT,
            minutos_transcurridos INTEGER,
            fecha_hora TEXT NOT NULL,
            fecha_dia TEXT NOT NULL
        )
    """)

    for nom in ("Domiciliario 1", "Domiciliario 2", "Domiciliario 3", "Domiciliario 4"):
        try:
            cursor.execute(
                "INSERT OR IGNORE INTO domiciliarios (nombre, telefono, vehiculo, activo) VALUES (?, '', 'Moto', 1)",
                (nom,),
            )
        except Exception:
            pass

    conn.commit()

    # Cargar inventario real desde el consolidado si el catálogo está limpio
    cursor.execute("SELECT COUNT(*) FROM productos")
    if cursor.fetchone()[0] == 0:
        cargar_inventario_real(conn)

    conn.close()


def cargar_inventario_real(conn: sqlite3.Connection) -> None:
    """Carga los productos y lotes del inventario real consolidado."""
    candidatos = [
        DATA_DIR / "Consolidado por Producto Detallado por Bodega - Lotes_20261124_200439.xlsx",
        BASE_DIR.parent / "nexora_stock" / "data" / "Consolidado por Producto Detallado por Bodega - Lotes_20261124_200439.xlsx",
        BASE_DIR / "Consolidado por Producto Detallado por Bodega - Lotes_20261124_200439.xlsx",
    ]
    excel_path = next((p for p in candidatos if p.exists()), None)
    if not excel_path:
        print("[Nextura DB] Archivo de inventario consolidado no encontrado.")
        return

    try:
        df = pd.read_excel(excel_path, sheet_name="Consolidados")
    except Exception as e:
        print(f"[Nextura DB] Error leyendo Excel de inventario: {e}")
        return

    cursor = conn.cursor()
    rows = []
    current_producto = None

    for _, r in df.iloc[7:].iterrows():
        c0 = r.get("Unnamed: 0")
        c2 = r.get("Unnamed: 2")
        c3 = r.get("Unnamed: 3")
        s0 = str(c0).strip() if pd.notna(c0) else ""
        s2 = str(c2).strip() if pd.notna(c2) else ""
        s3_num = pd.to_numeric(c3, errors="coerce")

        if not s0:
            continue
        if (
            s0 in ["2 ALMACEN", "1 Principal", "Registros sin Grupos de Inventario", "MED MEDICAMENTOS"]
            or s0.startswith("PNF ")
            or s0.startswith("Total para ")
        ):
            continue

        if pd.notna(c2) or pd.notna(s3_num):
            rows.append({
                "producto": current_producto,
                "lote": s0,
                "vencimiento": s2,
                "existencia_lote": float(s3_num) if pd.notna(s3_num) else 0.0,
            })
        else:
            current_producto = s0

    prods_by_sku = {}
    prod_mapping = {}

    for r in rows:
        p = r["producto"]
        if not p or p in prod_mapping:
            continue
        parts = p.strip().split(" ", 1)
        code = parts[0].strip()
        name = parts[1].strip() if len(parts) > 1 else code
        clean_code = "".join(c for c in code if c.isalnum() or c in ("-", "_"))
        if not clean_code:
            words = ["".join(c for c in w if c.isalnum()) for w in name.split()]
            clean_code = "-".join([w for w in words[:2] if w]).upper() or f"PROD-{len(prod_mapping)+1}"

        final_sku = clean_code
        counter = 1
        while final_sku in prods_by_sku:
            counter += 1
            final_sku = f"{clean_code}-{counter}"

        prods_by_sku[final_sku] = {"sku": final_sku, "nombre": name, "categoria": "Medicamentos"}
        prod_mapping[p] = final_sku
        cursor.execute(
            """INSERT OR IGNORE INTO productos (sku, codigo_barras, nombre, categoria, unidad, precio_unitario, requiere_lote)
               VALUES (?, ?, ?, ?, 'UND', 0.0, 1)""",
            (final_sku, final_sku, name, "Medicamentos"),
        )

    for r in rows:
        p = r["producto"]
        if not p or p not in prod_mapping:
            continue
        sku = prod_mapping[p]
        lote = (r["lote"] or "SIN-LOTE").strip()
        venc = (str(r["vencimiento"]).strip() if pd.notna(r["vencimiento"]) else "") or "2028-12-31"
        cant = max(0, int(round(r["existencia_lote"])))

        cursor.execute(
            """INSERT INTO inventario (sku, ubicacion_qr, lote, fecha_vencimiento, cantidad, cantidad_reservada)
               VALUES (?, 'LOC-A01-N1', ?, ?, ?, 0)
               ON CONFLICT(sku, ubicacion_qr, lote) DO UPDATE SET
                   cantidad = cantidad + excluded.cantidad""",
            (sku, lote, venc, cant),
        )

    conn.commit()
    print(f"[Nextura DB] Base real cargada exitosamente: {len(prod_mapping)} productos y existencias consolidadas.")


# ==============================================================================
# FUNCIONES MODULARES PARA RUTA DOMICILIARIOS
# ==============================================================================
DOMICILIARIOS_BASE = ("Domiciliario 1", "Domiciliario 2", "Domiciliario 3", "Domiciliario 4")
DOMICILIARIOS_FICTICIOS = ("Carlos Moto 1", "Juan Moto 2", "Andrea Furgón 1", "Pedro Moto 3")

_LEGACY_DOMI_ALIAS = {
    "DOMICILIARIO 1": "Domiciliario 1",
    "DOMICILIARIO1": "Domiciliario 1",
    "DOMI 1": "Domiciliario 1",
    "FERNANDO": "Domiciliario 1",
    "DOMICILIARIO 2": "Domiciliario 2",
    "DOMICILIARIO2": "Domiciliario 2",
    "DOMI 2": "Domiciliario 2",
    "JANNIER": "Domiciliario 2",
    "DOMICILIARIO 3": "Domiciliario 3",
    "DOMICILIARIO3": "Domiciliario 3",
    "DOMI 3": "Domiciliario 3",
    "DAVID": "Domiciliario 3",
    "DOMICILIARIO 4": "Domiciliario 4",
    "DOMICILIARIO4": "Domiciliario 4",
    "DOMI 4": "Domiciliario 4",
    "LUCAS": "Domiciliario 4",
}

_ALIASES_POR_PERFIL = {
    "Domiciliario 1": ("DOMICILIARIO 1", "DOMICILIARIO1", "DOMI 1", "FERNANDO"),
    "Domiciliario 2": ("DOMICILIARIO 2", "DOMICILIARIO2", "DOMI 2", "JANNIER"),
    "Domiciliario 3": ("DOMICILIARIO 3", "DOMICILIARIO3", "DOMI 3", "DAVID"),
    "Domiciliario 4": ("DOMICILIARIO 4", "DOMICILIARIO4", "DOMI 4", "LUCAS"),
}


def normalizar_nombre_domiciliario(nombre: Optional[str]) -> str:
    """Normaliza espacios/mayúsculas y mapea nombres históricos al perfil estándar Domiciliario 1..4."""
    clean = " ".join(str(nombre or "").strip().upper().split())
    if not clean:
        return "Sin asignar"
    return _LEGACY_DOMI_ALIAS.get(clean, " ".join(str(nombre or "").strip().split()))


def obtener_aliases_domiciliario(domiciliario: str) -> Tuple[str, ...]:
    """Retorna los valores TRIM(UPPER(...)) equivalentes para un perfil de domiciliario."""
    norm = normalizar_nombre_domiciliario(domiciliario)
    if norm in _ALIASES_POR_PERFIL:
        return _ALIASES_POR_PERFIL[norm]
    up = " ".join(str(domiciliario or "").strip().upper().split())
    return (up,) if up else ("",)


def contar_pedidos_locales() -> int:
    """Retorna la cantidad total de pedidos registrados en SQLite local."""
    conn = get_connection()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0])
    finally:
        conn.close()


def obtener_domiciliarios_ruta() -> List[str]:
    """
    Garantiza que existan Domiciliario 1, Domiciliario 2, Domiciliario 3 y Domiciliario 4
    en `domiciliarios` y retorna la lista estandarizada sin nombres propios.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        for nom in DOMICILIARIOS_BASE:
            cur.execute(
                "INSERT OR IGNORE INTO domiciliarios (nombre, telefono, vehiculo, activo) VALUES (?, '', 'Moto', 1)",
                (nom,),
            )
        conn.commit()
        return list(DOMICILIARIOS_BASE)
    finally:
        conn.close()


def obtener_pedidos_ruta(domiciliario: str, jornada: str, fecha_dia: str) -> pd.DataFrame:
    """Consulta los pedidos asignados al domiciliario activo en la fecha y jornada dadas."""
    conn = get_connection()
    try:
        query = """
        SELECT
            numero_factura,
            cliente,
            COALESCE(direccion, '') AS direccion,
            COALESCE(telefono, '') AS telefono,
            estado,
            COALESCE(oleada, 'Despacho 1') AS despacho,
            COALESCE(domiciliario, '') AS domiciliario,
            COALESCE(jornada, 'AM') AS jornada,
            fecha_creacion,
            COALESCE(fecha_entrega, '') AS fecha_entrega,
            COALESCE(hora_entrega, '') AS hora_entrega,
            total_unidades,
            valor_total,
            COALESCE(metodo_pago, 'EFECTIVO') AS metodo_pago,
            COALESCE(motivo_devolucion, '') AS motivo_devolucion,
            COALESCE(novedad_tipo, '') AS novedad_tipo,
            COALESCE(novedad_detalle, '') AS novedad_detalle
        FROM pedidos
        WHERE domiciliario = ?
          AND UPPER(COALESCE(jornada, 'AM')) = UPPER(?)
          AND date(fecha_creacion) = date(?)
        ORDER BY
            CASE estado
                WHEN 'EN_RUTA' THEN 1
                WHEN 'VERIFICADO' THEN 2
                WHEN 'PICKED' THEN 3
                WHEN 'EN_PICKING' THEN 4
                WHEN 'FACTURADO' THEN 5
                WHEN 'ENTREGADO' THEN 6
                WHEN 'DEVUELTO' THEN 7
                ELSE 8
            END,
            fecha_creacion ASC
        """
        return pd.read_sql_query(query, conn, params=(domiciliario, jornada, fecha_dia))
    finally:
        conn.close()


def marcar_pedido_entregado_ruta(numero_factura: str, usuario_entrega: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Marca un pedido como ENTREGADO registrando fecha/hora real de entrega."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        ped = cur.execute(
            "SELECT * FROM pedidos WHERE numero_factura = ?",
            (numero_factura,),
        ).fetchone()
        if not ped:
            return False, f"Factura {numero_factura} no encontrada.", None

        ahora_dt = datetime.now()
        ahora_str = ahora_dt.strftime("%Y-%m-%d %H:%M:%S")
        hora_str = ahora_dt.strftime("%H:%M:%S")

        minutos = None
        ref_str = ped["hora_salida_ruta"] or ped["fecha_creacion"]
        if ref_str:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt_ref = datetime.strptime(str(ref_str)[:19], fmt)
                    minutos = max(0, int((ahora_dt - dt_ref).total_seconds() // 60))
                    break
                except Exception:
                    pass

        cur.execute(
            """UPDATE pedidos
               SET estado = 'ENTREGADO',
                   fecha_entrega = ?,
                   hora_entrega = ?,
                   tiempo_entrega_min = COALESCE(?, tiempo_entrega_min)
               WHERE numero_factura = ?""",
            (ahora_str, hora_str, minutos, numero_factura),
        )
        cur.execute(
            """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
               VALUES (?, ?, 'ENTREGA_RUTA', ?, ?, 'RUTA', ?, ?)""",
            (
                ahora_str,
                usuario_entrega or (ped["domiciliario"] or "Domiciliario"),
                f"FAC:{numero_factura}",
                ped["domiciliario"] or "RUTA",
                int(ped["total_unidades"] or 0),
                f"Entrega confirmada en ruta - {ped['cliente']}",
            ),
        )
        conn.commit()
        updated = cur.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (numero_factura,)).fetchone()
        return True, f"Factura {numero_factura} marcada como ENTREGADA.", dict(updated) if updated else dict(ped)
    except Exception as e:
        conn.rollback()
        return False, f"Error registrando entrega: {str(e)}", None
    finally:
        conn.close()


def registrar_devolucion_ruta(
    numero_factura: str,
    domiciliario: str,
    motivo: str,
    observacion: str = "",
) -> Tuple[bool, str, List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Actualiza el pedido a estado DEVUELTO y registra los ítems en la tabla `devoluciones`
    con estado EN_REVISION para posterior dictamen en estación de cierre.
    """
    obs_clean = (observacion or "").strip()
    motivo_completo = f"{motivo}: {obs_clean}" if obs_clean else motivo

    conn = get_connection()
    try:
        cur = conn.cursor()
        ped = cur.execute(
            "SELECT * FROM pedidos WHERE numero_factura = ?",
            (numero_factura,),
        ).fetchone()
        if not ped:
            return False, f"Factura {numero_factura} no encontrada.", [], None

        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(
            """UPDATE pedidos
               SET estado = 'DEVUELTO',
                   motivo_devolucion = ?,
                   fecha_entrega = ?
               WHERE numero_factura = ?""",
            (motivo_completo, ahora, numero_factura),
        )

        items_ped = cur.execute(
            """SELECT sku, lote_recogido, lote_sugerido, cantidad_solicitada
               FROM pedido_items WHERE numero_factura = ?""",
            (numero_factura,),
        ).fetchall()

        registros_dev: List[Dict[str, Any]] = []
        if items_ped:
            for it in items_ped:
                lote_dev = it["lote_recogido"] or it["lote_sugerido"] or "LOT-DEV"
                cant_dev = int(it["cantidad_solicitada"] or 1)
                cur.execute(
                    """INSERT INTO devoluciones
                       (numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, fecha_devolucion)
                       VALUES (?, ?, ?, ?, ?, ?, 'EN_REVISION', ?)""",
                    (numero_factura, it["sku"], lote_dev, cant_dev, motivo_completo, domiciliario, ahora),
                )
                registros_dev.append({
                    "numero_factura": numero_factura,
                    "sku": it["sku"],
                    "lote": lote_dev,
                    "cantidad": cant_dev,
                    "motivo": motivo_completo,
                    "domiciliario": domiciliario,
                    "estado": "EN_REVISION",
                })
        else:
            cant_total = max(1, int(ped["total_unidades"] or 1))
            cur.execute(
                """INSERT INTO devoluciones
                   (numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, fecha_devolucion)
                   VALUES (?, 'GENERAL', 'SIN-LOTE', ?, ?, ?, 'EN_REVISION', ?)""",
                (numero_factura, cant_total, motivo_completo, domiciliario, ahora),
            )
            registros_dev.append({
                "numero_factura": numero_factura,
                "sku": "GENERAL",
                "lote": "SIN-LOTE",
                "cantidad": cant_total,
                "motivo": motivo_completo,
                "domiciliario": domiciliario,
                "estado": "EN_REVISION",
            })

        conn.commit()
        updated = cur.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (numero_factura,)).fetchone()
        return (
            True,
            f"Factura {numero_factura} marcada como DEVUELTA ({motivo_completo}) y enviada a Revisión de Devoluciones.",
            registros_dev,
            dict(updated) if updated else dict(ped),
        )
    except Exception as e:
        conn.rollback()
        return False, f"Error registrando devolución: {str(e)}", [], None
    finally:
        conn.close()


def registrar_novedad_ruta_db(
    numero_factura: str,
    cliente: str,
    direccion: str,
    telefono: str,
    domiciliario: str,
    jornada: str,
    tipo_novedad: str,
    detalle: str,
    minutos_transcurridos: int,
    fecha_hora: str,
    fecha_dia: str,
) -> Tuple[bool, str]:
    """Inserta una novedad en ruta en SQLite y actualiza la referencia en `pedidos`."""
    conn = get_connection()
    try:
        conn.execute(
            """INSERT INTO novedades_ruta (
                   numero_factura, cliente, direccion, telefono, domiciliario,
                   jornada, tipo_novedad, detalle, minutos_transcurridos, fecha_hora, fecha_dia
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                numero_factura,
                cliente,
                direccion,
                telefono,
                domiciliario,
                jornada,
                tipo_novedad,
                detalle,
                minutos_transcurridos,
                fecha_hora,
                fecha_dia,
            ),
        )
        if numero_factura and numero_factura != "SIN-FACTURA":
            conn.execute(
                """UPDATE pedidos
                   SET novedad_tipo = ?, novedad_detalle = ?, novedad_fecha = ?
                   WHERE numero_factura = ?""",
                (tipo_novedad, detalle, fecha_hora, numero_factura),
            )
        conn.commit()
        return True, f"Novedad registrada para {numero_factura} ({tipo_novedad})."
    except Exception as e:
        conn.rollback()
        return False, f"Error guardando novedad: {str(e)}"
    finally:
        conn.close()


def guardar_liquidacion_turno_ruta(
    fecha_dia: str,
    jornada: str,
    domiciliario: str,
    usuario_cierre: str,
    total_pedidos: int,
    pedidos_entregados: int,
    pedidos_devueltos: int,
    efectivo_recaudado: float,
    transferencias_recaudadas: float,
    otros_recaudados: float,
    observaciones: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """Registra la liquidación y cierre de turno del domiciliario en `liquidaciones_caja`."""
    total_recaudado = float(efectivo_recaudado) + float(transferencias_recaudadas) + float(otros_recaudados)
    total_esperado = total_recaudado
    diferencia = total_recaudado - total_esperado
    pendientes = max(0, int(total_pedidos) - int(pedidos_entregados) - int(pedidos_devueltos))
    cuadre_ok = 1 if (pendientes == 0 and abs(diferencia) < 0.01) else 0
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection()
    try:
        conn.execute(
            """INSERT INTO liquidaciones_caja
               (fecha, jornada, domiciliario, usuario_cierre, total_pedidos,
                pedidos_entregados, pedidos_devueltos, efectivo_declarado,
                transferencias_declaradas, recibos_caja_declarados, total_recaudado,
                total_esperado, diferencia, cuadre_ok, fecha_hora, observaciones)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                fecha_dia,
                jornada,
                domiciliario,
                usuario_cierre,
                total_pedidos,
                pedidos_entregados,
                pedidos_devueltos,
                float(efectivo_recaudado),
                float(transferencias_recaudadas),
                float(otros_recaudados),
                total_recaudado,
                total_esperado,
                diferencia,
                cuadre_ok,
                ahora,
                (observaciones or "").strip(),
            ),
        )
        conn.commit()
        return True, f"✅ Liquidación y cierre de turno guardados para {domiciliario} ({jornada} · {fecha_dia}).", {
            "total_recaudado": total_recaudado,
            "total_esperado": total_esperado,
            "diferencia": diferencia,
            "cuadre_ok": cuadre_ok,
            "fecha_hora": ahora,
        }
    except Exception as e:
        conn.rollback()
        return False, f"Error al guardar liquidación de turno: {str(e)}", {}
    finally:
        conn.close()



# ==============================================================================
# FUNCIONES MODULARES PARA RUTA DOMICILIARIOS
# ==============================================================================
DOMICILIARIOS_BASE = ("Domiciliario 1", "Domiciliario 2", "Domiciliario 3", "Domiciliario 4")
DOMICILIARIOS_FICTICIOS = ("Carlos Moto 1", "Juan Moto 2", "Andrea Furgón 1", "Pedro Moto 3")

_LEGACY_DOMI_ALIAS = {
    "DOMICILIARIO 1": "Domiciliario 1",
    "DOMICILIARIO1": "Domiciliario 1",
    "DOMI 1": "Domiciliario 1",
    "FERNANDO": "Domiciliario 1",
    "DOMICILIARIO 2": "Domiciliario 2",
    "DOMICILIARIO2": "Domiciliario 2",
    "DOMI 2": "Domiciliario 2",
    "JANNIER": "Domiciliario 2",
    "DOMICILIARIO 3": "Domiciliario 3",
    "DOMICILIARIO3": "Domiciliario 3",
    "DOMI 3": "Domiciliario 3",
    "DAVID": "Domiciliario 3",
    "DOMICILIARIO 4": "Domiciliario 4",
    "DOMICILIARIO4": "Domiciliario 4",
    "DOMI 4": "Domiciliario 4",
    "LUCAS": "Domiciliario 4",
}

_ALIASES_POR_PERFIL = {
    "Domiciliario 1": ("DOMICILIARIO 1", "DOMICILIARIO1", "DOMI 1", "FERNANDO"),
    "Domiciliario 2": ("DOMICILIARIO 2", "DOMICILIARIO2", "DOMI 2", "JANNIER"),
    "Domiciliario 3": ("DOMICILIARIO 3", "DOMICILIARIO3", "DOMI 3", "DAVID"),
    "Domiciliario 4": ("DOMICILIARIO 4", "DOMICILIARIO4", "DOMI 4", "LUCAS"),
}


def normalizar_nombre_domiciliario(nombre: Optional[str]) -> str:
    """Normaliza espacios/mayúsculas y mapea nombres históricos al perfil estándar Domiciliario 1..4."""
    clean = " ".join(str(nombre or "").strip().upper().split())
    if not clean:
        return "Sin asignar"
    return _LEGACY_DOMI_ALIAS.get(clean, " ".join(str(nombre or "").strip().split()))


def obtener_aliases_domiciliario(domiciliario: str) -> Tuple[str, ...]:
    """Retorna los valores TRIM(UPPER(...)) equivalentes para un perfil de domiciliario."""
    norm = normalizar_nombre_domiciliario(domiciliario)
    if norm in _ALIASES_POR_PERFIL:
        return _ALIASES_POR_PERFIL[norm]
    up = " ".join(str(domiciliario or "").strip().upper().split())
    return (up,) if up else ("",)


def contar_pedidos_locales() -> int:
    """Retorna la cantidad total de pedidos registrados en SQLite local."""
    conn = get_connection()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0])
    finally:
        conn.close()


def obtener_domiciliarios_ruta() -> List[str]:
    """
    Garantiza que existan Domiciliario 1, Domiciliario 2, Domiciliario 3 y Domiciliario 4
    en `domiciliarios` y retorna la lista estandarizada sin nombres propios.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        for nom in DOMICILIARIOS_BASE:
            cur.execute(
                "INSERT OR IGNORE INTO domiciliarios (nombre, telefono, vehiculo, activo) VALUES (?, '', 'Moto', 1)",
                (nom,),
            )
        conn.commit()
        return list(DOMICILIARIOS_BASE)
    finally:
        conn.close()


def obtener_pedidos_ruta(domiciliario: str, jornada: str, fecha_dia: str) -> pd.DataFrame:
    """Consulta los pedidos asignados al domiciliario activo en la fecha y jornada dadas."""
    conn = get_connection()
    try:
        query = """
        SELECT
            numero_factura,
            cliente,
            COALESCE(direccion, '') AS direccion,
            COALESCE(telefono, '') AS telefono,
            estado,
            COALESCE(oleada, 'Despacho 1') AS despacho,
            COALESCE(domiciliario, '') AS domiciliario,
            COALESCE(jornada, 'AM') AS jornada,
            fecha_creacion,
            COALESCE(fecha_entrega, '') AS fecha_entrega,
            COALESCE(hora_entrega, '') AS hora_entrega,
            total_unidades,
            valor_total,
            COALESCE(metodo_pago, 'EFECTIVO') AS metodo_pago,
            COALESCE(motivo_devolucion, '') AS motivo_devolucion,
            COALESCE(novedad_tipo, '') AS novedad_tipo,
            COALESCE(novedad_detalle, '') AS novedad_detalle
        FROM pedidos
        WHERE domiciliario = ?
          AND UPPER(COALESCE(jornada, 'AM')) = UPPER(?)
          AND date(fecha_creacion) = date(?)
        ORDER BY
            CASE estado
                WHEN 'EN_RUTA' THEN 1
                WHEN 'VERIFICADO' THEN 2
                WHEN 'PICKED' THEN 3
                WHEN 'EN_PICKING' THEN 4
                WHEN 'FACTURADO' THEN 5
                WHEN 'ENTREGADO' THEN 6
                WHEN 'DEVUELTO' THEN 7
                ELSE 8
            END,
            fecha_creacion ASC
        """
        return pd.read_sql_query(query, conn, params=(domiciliario, jornada, fecha_dia))
    finally:
        conn.close()


def marcar_pedido_entregado_ruta(numero_factura: str, usuario_entrega: str = "") -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Marca un pedido como ENTREGADO registrando fecha/hora real de entrega."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        ped = cur.execute(
            "SELECT * FROM pedidos WHERE numero_factura = ?",
            (numero_factura,),
        ).fetchone()
        if not ped:
            return False, f"Factura {numero_factura} no encontrada.", None

        ahora_dt = datetime.now()
        ahora_str = ahora_dt.strftime("%Y-%m-%d %H:%M:%S")
        hora_str = ahora_dt.strftime("%H:%M:%S")

        minutos = None
        ref_str = ped["hora_salida_ruta"] or ped["fecha_creacion"]
        if ref_str:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt_ref = datetime.strptime(str(ref_str)[:19], fmt)
                    minutos = max(0, int((ahora_dt - dt_ref).total_seconds() // 60))
                    break
                except Exception:
                    pass

        cur.execute(
            """UPDATE pedidos
               SET estado = 'ENTREGADO',
                   fecha_entrega = ?,
                   hora_entrega = ?,
                   tiempo_entrega_min = COALESCE(?, tiempo_entrega_min)
               WHERE numero_factura = ?""",
            (ahora_str, hora_str, minutos, numero_factura),
        )
        cur.execute(
            """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
               VALUES (?, ?, 'ENTREGA_RUTA', ?, ?, 'RUTA', ?, ?)""",
            (
                ahora_str,
                usuario_entrega or (ped["domiciliario"] or "Domiciliario"),
                f"FAC:{numero_factura}",
                ped["domiciliario"] or "RUTA",
                int(ped["total_unidades"] or 0),
                f"Entrega confirmada en ruta - {ped['cliente']}",
            ),
        )
        conn.commit()
        updated = cur.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (numero_factura,)).fetchone()
        return True, f"Factura {numero_factura} marcada como ENTREGADA.", dict(updated) if updated else dict(ped)
    except Exception as e:
        conn.rollback()
        return False, f"Error registrando entrega: {str(e)}", None
    finally:
        conn.close()


def registrar_devolucion_ruta(
    numero_factura: str,
    domiciliario: str,
    motivo: str,
    observacion: str = "",
) -> Tuple[bool, str, List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Actualiza el pedido a estado DEVUELTO y registra los ítems en la tabla `devoluciones`
    con estado EN_REVISION para posterior dictamen en estación de cierre.
    """
    obs_clean = (observacion or "").strip()
    motivo_completo = f"{motivo}: {obs_clean}" if obs_clean else motivo

    conn = get_connection()
    try:
        cur = conn.cursor()
        ped = cur.execute(
            "SELECT * FROM pedidos WHERE numero_factura = ?",
            (numero_factura,),
        ).fetchone()
        if not ped:
            return False, f"Factura {numero_factura} no encontrada.", [], None

        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute(
            """UPDATE pedidos
               SET estado = 'DEVUELTO',
                   motivo_devolucion = ?,
                   fecha_entrega = ?
               WHERE numero_factura = ?""",
            (motivo_completo, ahora, numero_factura),
        )

        items_ped = cur.execute(
            """SELECT sku, lote_recogido, lote_sugerido, cantidad_solicitada
               FROM pedido_items WHERE numero_factura = ?""",
            (numero_factura,),
        ).fetchall()

        registros_dev: List[Dict[str, Any]] = []
        if items_ped:
            for it in items_ped:
                lote_dev = it["lote_recogido"] or it["lote_sugerido"] or "LOT-DEV"
                cant_dev = int(it["cantidad_solicitada"] or 1)
                cur.execute(
                    """INSERT INTO devoluciones
                       (numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, fecha_devolucion)
                       VALUES (?, ?, ?, ?, ?, ?, 'EN_REVISION', ?)""",
                    (numero_factura, it["sku"], lote_dev, cant_dev, motivo_completo, domiciliario, ahora),
                )
                registros_dev.append({
                    "numero_factura": numero_factura,
                    "sku": it["sku"],
                    "lote": lote_dev,
                    "cantidad": cant_dev,
                    "motivo": motivo_completo,
                    "domiciliario": domiciliario,
                    "estado": "EN_REVISION",
                })
        else:
            cant_total = max(1, int(ped["total_unidades"] or 1))
            cur.execute(
                """INSERT INTO devoluciones
                   (numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, fecha_devolucion)
                   VALUES (?, 'GENERAL', 'SIN-LOTE', ?, ?, ?, 'EN_REVISION', ?)""",
                (numero_factura, cant_total, motivo_completo, domiciliario, ahora),
            )
            registros_dev.append({
                "numero_factura": numero_factura,
                "sku": "GENERAL",
                "lote": "SIN-LOTE",
                "cantidad": cant_total,
                "motivo": motivo_completo,
                "domiciliario": domiciliario,
                "estado": "EN_REVISION",
            })

        conn.commit()
        updated = cur.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (numero_factura,)).fetchone()
        return (
            True,
            f"Factura {numero_factura} marcada como DEVUELTA ({motivo_completo}) y enviada a Revisión de Devoluciones.",
            registros_dev,
            dict(updated) if updated else dict(ped),
        )
    except Exception as e:
        conn.rollback()
        return False, f"Error registrando devolución: {str(e)}", [], None
    finally:
        conn.close()


def registrar_novedad_ruta_db(
    numero_factura: str,
    cliente: str,
    direccion: str,
    telefono: str,
    domiciliario: str,
    jornada: str,
    tipo_novedad: str,
    detalle: str,
    minutos_transcurridos: int,
    fecha_hora: str,
    fecha_dia: str,
) -> Tuple[bool, str]:
    """Inserta una novedad en ruta en SQLite y actualiza la referencia en `pedidos`."""
    conn = get_connection()
    try:
        conn.execute(
            """INSERT INTO novedades_ruta (
                   numero_factura, cliente, direccion, telefono, domiciliario,
                   jornada, tipo_novedad, detalle, minutos_transcurridos, fecha_hora, fecha_dia
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                numero_factura,
                cliente,
                direccion,
                telefono,
                domiciliario,
                jornada,
                tipo_novedad,
                detalle,
                minutos_transcurridos,
                fecha_hora,
                fecha_dia,
            ),
        )
        if numero_factura and numero_factura != "SIN-FACTURA":
            conn.execute(
                """UPDATE pedidos
                   SET novedad_tipo = ?, novedad_detalle = ?, novedad_fecha = ?
                   WHERE numero_factura = ?""",
                (tipo_novedad, detalle, fecha_hora, numero_factura),
            )
        conn.commit()
        return True, f"Novedad registrada para {numero_factura} ({tipo_novedad})."
    except Exception as e:
        conn.rollback()
        return False, f"Error guardando novedad: {str(e)}"
    finally:
        conn.close()


def guardar_liquidacion_turno_ruta(
    fecha_dia: str,
    jornada: str,
    domiciliario: str,
    usuario_cierre: str,
    total_pedidos: int,
    pedidos_entregados: int,
    pedidos_devueltos: int,
    efectivo_recaudado: float,
    transferencias_recaudadas: float,
    otros_recaudados: float,
    observaciones: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """Registra la liquidación y cierre de turno del domiciliario en `liquidaciones_caja`."""
    total_recaudado = float(efectivo_recaudado) + float(transferencias_recaudadas) + float(otros_recaudados)
    total_esperado = total_recaudado
    diferencia = total_recaudado - total_esperado
    pendientes = max(0, int(total_pedidos) - int(pedidos_entregados) - int(pedidos_devueltos))
    cuadre_ok = 1 if (pendientes == 0 and abs(diferencia) < 0.01) else 0
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_connection()
    try:
        conn.execute(
            """INSERT INTO liquidaciones_caja
               (fecha, jornada, domiciliario, usuario_cierre, total_pedidos,
                pedidos_entregados, pedidos_devueltos, efectivo_declarado,
                transferencias_declaradas, recibos_caja_declarados, total_recaudado,
                total_esperado, diferencia, cuadre_ok, fecha_hora, observaciones)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                fecha_dia,
                jornada,
                domiciliario,
                usuario_cierre,
                total_pedidos,
                pedidos_entregados,
                pedidos_devueltos,
                float(efectivo_recaudado),
                float(transferencias_recaudadas),
                float(otros_recaudados),
                total_recaudado,
                total_esperado,
                diferencia,
                cuadre_ok,
                ahora,
                (observaciones or "").strip(),
            ),
        )
        conn.commit()
        return True, f"✅ Liquidación y cierre de turno guardados para {domiciliario} ({jornada} · {fecha_dia}).", {
            "total_recaudado": total_recaudado,
            "total_esperado": total_esperado,
            "diferencia": diferencia,
            "cuadre_ok": cuadre_ok,
            "fecha_hora": ahora,
        }
    except Exception as e:
        conn.rollback()
        return False, f"Error al guardar liquidación de turno: {str(e)}", {}
    finally:
        conn.close()
from pathlib import Path as _Path
if "DATA_DIR" not in globals():
    DATA_DIR = _Path(__file__).resolve().parent.parent / "data"
if "EVIDENCIAS_DIR" not in globals():
    EVIDENCIAS_DIR = DATA_DIR / "evidencias"
DATA_DIR.mkdir(parents=True, exist_ok=True)
EVIDENCIAS_DIR.mkdir(parents=True, exist_ok=True)
