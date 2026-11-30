from __future__ import annotations

from datetime import datetime
from typing import Tuple, Optional, Dict, Any, List
import pandas as pd
import streamlit as st
from core.database import get_connection

try:
    import gspread
    from google.oauth2.service_account import Credentials
    GSPREAD_AVAILABLE = True
except Exception:
    GSPREAD_AVAILABLE = False

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

DEFAULT_SPREADSHEET_ID = "1MPonaYaN7H5_TC3YHkgzFSnHPau0o4oGc0Jk7Pfcl2g"


def get_spreadsheet_client():
    """Obtiene el cliente autenticado de Google Sheets de forma desacoplada y segura."""
    if not GSPREAD_AVAILABLE:
        return None, "Librerías gspread/google-auth no disponibles en el entorno."

    if "gcp_service_account" not in st.secrets:
        return None, "Google Sheets no configurado: Falta 'gcp_service_account' en Streamlit Secrets."

    spreadsheet_id = str(
        st.secrets.get("spreadsheet_id") or DEFAULT_SPREADSHEET_ID
    ).strip()
    if not spreadsheet_id:
        return None, "Falta 'spreadsheet_id' en Streamlit Secrets."

    try:
        sa_info = dict(st.secrets["gcp_service_account"])
        if "private_key" in sa_info and isinstance(sa_info["private_key"], str):
            sa_info["private_key"] = sa_info["private_key"].replace("\\n", "\n")

        creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(spreadsheet_id)
        return spreadsheet, None
    except Exception as e:
        return None, f"Error al conectar con Google Sheets: {str(e)}"


def _obtener_o_crear_hoja(spreadsheet, titulo: str, encabezados: List[str]):
    try:
        ws = spreadsheet.worksheet(titulo)
    except Exception:
        ws = spreadsheet.add_worksheet(title=titulo, rows=2000, cols=max(12, len(encabezados) + 2))
        ws.append_row(encabezados, value_input_option="USER_ENTERED")
    return ws


def _limpiar_filas_df(df: pd.DataFrame) -> List[List[Any]]:
    if df.empty:
        return []
    return df.fillna("").values.tolist()


def sincronizar_movimiento_a_sheets(
    usuario: str,
    tipo_movimiento: str,
    sku: str,
    ubicacion: str,
    lote: str,
    cantidad: int,
    detalle: str = "",
) -> Tuple[bool, str]:
    """Sincroniza un movimiento de inventario con Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = _obtener_o_crear_hoja(
            spreadsheet,
            "Movimientos",
            ["Fecha", "Usuario", "Tipo", "SKU", "Ubicación", "Lote", "Cantidad", "Detalle"],
        )
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws.append_row(
            [ahora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle],
            value_input_option="USER_ENTERED",
        )
        return True, "Movimiento sincronizado con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar movimiento: {str(e)}"


def sincronizar_factura_a_sheets(
    numero_factura: str,
    cliente: str,
    despacho: str,
    domiciliario: str,
    total_unidades: int,
    valor_total: float,
    metodo_pago: str,
    estado: str,
    usuario: str,
) -> Tuple[bool, str]:
    """Sincroniza el registro de una factura con Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = _obtener_o_crear_hoja(
            spreadsheet,
            "Facturas",
            ["Fecha", "Factura", "Cliente", "Despacho", "Domiciliario", "Unidades", "Valor", "Medio Pago", "Estado", "Usuario"],
        )
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws.append_row(
            [ahora, numero_factura, cliente, despacho, domiciliario, total_unidades, valor_total, metodo_pago, estado, usuario],
            value_input_option="USER_ENTERED",
        )
        return True, f"Factura {numero_factura} sincronizada con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar factura: {str(e)}"


def sincronizar_devolucion_a_sheets(
    numero_factura: str,
    sku: str,
    lote: str,
    cantidad: int,
    motivo: str,
    domiciliario: str,
    estado: str,
    usuario_revision: str = "",
) -> Tuple[bool, str]:
    """Sincroniza una devolución o reclamo con Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = _obtener_o_crear_hoja(
            spreadsheet,
            "Devoluciones",
            ["Fecha", "Factura", "SKU", "Lote", "Cantidad", "Motivo", "Domiciliario", "Estado", "Usuario Revisión"],
        )
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws.append_row(
            [ahora, numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, usuario_revision],
            value_input_option="USER_ENTERED",
        )
        return True, f"Devolución de {numero_factura} sincronizada con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar devolución: {str(e)}"


def sincronizar_liquidacion_a_sheets(
    fecha: str,
    jornada: str,
    domiciliario: str,
    total_despachados: int,
    entregados: int,
    devueltos: int,
    total_recaudado: float,
    total_esperado: float,
    diferencia: float,
    usuario_cierre: str,
) -> Tuple[bool, str]:
    """Sincroniza un cuadre de caja y liquidación con Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = _obtener_o_crear_hoja(
            spreadsheet,
            "Liquidaciones",
            ["Fecha Registro", "Fecha Operativa", "Jornada", "Domiciliario", "Despachados", "Entregados", "Devueltos", "Recaudado", "Esperado", "Diferencia", "Usuario Cierre"],
        )
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ws.append_row(
            [ahora, fecha, jornada, domiciliario, total_despachados, entregados, devueltos, total_recaudado, total_esperado, diferencia, usuario_cierre],
            value_input_option="USER_ENTERED",
        )
        return True, f"Liquidación de {domiciliario} sincronizada con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar liquidación: {str(e)}"


def sincronizar_todo_a_sheets() -> Tuple[bool, str, Dict[str, int]]:
    """
    Respaldo completo sin límites hacia Google Sheets.
    Protegido: nunca sobrescribe Google Sheets si la base local SQLite está vacía.
    """
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, f"Modo local activo: {err}", {"pedidos": 0, "devoluciones": 0, "inventario": 0}

    conn = get_connection()
    stats = {"pedidos": 0, "devoluciones": 0, "inventario": 0, "productos": 0, "clientes": 0}

    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM inventario")
        cnt_inv = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM pedidos")
        cnt_ped = cur.fetchone()[0]

        if cnt_inv == 0 and cnt_ped == 0:
            return False, "Protección activa: SQLite local vacío; se evitó sobrescribir Google Sheets.", stats

        df_prod = pd.read_sql_query(
            "SELECT sku, COALESCE(codigo_barras, '') as codigo_barras, nombre, COALESCE(categoria, '') as categoria, COALESCE(precio_venta, 0) as precio_venta FROM productos ORDER BY sku ASC",
            conn,
        )
        ws_prod = _obtener_o_crear_hoja(spreadsheet, "Productos", ["SKU", "Codigo_Barras", "Nombre", "Categoria", "Precio_Venta"])
        ws_prod.clear()
        ws_prod.append_row(["SKU", "Codigo_Barras", "Nombre", "Categoria", "Precio_Venta"])
        if not df_prod.empty:
            ws_prod.append_rows(_limpiar_filas_df(df_prod), value_input_option="USER_ENTERED")
        stats["productos"] = len(df_prod)

        df_inv = pd.read_sql_query(
            """SELECT i.sku, COALESCE(p.nombre, '') as producto, i.ubicacion_qr, i.lote,
                      COALESCE(i.fecha_vencimiento, '') as vencimiento, i.cantidad, i.cantidad_reservada,
                      (i.cantidad - i.cantidad_reservada) as disponible
               FROM inventario i
               LEFT JOIN productos p ON i.sku = p.sku
               ORDER BY i.sku ASC""",
            conn,
        )
        ws_inv = _obtener_o_crear_hoja(
            spreadsheet,
            "Inventario_Actual",
            ["SKU", "Producto", "Ubicación", "Lote", "Vencimiento", "Cantidad", "Reservado", "Disponible"],
        )
        ws_inv.clear()
        ws_inv.append_row(["SKU", "Producto", "Ubicación", "Lote", "Vencimiento", "Cantidad", "Reservado", "Disponible"])
        if not df_inv.empty:
            ws_inv.append_rows(_limpiar_filas_df(df_inv), value_input_option="USER_ENTERED")
        stats["inventario"] = len(df_inv)

        try:
            df_cli = pd.read_sql_query(
                "SELECT nombre, COALESCE(direccion, '') as direccion, COALESCE(telefono, '') as telefono, COALESCE(ultima_compra, '') as ultima_compra FROM clientes ORDER BY nombre ASC",
                conn,
            )
            ws_cli = _obtener_o_crear_hoja(spreadsheet, "Clientes", ["Nombre", "Direccion", "Telefono", "Ultima_Compra"])
            ws_cli.clear()
            ws_cli.append_row(["Nombre", "Direccion", "Telefono", "Ultima_Compra"])
            if not df_cli.empty:
                ws_cli.append_rows(_limpiar_filas_df(df_cli), value_input_option="USER_ENTERED")
            stats["clientes"] = len(df_cli)
        except Exception:
            pass

        df_ped = pd.read_sql_query(
            """SELECT fecha_creacion, numero_factura, cliente, COALESCE(direccion, '') as direccion,
                      COALESCE(telefono, '') as telefono, COALESCE(oleada, '') as despacho,
                      COALESCE(domiciliario, '') as domiciliario, total_unidades, valor_total,
                      COALESCE(metodo_pago, '') as metodo_pago, estado,
                      COALESCE(usuario_creacion, '') as usuario_creacion,
                      COALESCE(usuario_empaque, '') as usuario_empaque
               FROM pedidos ORDER BY fecha_creacion DESC""",
            conn,
        )
        headers_ped = ["Fecha", "Factura", "Cliente", "Direccion", "Telefono", "Despacho", "Domiciliario", "Unidades", "Valor", "Medio Pago", "Estado", "Usuario Creación", "Usuario Empaque"]
        ws_ped = _obtener_o_crear_hoja(spreadsheet, "Facturas", headers_ped)
        ws_ped.clear()
        ws_ped.append_row(headers_ped)
        if not df_ped.empty:
            ws_ped.append_rows(_limpiar_filas_df(df_ped), value_input_option="USER_ENTERED")
        stats["pedidos"] = len(df_ped)

        df_dev = pd.read_sql_query(
            """SELECT fecha_devolucion, numero_factura, sku, lote, cantidad, motivo,
                      COALESCE(domiciliario, '') as domiciliario, estado, COALESCE(usuario_revision, '') as usuario_revision
               FROM devoluciones ORDER BY id DESC""",
            conn,
        )
        headers_dev = ["Fecha", "Factura", "SKU", "Lote", "Cantidad", "Motivo", "Domiciliario", "Estado", "Usuario Revisión"]
        ws_dev = _obtener_o_crear_hoja(spreadsheet, "Devoluciones", headers_dev)
        ws_dev.clear()
        ws_dev.append_row(headers_dev)
        if not df_dev.empty:
            ws_dev.append_rows(_limpiar_filas_df(df_dev), value_input_option="USER_ENTERED")
        stats["devoluciones"] = len(df_dev)

        return True, "✅ Sincronización completa con Google Sheets exitosa.", stats

    except Exception as e:
        return False, f"Excepción durante sincronización completa: {str(e)}", stats
    finally:
        conn.close()


def restaurar_desde_sheets_si_vacio() -> Tuple[bool, str]:
    """Restaura automáticamente datos desde Google Sheets si SQLite local arrancó vacío."""
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM pedidos")
        total_pedidos = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM inventario")
        total_inv = cur.fetchone()[0]

        if total_pedidos > 0 or total_inv > 0:
            return False, "Base local con datos operativos activos; no requiere restauración."
    finally:
        conn.close()

    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, f"Sin conexión a Google Sheets para restaurar: {err}"

    conn = get_connection()
    restaurados = {"productos": 0, "inventario": 0, "clientes": 0, "facturas": 0, "devoluciones": 0}
    try:
        cur = conn.cursor()

        try:
            for r in spreadsheet.worksheet("Productos").get_all_records():
                sku = str(r.get("SKU", "")).strip()
                if sku:
                    cur.execute(
                        """INSERT OR IGNORE INTO productos (sku, codigo_barras, nombre, categoria, precio_venta)
                           VALUES (?, ?, ?, ?, ?)""",
                        (
                            sku,
                            str(r.get("Codigo_Barras", "")).strip(),
                            str(r.get("Nombre", "")).strip(),
                            str(r.get("Categoria", "")).strip(),
                            float(r.get("Precio_Venta") or 0),
                        ),
                    )
                    restaurados["productos"] += 1
        except Exception:
            pass

        try:
            for r in spreadsheet.worksheet("Inventario_Actual").get_all_records():
                sku = str(r.get("SKU", "")).strip()
                if sku:
                    cur.execute(
                        """INSERT OR IGNORE INTO inventario (sku, ubicacion_qr, lote, fecha_vencimiento, cantidad, cantidad_reservada)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (
                            sku,
                            str(r.get("Ubicación", "BODEGA")).strip() or "BODEGA",
                            str(r.get("Lote", "SIN-LOTE")).strip() or "SIN-LOTE",
                            str(r.get("Vencimiento", "")).strip() or None,
                            int(float(r.get("Cantidad") or 0)),
                            int(float(r.get("Reservado") or 0)),
                        ),
                    )
                    restaurados["inventario"] += 1
        except Exception:
            pass

        try:
            for r in spreadsheet.worksheet("Clientes").get_all_records():
                nombre = str(r.get("Nombre", "")).strip()
                if nombre:
                    cur.execute(
                        """INSERT OR IGNORE INTO clientes (nombre, direccion, telefono, ultima_compra)
                           VALUES (?, ?, ?, ?)""",
                        (
                            nombre,
                            str(r.get("Direccion", "")).strip(),
                            str(r.get("Telefono", "")).strip(),
                            str(r.get("Ultima_Compra", "")).strip(),
                        ),
                    )
                    restaurados["clientes"] += 1
        except Exception:
            pass

        try:
            for r in spreadsheet.worksheet("Facturas").get_all_records():
                num_fac = str(r.get("Factura", "")).strip()
                if num_fac:
                    domi = str(r.get("Domiciliario", "")).strip()
                    if domi:
                        cur.execute("INSERT OR IGNORE INTO domiciliarios (nombre, activo) VALUES (?, 1)", (domi,))
                    cur.execute(
                        """INSERT OR IGNORE INTO pedidos
                           (fecha_creacion, numero_factura, cliente, direccion, telefono, oleada, domiciliario,
                            total_unidades, valor_total, metodo_pago, estado, usuario_creacion, usuario_empaque)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            str(r.get("Fecha", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            num_fac,
                            str(r.get("Cliente", "")).strip(),
                            str(r.get("Direccion", "")).strip(),
                            str(r.get("Telefono", "")).strip(),
                            str(r.get("Despacho", "")).strip(),
                            domi,
                            int(float(r.get("Unidades") or 0)),
                            float(r.get("Valor") or 0),
                            str(r.get("Medio Pago", "")).strip(),
                            str(r.get("Estado", "PENDIENTE_PICKING")).strip(),
                            str(r.get("Usuario Creación", r.get("Usuario", ""))).strip(),
                            str(r.get("Usuario Empaque", "")).strip(),
                        ),
                    )
                    restaurados["facturas"] += 1
        except Exception:
            pass

        try:
            for r in spreadsheet.worksheet("Devoluciones").get_all_records():
                num_fac = str(r.get("Factura", "")).strip()
                sku = str(r.get("SKU", "")).strip()
                if num_fac and sku:
                    cur.execute(
                        """INSERT INTO devoluciones
                           (fecha_devolucion, numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, usuario_revision)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            str(r.get("Fecha", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            num_fac,
                            sku,
                            str(r.get("Lote", "")).strip(),
                            int(float(r.get("Cantidad") or 0)),
                            str(r.get("Motivo", "")).strip(),
                            str(r.get("Domiciliario", "")).strip(),
                            str(r.get("Estado", "EN_REVISION")).strip(),
                            str(r.get("Usuario Revisión", "")).strip(),
                        ),
                    )
                    restaurados["devoluciones"] += 1
        except Exception:
            pass

        conn.commit()
        return True, f"Restauración desde Google Sheets completada: {restaurados}"
    except Exception as e:
        conn.rollback()
        return False, f"Error restaurando desde Google Sheets: {str(e)}"
    finally:
        conn.close()
