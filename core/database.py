from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Optional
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
    cursor.execute("DELETE FROM log_escaneos WHERE 1=1")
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
