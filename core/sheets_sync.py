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

FACTURAS_HEADERS = [
    "Fecha",
    "Factura",
    "Cliente",
    "Direccion",
    "Telefono",
    "Despacho",
    "Domiciliario",
    "Unidades",
    "Valor",
    "Medio Pago",
    "Estado",
    "Usuario Creación",
    "Usuario Empaque",
    "Jornada",
    "Fecha Entrega",
    "Responsable",
    "Fecha Actualización",
]

USUARIOS_HEADERS = [
    "usuario",
    "password",
    "nombre_completo",
    "estacion",
    "activo",
    "empresa",
]

USUARIOS_INICIALES = [
    ["admin_norma", "Norma2026*", "Norma Machado", "supervisor", "SI", "Distribuciones M&D"],
    ["facturacion1", "Md2026*", "Facturación 1", "facturacion", "SI", "Distribuciones M&D"],
    ["alistamiento1", "Md2026*", "Alistamiento 1", "preparacion", "SI", "Distribuciones M&D"],
    ["empaque1", "Md2026*", "Empaque 1", "empaque", "SI", "Distribuciones M&D"],
    ["domi_fernando", "1234", "Fernando", "domiciliario", "SI", "Distribuciones M&D"],
    ["domi_jonnier", "1234", "Jonnier", "domiciliario", "SI", "Distribuciones M&D"],
    ["domi_3", "1234", "Domicilio 3", "domiciliario", "SI", "Distribuciones M&D"],
    ["cierre1", "Md2026*", "Cierre 1", "cierre", "SI", "Distribuciones M&D"],
]

CONFIG_MODULOS_HEADERS = [
    "modulo_key",
    "nombre_visible",
    "habilitado",
]

CONFIG_MODULOS_INICIALES = [
    ["facturacion", "Facturación y Ruta", "SI"],
    ["preparacion", "Preparación de Pedidos", "SI"],
    ["empaque", "Verificación, Empaque y Foto", "SI"],
    ["domiciliario", "Ruta Domiciliarios", "SI"],
    ["cierre", "Recepción, Devoluciones y Cierre", "SI"],
    ["supervisor", "Supervisión General / Admin", "SI"],
]

BITACORA_HEADERS = [
    "fecha_hora",
    "factura",
    "estacion",
    "accion",
    "usuario",
    "nombre_responsable",
    "detalle",
]

GASTOS_DOMICILIOS_HEADERS = [
    "fecha_hora",
    "fecha_dia",
    "jornada",
    "domiciliario",
    "usuario",
    "nombre_responsable",
    "concepto",
    "valor",
    "lugar_factura",
    "medio_pago",
]


def get_spreadsheet_client():
    """Obtiene el cliente autenticado de Google Sheets de forma desacoplada y segura."""
    if not GSPREAD_AVAILABLE:
        return None, "Librerías gspread/google-auth no disponibles en el entorno."

    try:
        if "gcp_service_account" not in st.secrets:
            return None, "Google Sheets no configurado: Falta 'gcp_service_account' en Streamlit Secrets."

        spreadsheet_id = str(
            st.secrets.get("spreadsheet_id") or DEFAULT_SPREADSHEET_ID
        ).strip()
        if not spreadsheet_id:
            return None, "Falta 'spreadsheet_id' en Streamlit Secrets."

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
        ws = spreadsheet.add_worksheet(title=titulo, rows=2000, cols=max(15, len(encabezados) + 2))
        ws.append_row(encabezados, value_input_option="USER_ENTERED")
    return ws


def _limpiar_cache_sheets() -> None:
    """Invalida la caché de Streamlit tras escrituras en Google Sheets."""
    try:
        st.cache_data.clear()
    except Exception:
        pass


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
    direccion: str = "",
    telefono: str = "",
    jornada: str = "AM",
    usuario_empaque: str = "",
    fecha_entrega: str = "",
    responsable: str = "",
    fecha_hora: str = "",
    valor_abonado: float = 0.0,
    saldo_pendiente: float = 0.0,
) -> Tuple[bool, str]:
    """Sincroniza o actualiza el registro de una factura con Google Sheets alineado por encabezados."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    # Completar datos desde SQLite si no fueron pasados explícitamente
    fecha_creacion = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    usuario_creacion = usuario
    conn = get_connection()
    try:
        row_db = conn.execute(
            """SELECT fecha_creacion, direccion, telefono, jornada,
                      COALESCE(usuario_creacion, '') as usuario_creacion,
                      COALESCE(usuario_empaque, '') as usuario_empaque,
                      COALESCE(fecha_entrega, '') as fecha_entrega
               FROM pedidos WHERE numero_factura = ?""",
            (numero_factura,),
        ).fetchone()
        if row_db:
            fecha_creacion = row_db["fecha_creacion"] or fecha_creacion
            direccion = direccion or (row_db["direccion"] or "")
            telefono = telefono or (row_db["telefono"] or "")
            jornada = row_db["jornada"] or jornada
            usuario_creacion = row_db["usuario_creacion"] or usuario_creacion
            usuario_empaque = usuario_empaque or (row_db["usuario_empaque"] or "")
            fecha_entrega = fecha_entrega or (row_db["fecha_entrega"] or "")
    except Exception:
        pass
    finally:
        conn.close()

    try:
        ws = _obtener_o_crear_hoja(spreadsheet, "Facturas", FACTURAS_HEADERS)
        headers = ws.row_values(1) or list(FACTURAS_HEADERS)
        extras_faltantes = [
            h for h in ("Responsable", "Fecha Actualización", "Valor Abonado", "Saldo Pendiente")
            if h not in headers
        ]
        if extras_faltantes:
            headers = list(headers) + extras_faltantes
            end_hdr = gspread.utils.rowcol_to_a1(1, len(headers))
            ws.update(f"A1:{end_hdr}", [headers], value_input_option="USER_ENTERED")

        ahora_act = fecha_hora or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        resp_actual = responsable or ""
        if not resp_actual:
            try:
                resp_actual = str(
                    st.session_state.get("nombre_responsable")
                    or st.session_state.get("usuario_actual")
                    or usuario
                    or ""
                ).strip()
            except Exception:
                resp_actual = usuario

        valores_por_col = {
            "Fecha": fecha_creacion,
            "Factura": numero_factura,
            "Cliente": cliente,
            "Direccion": direccion,
            "Telefono": telefono,
            "Despacho": despacho,
            "Domiciliario": domiciliario,
            "Unidades": total_unidades,
            "Valor": valor_total,
            "Medio Pago": metodo_pago,
            "Estado": estado,
            "Usuario": usuario,
            "Usuario Creación": usuario_creacion,
            "Usuario Empaque": usuario_empaque or (usuario if estado in ("EN_RUTA", "ENTREGADO", "DEVUELTO") else ""),
            "Jornada": jornada,
            "Fecha Entrega": fecha_entrega,
            "Responsable": resp_actual,
            "Fecha Actualización": ahora_act,
            "Valor Abonado": float(valor_abonado or 0.0),
            "Saldo Pendiente": float(saldo_pendiente or 0.0),
        }
        fila = [valores_por_col.get(h, "") for h in headers]

        # Intentar actualizar en sitio si la factura ya existe en la hoja
        updated = False
        if "Factura" in headers:
            col_fac_idx = headers.index("Factura") + 1
            col_vals = ws.col_values(col_fac_idx)
            for idx in range(len(col_vals) - 1, 0, -1):
                if str(col_vals[idx]).strip().upper() == str(numero_factura).strip().upper():
                    row_num = idx + 1
                    end_col_letter = gspread.utils.rowcol_to_a1(row_num, len(headers))
                    ws.update(f"A{row_num}:{end_col_letter}", [fila], value_input_option="USER_ENTERED")
                    updated = True
                    break

        if not updated:
            ws.append_row(fila, value_input_option="USER_ENTERED")

        _limpiar_cache_sheets()
        return True, f"Factura {numero_factura} sincronizada con Google Sheets ({estado})."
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
        _limpiar_cache_sheets()
        return True, f"Devolución de {numero_factura} sincronizada con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar devolución: {str(e)}"


def sincronizar_novedad_a_sheets(
    domiciliario: str,
    jornada: str,
    numero_factura: str,
    cliente: str,
    direccion: str,
    telefono: str,
    tipo_novedad: str,
    detalle: str = "",
    minutos_transcurridos: int = 0,
    fecha_hora: str = "",
    fecha_dia: str = "",
) -> Tuple[bool, str]:
    """Sincroniza una novedad en ruta con Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        headers_nov = [
            "Fecha_Hora", "Fecha_Dia", "Domiciliario", "Jornada", "Factura",
            "Cliente", "Direccion", "Telefono", "Tipo_Novedad", "Detalle", "Minutos_Ruta",
        ]
        ws = _obtener_o_crear_hoja(spreadsheet, "Novedades_Ruta", headers_nov)
        ahora_full = fecha_hora or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ahora_dia = fecha_dia or ahora_full[:10]
        ws.append_row(
            [
                ahora_full,
                ahora_dia,
                domiciliario,
                jornada,
                numero_factura,
                cliente,
                direccion,
                telefono,
                tipo_novedad,
                detalle,
                minutos_transcurridos,
            ],
            value_input_option="USER_ENTERED",
        )
        _limpiar_cache_sheets()
        return True, f"Novedad de {numero_factura} sincronizada con Google Sheets."
    except Exception as e:
        return False, f"Error al sincronizar novedad: {str(e)}"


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
    stats: Dict[str, int] = {
        "pedidos": 0,
        "devoluciones": 0,
        "inventario": 0,
        "productos": 0,
        "clientes": 0,
        "novedades_ruta": 0,
        "liquidaciones": 0,
    }

    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM inventario")
        cnt_inv = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM pedidos")
        cnt_ped = cur.fetchone()[0]

        if cnt_inv == 0 and cnt_ped == 0:
            return False, "Protección activa: SQLite local vacío; se evitó sobrescribir Google Sheets.", stats

        try:
            df_prod = pd.read_sql_query(
                "SELECT sku, COALESCE(codigo_barras, '') as codigo_barras, nombre, COALESCE(categoria, '') as categoria, COALESCE(precio_unitario, 0) as precio_venta FROM productos ORDER BY sku ASC",
                conn,
            )
        except Exception:
            df_prod = pd.read_sql_query(
                "SELECT sku, COALESCE(codigo_barras, '') as codigo_barras, nombre, COALESCE(categoria, '') as categoria, 0 as precio_venta FROM productos ORDER BY sku ASC",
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
                "SELECT nombre, COALESCE(direccion, '') as direccion, COALESCE(telefono, '') as telefono, COALESCE(fecha_registro, '') as ultima_compra FROM clientes ORDER BY nombre ASC",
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
                      COALESCE(usuario_empaque, '') as usuario_empaque,
                      COALESCE(jornada, 'AM') as jornada,
                      COALESCE(fecha_entrega, '') as fecha_entrega
               FROM pedidos ORDER BY fecha_creacion DESC""",
            conn,
        )
        ws_ped = _obtener_o_crear_hoja(spreadsheet, "Facturas", FACTURAS_HEADERS)
        ws_ped.clear()
        ws_ped.append_row(FACTURAS_HEADERS)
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

        try:
            df_nov = pd.read_sql_query(
                """
                SELECT fecha_hora, fecha_dia, domiciliario, jornada, numero_factura,
                       cliente, COALESCE(direccion, '') as direccion, COALESCE(telefono, '') as telefono,
                       tipo_novedad, COALESCE(detalle, '') as detalle,
                       COALESCE(minutos_transcurridos, 0) as minutos_transcurridos
                FROM novedades_ruta
                ORDER BY id DESC
                """,
                conn,
            )
            headers_nov = [
                "Fecha_Hora", "Fecha_Dia", "Domiciliario", "Jornada", "Factura",
                "Cliente", "Direccion", "Telefono", "Tipo_Novedad", "Detalle", "Minutos_Ruta",
            ]
            ws_nov = _obtener_o_crear_hoja(spreadsheet, "Novedades_Ruta", headers_nov)
            ws_nov.clear()
            ws_nov.append_row(headers_nov)
            if not df_nov.empty:
                ws_nov.append_rows(_limpiar_filas_df(df_nov), value_input_option="USER_ENTERED")
            stats["novedades_ruta"] = len(df_nov)
        except Exception:
            pass

        try:
            df_liq = pd.read_sql_query(
                """SELECT fecha_hora, fecha, jornada, domiciliario, total_pedidos,
                          pedidos_entregados, pedidos_devueltos, total_recaudado,
                          total_esperado, diferencia, usuario_cierre
                   FROM liquidaciones_caja ORDER BY id DESC""",
                conn,
            )
            headers_liq = [
                "Fecha Registro", "Fecha Operativa", "Jornada", "Domiciliario",
                "Despachados", "Entregados", "Devueltos", "Recaudado",
                "Esperado", "Diferencia", "Usuario Cierre",
            ]
            ws_liq = _obtener_o_crear_hoja(spreadsheet, "Liquidaciones", headers_liq)
            ws_liq.clear()
            ws_liq.append_row(headers_liq)
            if not df_liq.empty:
                ws_liq.append_rows(_limpiar_filas_df(df_liq), value_input_option="USER_ENTERED")
            stats["liquidaciones"] = len(df_liq)
        except Exception:
            pass

        return True, "✅ Sincronización completa con Google Sheets exitosa.", stats

    except Exception as e:
        return False, f"Excepción durante sincronización completa: {str(e)}", stats
    finally:
        conn.close()


def restaurar_desde_sheets_si_vacio() -> Tuple[bool, str]:
    """
    Restaura automáticamente registros operativos desde Google Sheets si las tablas locales
    correspondientes (pedidos, inventario, devoluciones, novedades_ruta, liquidaciones_caja)
    arrancaron vacías, evitando duplicar datos.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        total_pedidos = cur.execute("SELECT COUNT(*) FROM pedidos").fetchone()[0]
        total_inv = cur.execute("SELECT COUNT(*) FROM inventario").fetchone()[0]
        total_dev = cur.execute("SELECT COUNT(*) FROM devoluciones").fetchone()[0]
        total_nov = cur.execute("SELECT COUNT(*) FROM novedades_ruta").fetchone()[0]
        total_liq = cur.execute("SELECT COUNT(*) FROM liquidaciones_caja").fetchone()[0]

        if total_pedidos > 0 and total_inv > 0:
            return False, "Base local con datos operativos activos; no requiere restauración."
    finally:
        conn.close()

    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, f"Sin conexión a Google Sheets para restaurar: {err}"

    conn = get_connection()
    restaurados = {
        "productos": 0,
        "inventario": 0,
        "clientes": 0,
        "facturas": 0,
        "devoluciones": 0,
        "novedades_ruta": 0,
        "liquidaciones": 0,
    }
    try:
        cur = conn.cursor()

        # 1. Productos & Inventario solo si inventario local está vacío
        if total_inv == 0:
            try:
                for r in spreadsheet.worksheet("Productos").get_all_records():
                    sku = str(r.get("SKU", "")).strip()
                    if sku:
                        cur.execute(
                            """INSERT OR IGNORE INTO productos (sku, codigo_barras, nombre, categoria, precio_unitario)
                               VALUES (?, ?, ?, ?, ?)""",
                            (
                                sku,
                                str(r.get("Codigo_Barras", "")).strip() or sku,
                                str(r.get("Nombre", "")).strip() or sku,
                                str(r.get("Categoria", "Medicamentos")).strip() or "Medicamentos",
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
                        ubic = str(r.get("Ubicación", r.get("Ubicacion", "LOC-A01-N1"))).strip() or "LOC-A01-N1"
                        cur.execute(
                            """INSERT OR IGNORE INTO ubicaciones (codigo_qr, zona, pasillo, nivel, descripcion)
                               VALUES (?, 'Bodega', 'P1', 'N1', 'Ubicación restaurada')""",
                            (ubic,),
                        )
                        cur.execute(
                            """INSERT OR IGNORE INTO inventario (sku, ubicacion_qr, lote, fecha_vencimiento, cantidad, cantidad_reservada)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (
                                sku,
                                ubic,
                                str(r.get("Lote", "SIN-LOTE")).strip() or "SIN-LOTE",
                                str(r.get("Vencimiento", "")).strip() or None,
                                int(float(r.get("Cantidad") or 0)),
                                int(float(r.get("Reservado") or 0)),
                            ),
                        )
                        restaurados["inventario"] += 1
            except Exception:
                pass

        # 2. Clientes (INSERT OR IGNORE evita duplicados)
        try:
            for r in spreadsheet.worksheet("Clientes").get_all_records():
                nombre = str(r.get("Nombre", "")).strip()
                if nombre:
                    cur.execute(
                        """INSERT OR IGNORE INTO clientes (nombre, direccion, telefono, fecha_registro)
                           VALUES (?, ?, ?, ?)""",
                        (
                            nombre,
                            str(r.get("Direccion", "")).strip(),
                            str(r.get("Telefono", "")).strip(),
                            str(r.get("Ultima_Compra", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        ),
                    )
                    restaurados["clientes"] += 1
        except Exception:
            pass

        # 3. Facturas / Pedidos solo si la tabla pedidos está vacía
        if total_pedidos == 0:
            try:
                for r in spreadsheet.worksheet("Facturas").get_all_records():
                    num_fac = str(r.get("Factura", "")).strip().upper()
                    if not num_fac:
                        continue
                    domi = str(r.get("Domiciliario", "")).strip()
                    if domi and domi not in ("Carlos Moto 1", "Juan Moto 2", "Andrea Furgón 1", "Pedro Moto 3"):
                        cur.execute(
                            "INSERT OR IGNORE INTO domiciliarios (nombre, telefono, vehiculo, activo) VALUES (?, '', 'Moto', 1)",
                            (domi,),
                        )
                    fecha_c = str(r.get("Fecha", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    cliente_r = str(r.get("Cliente", "")).strip() or "Cliente sin dato"
                    dir_r = str(r.get("Direccion", "")).strip()
                    tel_r = str(r.get("Telefono", "")).strip()
                    despacho_r = str(r.get("Despacho", "")).strip() or "Despacho 1"
                    try:
                        uds_r = int(float(r.get("Unidades") or 0))
                    except Exception:
                        uds_r = 0
                    try:
                        val_r = float(str(r.get("Valor") or 0).replace("$", "").replace(",", ""))
                    except Exception:
                        val_r = 0.0
                    pago_r = str(r.get("Medio Pago", "EFECTIVO")).strip() or "EFECTIVO"
                    estado_r = str(r.get("Estado", "FACTURADO")).strip().upper() or "FACTURADO"
                    usr_c = str(r.get("Usuario Creación", r.get("Usuario", ""))).strip()
                    usr_e = str(r.get("Usuario Empaque", "")).strip()
                    jor_r = str(r.get("Jornada", "AM")).strip().upper() or "AM"
                    fecha_ent_r = str(r.get("Fecha Entrega", "")).strip() or None

                    cur.execute(
                        """INSERT INTO pedidos
                           (fecha_creacion, numero_factura, cliente, direccion, telefono, oleada, domiciliario,
                            total_unidades, valor_total, metodo_pago, estado, usuario_creacion, usuario_empaque,
                            jornada, fecha_entrega)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(numero_factura) DO UPDATE SET
                               estado = excluded.estado,
                               domiciliario = CASE WHEN excluded.domiciliario != '' THEN excluded.domiciliario ELSE pedidos.domiciliario END,
                               usuario_empaque = CASE WHEN excluded.usuario_empaque != '' THEN excluded.usuario_empaque ELSE pedidos.usuario_empaque END,
                               fecha_entrega = COALESCE(excluded.fecha_entrega, pedidos.fecha_entrega)""",
                        (
                            fecha_c,
                            num_fac,
                            cliente_r,
                            dir_r,
                            tel_r,
                            despacho_r,
                            domi,
                            uds_r,
                            val_r,
                            pago_r,
                            estado_r,
                            usr_c,
                            usr_e,
                            jor_r,
                            fecha_ent_r,
                        ),
                    )
                    restaurados["facturas"] += 1
            except Exception:
                pass

        # 4. Devoluciones solo si está vacía
        if total_dev == 0:
            try:
                for r in spreadsheet.worksheet("Devoluciones").get_all_records():
                    num_fac = str(r.get("Factura", "")).strip().upper()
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
                                str(r.get("Lote", "SIN-LOTE")).strip() or "SIN-LOTE",
                                int(float(r.get("Cantidad") or 1)),
                                str(r.get("Motivo", "Otro")).strip() or "Otro",
                                str(r.get("Domiciliario", "")).strip(),
                                str(r.get("Estado", "EN_REVISION")).strip() or "EN_REVISION",
                                str(r.get("Usuario Revisión", "")).strip(),
                            ),
                        )
                        restaurados["devoluciones"] += 1
            except Exception:
                pass

        # 5. Novedades de ruta solo si está vacía
        if total_nov == 0:
            try:
                for r in spreadsheet.worksheet("Novedades_Ruta").get_all_records():
                    domi_n = str(r.get("Domiciliario", "")).strip()
                    tipo_n = str(r.get("Tipo_Novedad", "")).strip()
                    if domi_n and tipo_n:
                        fh = str(r.get("Fecha_Hora", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        fd = str(r.get("Fecha_Dia", "")).strip() or fh[:10]
                        cur.execute(
                            """INSERT INTO novedades_ruta
                               (numero_factura, cliente, direccion, telefono, domiciliario, jornada,
                                tipo_novedad, detalle, minutos_transcurridos, fecha_hora, fecha_dia)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                            (
                                str(r.get("Factura", "SIN-FACTURA")).strip() or "SIN-FACTURA",
                                str(r.get("Cliente", "Cliente sin dato")).strip() or "Cliente sin dato",
                                str(r.get("Direccion", "")).strip(),
                                str(r.get("Telefono", "")).strip(),
                                domi_n,
                                str(r.get("Jornada", "AM")).strip() or "AM",
                                tipo_n,
                                str(r.get("Detalle", "")).strip(),
                                int(float(r.get("Minutos_Ruta") or 0)),
                                fh,
                                fd,
                            ),
                        )
                        restaurados["novedades_ruta"] += 1
            except Exception:
                pass

        # 6. Liquidaciones solo si está vacía
        if total_liq == 0:
            try:
                for r in spreadsheet.worksheet("Liquidaciones").get_all_records():
                    domi_l = str(r.get("Domiciliario", "")).strip()
                    if domi_l:
                        cur.execute(
                            """INSERT INTO liquidaciones_caja
                               (fecha, jornada, domiciliario, usuario_cierre, total_pedidos,
                                pedidos_entregados, pedidos_devueltos, efectivo_declarado,
                                transferencias_declaradas, recibos_caja_declarados,
                                total_recaudado, total_esperado, diferencia, cuadre_ok, fecha_hora, observaciones)
                               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, 'Restaurado desde Sheets')""",
                            (
                                str(r.get("Fecha Operativa", "")).strip() or datetime.now().strftime("%Y-%m-%d"),
                                str(r.get("Jornada", "AM")).strip() or "AM",
                                domi_l,
                                str(r.get("Usuario Cierre", "Sistema")).strip() or "Sistema",
                                int(float(r.get("Despachados") or 0)),
                                int(float(r.get("Entregados") or 0)),
                                int(float(r.get("Devueltos") or 0)),
                                float(r.get("Recaudado") or 0),
                                float(r.get("Esperado") or 0),
                                float(r.get("Diferencia") or 0),
                                1 if abs(float(r.get("Diferencia") or 0)) < 0.01 else 0,
                                str(r.get("Fecha Registro", "")).strip() or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            ),
                        )
                        restaurados["liquidaciones"] += 1
            except Exception:
                pass

        conn.commit()
        return True, f"Restauración desde Google Sheets completada: {restaurados}"
    except Exception as e:
        conn.rollback()
        return False, f"Error restaurando desde Google Sheets: {str(e)}"
    finally:
        conn.close()



# ==============================================================================
# AUTO-INICIALIZACIÓN, CONFIGURACIÓN MODULAR Y BITÁCORA DE MOVIMIENTOS
# ==============================================================================

def _asegurar_hoja_con_semilla(
    spreadsheet,
    titulo: str,
    encabezados: List[str],
    filas_iniciales: Optional[List[List[Any]]] = None,
) -> None:
    """Crea la pestaña si no existe y escribe encabezados + filas semilla si la fila 1 está vacía."""
    try:
        ws = spreadsheet.worksheet(titulo)
    except Exception:
        ws = spreadsheet.add_worksheet(
            title=titulo,
            rows=2000,
            cols=max(12, len(encabezados) + 2),
        )
        ws.append_row(encabezados, value_input_option="USER_ENTERED")
        if filas_iniciales:
            ws.append_rows(filas_iniciales, value_input_option="USER_ENTERED")
        return

    fila1 = ws.row_values(1)
    if not fila1:
        ws.append_row(encabezados, value_input_option="USER_ENTERED")
        if filas_iniciales:
            ws.append_rows(filas_iniciales, value_input_option="USER_ENTERED")


def inicializar_estructura_sheets() -> Tuple[bool, str]:
    """Verifica y auto-inicializa Usuarios, Config_Modulos y Bitacora_Movimientos en Google Sheets."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        _asegurar_hoja_con_semilla(
            spreadsheet,
            "Usuarios",
            USUARIOS_HEADERS,
            USUARIOS_INICIALES,
        )
        # Limpieza automática de fila heredada domi_carlos / Carlos (Domiciliario) y respaldo de domiciliarios reales
        try:
            ws_u = spreadsheet.worksheet("Usuarios")
            recs_u = ws_u.get_all_records()
            filas_a_borrar = []
            usuarios_existentes = set()
            for idx_r, r_u in enumerate(recs_u, start=2):
                u_key = str(r_u.get("usuario", "")).strip().lower()
                n_key = str(r_u.get("nombre_completo", "")).strip().lower()
                if u_key == "domi_carlos" or n_key in ("carlos (domiciliario)", "carlos"):
                    filas_a_borrar.append(idx_r)
                elif u_key:
                    usuarios_existentes.add(u_key)
            for row_idx in reversed(filas_a_borrar):
                ws_u.delete_rows(row_idx)
            faltantes_domi = [
                fila for fila in USUARIOS_INICIALES
                if fila[3] == "domiciliario" and fila[0].lower() not in usuarios_existentes
            ]
            if faltantes_domi:
                ws_u.append_rows(faltantes_domi, value_input_option="USER_ENTERED")
            if filas_a_borrar or faltantes_domi:
                leer_usuarios_sheets.clear()
        except Exception:
            pass
        _asegurar_hoja_con_semilla(
            spreadsheet,
            "Config_Modulos",
            CONFIG_MODULOS_HEADERS,
            CONFIG_MODULOS_INICIALES,
        )
        _asegurar_hoja_con_semilla(
            spreadsheet,
            "Bitacora_Movimientos",
            BITACORA_HEADERS,
            None,
        )
        _asegurar_hoja_con_semilla(
            spreadsheet,
            "Gastos_Domicilios",
            GASTOS_DOMICILIOS_HEADERS,
            None,
        )
        return True, "Estructura de Google Sheets verificada e inicializada."
    except Exception as e:
        return False, f"Error inicializando estructura en Google Sheets: {str(e)}"


@st.cache_data(ttl=20, show_spinner=False)
def leer_facturas_sheets() -> List[Dict[str, Any]]:
    """Lee la hoja Facturas desde Google Sheets con caché corta para el pool y supervisión."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return []
    try:
        vals = spreadsheet.worksheet("Facturas").get_all_values()
        if not vals or len(vals) < 2:
            return []
        headers = [str(h or "").strip() for h in vals[0]]
        registros: List[Dict[str, Any]] = []
        for row in vals[1:]:
            if not any(str(c or "").strip() for c in row):
                continue
            item: Dict[str, Any] = {}
            for idx, h in enumerate(headers):
                if h:
                    item[h] = row[idx] if idx < len(row) else ""
            registros.append(item)
        return registros
    except Exception:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def leer_usuarios_sheets() -> List[Dict[str, Any]]:
    """Lee la pestaña Usuarios desde Google Sheets con caché de 60 segundos."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return []
    try:
        ws = spreadsheet.worksheet("Usuarios")
        registros = ws.get_all_records()
        resultado: List[Dict[str, Any]] = []
        for r in registros:
            usr = str(r.get("usuario", "")).strip()
            if not usr:
                continue
            resultado.append({
                "usuario": usr,
                "password": str(r.get("password", "")).strip(),
                "nombre_completo": str(r.get("nombre_completo", "")).strip() or usr,
                "estacion": str(r.get("estacion", "")).strip().lower(),
                "activo": str(r.get("activo", "SI")).strip().upper(),
                "empresa": str(r.get("empresa", "Distribuciones M&D")).strip(),
            })
        return resultado
    except Exception:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def leer_config_modulos_sheets() -> List[Dict[str, Any]]:
    """Lee la pestaña Config_Modulos desde Google Sheets con caché de 60 segundos."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return []
    try:
        ws = spreadsheet.worksheet("Config_Modulos")
        registros = ws.get_all_records()
        resultado: List[Dict[str, Any]] = []
        for r in registros:
            key = str(r.get("modulo_key", "")).strip().lower()
            if not key:
                continue
            resultado.append({
                "modulo_key": key,
                "nombre_visible": str(r.get("nombre_visible", key)).strip(),
                "habilitado": str(r.get("habilitado", "SI")).strip().upper(),
            })
        return resultado
    except Exception:
        return []


@st.cache_data(ttl=60, show_spinner=False)
def leer_bitacora_movimientos_sheets() -> List[Dict[str, Any]]:
    """Lee la pestaña Bitacora_Movimientos desde Google Sheets con caché de 60 segundos."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return []
    try:
        ws = spreadsheet.worksheet("Bitacora_Movimientos")
        registros = ws.get_all_records()
        return [dict(r) for r in registros if any(str(v).strip() for v in r.values())]
    except Exception:
        return []


def modulo_esta_habilitado(modulo_key: str) -> bool:
    """Verifica si un módulo está habilitado ('SI') en Config_Modulos. Si no hay conexión, permite acceso."""
    clave = (modulo_key or "").strip().lower()
    if not clave:
        return True
    modulos = leer_config_modulos_sheets()
    if not modulos:
        return True
    for m in modulos:
        if m["modulo_key"] == clave:
            return m["habilitado"] == "SI"
    return True


def crear_usuario_sheets(
    usuario: str,
    password: str,
    nombre_completo: str,
    estacion: str,
    activo: str = "SI",
    empresa: str = "Distribuciones M&D",
) -> Tuple[bool, str]:
    """Crea un nuevo usuario directamente en la pestaña Usuarios de Google Sheets."""
    usr = (usuario or "").strip()
    pwd = (password or "").strip()
    nom = (nombre_completo or "").strip() or usr
    est = (estacion or "").strip().lower()
    act = "SI" if (activo or "SI").strip().upper() == "SI" else "NO"
    emp = (empresa or "Distribuciones M&D").strip()

    if not usr or not pwd or not est:
        return False, "Usuario, contraseña y estación son obligatorios."

    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        _asegurar_hoja_con_semilla(spreadsheet, "Usuarios", USUARIOS_HEADERS, USUARIOS_INICIALES)
        ws = spreadsheet.worksheet("Usuarios")
        existentes = ws.get_all_records()
        for r in existentes:
            if str(r.get("usuario", "")).strip().lower() == usr.lower():
                return False, f"El usuario '{usr}' ya existe en Google Sheets."

        ws.append_row([usr, pwd, nom, est, act, emp], value_input_option="USER_ENTERED")
        leer_usuarios_sheets.clear()
        return True, f"Usuario '{usr}' creado exitosamente."
    except Exception as e:
        return False, f"Error creando usuario en Google Sheets: {str(e)}"


def actualizar_estado_usuario_sheets(usuario: str, activo: str) -> Tuple[bool, str]:
    """Activa ('SI') o desactiva ('NO') un usuario en la pestaña Usuarios de Google Sheets."""
    usr = (usuario or "").strip()
    nuevo_estado = "SI" if (activo or "").strip().upper() == "SI" else "NO"
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = spreadsheet.worksheet("Usuarios")
        headers = ws.row_values(1) or USUARIOS_HEADERS
        col_usr = headers.index("usuario") + 1
        col_act = headers.index("activo") + 1
        col_vals = ws.col_values(col_usr)
        for idx in range(1, len(col_vals)):
            if str(col_vals[idx]).strip().lower() == usr.lower():
                ws.update_cell(idx + 1, col_act, nuevo_estado)
                leer_usuarios_sheets.clear()
                return True, f"Usuario '{usr}' actualizado a activo={nuevo_estado}."
        return False, f"Usuario '{usr}' no encontrado."
    except Exception as e:
        return False, f"Error actualizando usuario: {str(e)}"


def actualizar_estado_modulo_sheets(modulo_key: str, habilitado: str) -> Tuple[bool, str]:
    """Habilita ('SI') o deshabilita ('NO') un módulo en Config_Modulos de Google Sheets."""
    clave = (modulo_key or "").strip().lower()
    nuevo_estado = "SI" if (habilitado or "").strip().upper() == "SI" else "NO"
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    try:
        ws = spreadsheet.worksheet("Config_Modulos")
        headers = ws.row_values(1) or CONFIG_MODULOS_HEADERS
        col_key = headers.index("modulo_key") + 1
        col_hab = headers.index("habilitado") + 1
        col_vals = ws.col_values(col_key)
        for idx in range(1, len(col_vals)):
            if str(col_vals[idx]).strip().lower() == clave:
                ws.update_cell(idx + 1, col_hab, nuevo_estado)
                leer_config_modulos_sheets.clear()
                return True, f"Módulo '{clave}' actualizado a habilitado={nuevo_estado}."
        return False, f"Módulo '{clave}' no encontrado."
    except Exception as e:
        return False, f"Error actualizando módulo: {str(e)}"


def registrar_bitacora_movimiento(
    factura: str,
    estacion: str,
    accion: str,
    detalle: str = "",
    usuario: str = "",
    nombre_responsable: str = "",
) -> Tuple[bool, str]:
    """Agrega una fila en Bitacora_Movimientos con trazabilidad del responsable."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return False, err or "Google Sheets no disponible."

    usr = (usuario or "").strip()
    resp = (nombre_responsable or "").strip()
    try:
        if not usr:
            usr = str(st.session_state.get("usuario_actual") or st.session_state.get("usuario_activo") or "Sistema").strip()
        if not resp:
            resp = str(st.session_state.get("nombre_responsable") or usr).strip()
    except Exception:
        if not usr:
            usr = "Sistema"
        if not resp:
            resp = usr

    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        ws = _obtener_o_crear_hoja(spreadsheet, "Bitacora_Movimientos", BITACORA_HEADERS)
        ws.append_row(
            [ahora, str(factura or "").strip(), str(estacion or "").strip(), str(accion or "").strip(), usr, resp, str(detalle or "").strip()],
            value_input_option="USER_ENTERED",
        )
        _limpiar_cache_sheets()
        return True, "Movimiento registrado en Bitacora_Movimientos."
    except Exception as e:
        return False, f"Error registrando en Bitacora_Movimientos: {str(e)}"


DOMICILIARIOS_REALES_BASE: List[str] = ["Fernando", "Jonnier", "Domicilio 3"]


def obtener_domiciliarios_activos_sheets() -> List[str]:
    """Retorna la lista de domiciliarios activos desde Usuarios (Fernando, Jonnier y Domicilio 3)."""
    nombres: List[str] = []
    vistos = set()
    for u in leer_usuarios_sheets():
        usr_k = str(u.get("usuario") or "").strip().lower()
        nom = (u.get("nombre_completo") or u.get("usuario") or "").strip()
        if usr_k == "domi_carlos" or nom.lower() in ("carlos (domiciliario)", "carlos"):
            continue
        if u.get("estacion") == "domiciliario" and u.get("activo") == "SI":
            if nom and nom.lower() not in vistos:
                nombres.append(nom)
                vistos.add(nom.lower())

    for base_nom in DOMICILIARIOS_REALES_BASE:
        if base_nom.lower() not in vistos:
            nombres.append(base_nom)
            vistos.add(base_nom.lower())

    return nombres


@st.cache_data(ttl=60, show_spinner=False)
def leer_gastos_domicilios_sheets() -> List[Dict[str, Any]]:
    """Lee la pestaña Gastos_Domicilios desde Google Sheets con caché de 60 segundos."""
    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return []
    try:
        ws = spreadsheet.worksheet("Gastos_Domicilios")
        registros = ws.get_all_records()
        return [dict(r) for r in registros if any(str(v).strip() for v in r.values())]
    except Exception:
        return []


def registrar_gasto_domicilio_sheets(
    concepto: str,
    valor: float,
    lugar_factura: str = "",
    medio_pago: str = "Efectivo",
    jornada: str = "AM",
    domiciliario: str = "",
    usuario: str = "",
    nombre_responsable: str = "",
) -> Tuple[bool, str]:
    """Registra una compra externa / gasto de caja en Gastos_Domicilios y Bitacora_Movimientos."""
    conc = (concepto or "").strip()
    val = float(valor or 0.0)
    if not conc or val <= 0:
        return False, "Concepto y valor mayor a 0 son obligatorios."

    ahora_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ahora_dia = ahora_full[:10]
    domi = (domiciliario or nombre_responsable or usuario or "").strip()
    usr = (usuario or domi or "Sistema").strip()
    resp = (nombre_responsable or domi or usr).strip()
    lug = (lugar_factura or "").strip()
    mp = (medio_pago or "Efectivo").strip()

    # Evitar duplicados en reintentos rápidos (mismo gasto en los últimos 60s)
    try:
        conn_dup = get_connection()
        dup_row = conn_dup.execute(
            """SELECT fecha_hora FROM gastos_domicilios
               WHERE fecha_dia = ? AND UPPER(COALESCE(jornada, '')) = UPPER(?)
                 AND UPPER(COALESCE(domiciliario, '')) = UPPER(?)
                 AND UPPER(TRIM(concepto)) = UPPER(?) AND ABS(COALESCE(valor, 0) - ?) < 0.01
                 AND UPPER(COALESCE(lugar_factura, '')) = UPPER(?)
                 AND UPPER(COALESCE(medio_pago, '')) = UPPER(?)
               ORDER BY id DESC LIMIT 1""",
            (ahora_dia, jornada, domi, conc, val, lug, mp),
        ).fetchone()
        conn_dup.close()
        if dup_row and dup_row[0]:
            try:
                dt_prev = datetime.strptime(str(dup_row[0])[:19], "%Y-%m-%d %H:%M:%S")
                if abs((datetime.now() - dt_prev).total_seconds()) < 60:
                    return True, "Gasto ya registrado recientemente (duplicado evitado)."
            except Exception:
                pass
    except Exception:
        pass

    # Guardar respaldo local en SQLite
    try:
        conn = get_connection()
        conn.execute(
            """INSERT INTO gastos_domicilios
               (fecha_hora, fecha_dia, jornada, domiciliario, usuario, nombre_responsable, concepto, valor, lugar_factura, medio_pago)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ahora_full, ahora_dia, jornada, domi, usr, resp, conc, val, lug, mp),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

    spreadsheet, err = get_spreadsheet_client()
    if err or spreadsheet is None:
        return True, "Gasto guardado localmente (pendiente sincronizar con Google Sheets)."

    try:
        ws = _obtener_o_crear_hoja(spreadsheet, "Gastos_Domicilios", GASTOS_DOMICILIOS_HEADERS)
        ws.append_row(
            [ahora_full, ahora_dia, jornada, domi, usr, resp, conc, val, lug, mp],
            value_input_option="USER_ENTERED",
        )
        registrar_bitacora_movimiento(
            factura=lug or "GASTO-CAJA",
            estacion="domiciliario",
            accion="COMPRA_EXTERNA",
            detalle=f"Jornada {jornada} | {conc} | ${val:,.0f} ({mp})" + (f" | {lug}" if lug else ""),
            usuario=usr,
            nombre_responsable=resp,
        )
        _limpiar_cache_sheets()
        return True, f"Compra externa '{conc}' (${val:,.0f}) registrada en Google Sheets."
    except Exception as e:
        return False, f"Error registrando gasto en Google Sheets: {str(e)}"
