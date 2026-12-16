from __future__ import annotations

import os
from io import BytesIO
from datetime import datetime, timedelta
from typing import Optional, Tuple, Dict, Any, List
from PIL import Image, ImageOps
import pandas as pd
import streamlit as st

from core.database import get_connection
from core.sheets_sync import (
    sincronizar_movimiento_a_sheets,
    sincronizar_devolucion_a_sheets,
    sincronizar_liquidacion_a_sheets,
    registrar_bitacora_movimiento,
)
from core.scan_engine import ScanEngine

try:
    from pyzbar.pyzbar import decode as pyzbar_decode
    PYZBAR_AVAILABLE = True
except Exception:
    PYZBAR_AVAILABLE = False


def decodificar_imagen_automatica(image_bytes: bytes) -> Optional[str]:
    """
    Decodifica códigos de barras 1D/QR desde foto capturada con celular,
    probando rotaciones (0, 90, 180, 270) y autocontraste.
    """
    if not PYZBAR_AVAILABLE or not image_bytes:
        return None

    try:
        img = Image.open(BytesIO(image_bytes))
        img = ImageOps.exif_transpose(img).convert("L")
        img_contrast = ImageOps.autocontrast(img)

        for base_img in (img, img_contrast):
            for angle in (0, 90, 180, 270):
                rotated = base_img.rotate(angle, expand=True) if angle else base_img
                results = pyzbar_decode(rotated)
                if results:
                    raw = results[0].data.decode("utf-8", errors="ignore").strip()
                    if raw:
                        return raw
    except Exception:
        return None

    return None


def registrar_ingreso_compra(
    codigo_o_sku: str,
    lote: str,
    fecha_vencimiento: Optional[str],
    cantidad: int,
    ubicacion: str,
    usuario: str,
    nombre_producto: Optional[str] = None,
    sonido_activo: bool = True,
) -> Tuple[bool, str]:
    """
    Recepción, Devoluciones y Cierre (Ingreso de Compras):
    Ingreso formal de compras con código, lote, fecha de vencimiento y ubicación.
    Suma al stock disponible en inventario con seguimiento FEFO.
    """
    codigo_clean = str(codigo_o_sku).strip()
    lote_clean = (str(lote).strip().upper()) or "LOT-COMPRA"
    ubicacion_clean = (str(ubicacion).strip().upper()) or "LOC-REC-01"
    venc_clean = (str(fecha_vencimiento).strip()) if fecha_vencimiento else None

    if not codigo_clean:
        return False, "El código o SKU del producto no puede estar vacío."
    if cantidad <= 0:
        return False, "La cantidad ingresada debe ser mayor a 0."

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # 1. Asegurar que la ubicación exista
        cursor.execute(
            """INSERT OR IGNORE INTO ubicaciones (codigo_qr, zona, pasillo, nivel, descripcion)
               VALUES (?, ?, ?, ?, ?)""",
            (ubicacion_clean, "Recepción", "Compras", "N1", "Ubicación operativa"),
        )

        # 2. Buscar o crear el producto en el catálogo
        prod = cursor.execute(
            "SELECT sku, nombre FROM productos WHERE codigo_barras = ? OR sku = ?",
            (codigo_clean, codigo_clean),
        ).fetchone()

        if prod:
            sku = prod["sku"]
            nombre = prod["nombre"]
        else:
            sufijo = codigo_clean[-6:] if len(codigo_clean) >= 6 else codigo_clean
            sku = f"SKU-{sufijo}"
            nombre = nombre_producto.strip() if nombre_producto else f"Producto {codigo_clean}"
            cursor.execute(
                """INSERT OR IGNORE INTO productos (sku, codigo_barras, nombre, categoria, unidad, precio_unitario)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (sku, codigo_clean, nombre, "General", "UND", 10000.0),
            )

        # 3. Sumar o crear registro en inventario con su lote y vencimiento
        inv = cursor.execute(
            """SELECT id, cantidad FROM inventario
               WHERE sku = ? AND lote = ? AND ubicacion_qr = ?""",
            (sku, lote_clean, ubicacion_clean),
        ).fetchone()

        if inv:
            nueva_cant = int(inv["cantidad"]) + int(cantidad)
            cursor.execute(
                """UPDATE inventario
                   SET cantidad = ?, fecha_vencimiento = COALESCE(?, fecha_vencimiento)
                   WHERE id = ?""",
                (nueva_cant, venc_clean, inv["id"]),
            )
        else:
            nueva_cant = int(cantidad)
            cursor.execute(
                """INSERT INTO inventario (sku, lote, ubicacion_qr, fecha_vencimiento, cantidad, cantidad_reservada)
                   VALUES (?, ?, ?, ?, ?, 0)""",
                (sku, lote_clean, ubicacion_clean, venc_clean, nueva_cant),
            )

        # 4. Registrar movimiento contable
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cursor.execute(
            """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (ahora, usuario, "ENTRADA_COMPRA", sku, ubicacion_clean, lote_clean, cantidad, f"Ingreso compra: {nombre}"),
        )

        conn.commit()

        # Auditoría de escaneo y feedback sonoro
        ScanEngine.log_event(
            usuario,
            "RECEPCION_COMPRA",
            codigo_clean,
            "PRODUCTO",
            "OK",
            f"Ingreso compra +{cantidad} ({sku}) lote {lote_clean} vto {venc_clean}",
        )
        ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)

        # Sincronización desacoplada a Sheets
        sincronizar_movimiento_a_sheets(
            usuario=usuario,
            tipo_movimiento="COMPRA",
            sku=sku,
            ubicacion=ubicacion_clean,
            lote=lote_clean,
            cantidad=cantidad,
            detalle=f"Entrada compra lote {lote_clean}",
        )

        return True, f"✅ Ingreso exitoso: +{cantidad} UND de {nombre} (Lote: {lote_clean}, Vence: {venc_clean or 'N/A'}) en {ubicacion_clean}. Total en lote: {nueva_cant} UND."

    except Exception as e:
        conn.rollback()
        return False, f"Error al registrar compra: {str(e)}"
    finally:
        conn.close()


def consultar_inventario_fefo() -> pd.DataFrame:
    """Retorna inventario completo ordenado por vencimiento (FEFO) con cálculo de disponible."""
    conn = get_connection()
    try:
        query = """
        SELECT
            i.id,
            i.sku AS SKU,
            COALESCE(p.nombre, 'Producto ' || i.sku) AS Producto,
            COALESCE(p.categoria, 'General') AS Categoria,
            i.ubicacion_qr AS Ubicacion,
            COALESCE(i.lote, 'SIN-LOTE') AS Lote,
            COALESCE(i.fecha_vencimiento, 'SIN-VENC') AS Vencimiento,
            i.cantidad AS Stock_Total,
            i.cantidad_reservada AS Reservado,
            (i.cantidad - i.cantidad_reservada) AS Disponible
        FROM inventario i
        LEFT JOIN productos p ON i.sku = p.sku
        ORDER BY
            CASE WHEN i.fecha_vencimiento IS NULL OR i.fecha_vencimiento = '' THEN 1 ELSE 0 END,
            date(i.fecha_vencimiento) ASC,
            i.sku ASC
        """
        df = pd.read_sql_query(query, conn)
        return df
    finally:
        conn.close()


def obtener_ranking_mas_vendidos() -> pd.DataFrame:
    """
    Calcula el ranking de productos más vendidos (unidades vendidas, rotación y stock actual)
    para facilitar la toma de decisiones de surtido en compras.
    """
    conn = get_connection()
    try:
        query = """
        SELECT
            pi.sku AS SKU,
            COALESCE(p.nombre, 'Producto ' || pi.sku) AS Producto,
            COALESCE(p.categoria, 'General') AS Categoria,
            SUM(pi.cantidad_solicitada) AS Unidades_Vendidas,
            COUNT(DISTINCT pi.numero_factura) AS Total_Despachos,
            COALESCE(
                (SELECT SUM(inv.cantidad - inv.cantidad_reservada) FROM inventario inv WHERE inv.sku = pi.sku),
                0
            ) AS Stock_Disponible,
            CASE
                WHEN COALESCE((SELECT SUM(inv.cantidad) FROM inventario inv WHERE inv.sku = pi.sku), 0) = 0 THEN '🔴 Agotado'
                WHEN COALESCE((SELECT SUM(inv.cantidad - inv.cantidad_reservada) FROM inventario inv WHERE inv.sku = pi.sku), 0) <= 15 THEN '🟡 Stock Bajo'
                ELSE '🟢 Stock Adecuado'
            END AS Nivel_Rotacion
        FROM pedido_items pi
        JOIN pedidos ped ON pi.numero_factura = ped.numero_factura
        LEFT JOIN productos p ON pi.sku = p.sku
        WHERE ped.estado IN ('PICKED', 'EN_RUTA', 'ENTREGADO', 'FACTURADO')
        GROUP BY pi.sku
        ORDER BY Unidades_Vendidas DESC, Total_Despachos DESC
        LIMIT 20
        """
        df = pd.read_sql_query(query, conn)
        return df
    finally:
        conn.close()


def procesar_devolucion_revision(
    devolucion_id: int,
    accion: str,
    usuario: str,
    ubicacion_reintegro: str = "LOC-A01-N1",
    observaciones: str = "",
) -> Tuple[bool, str]:
    """
    Bandeja de Revisión de Devoluciones:
    Los pedidos devueltos entran a revisión y NO están disponibles en stock hasta ser dictaminados.
    Al presionar APROBAR, las unidades se reintegran de inmediato y de forma automática
    al stock disponible en inventario.
    """
    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT * FROM devoluciones WHERE id = ?", (devolucion_id,))
        dev = cursor.fetchone()
        if not dev:
            return False, "Registro de devolución no encontrado."

        if dev["estado"] != "EN_REVISION":
            return False, f"Esta devolución ya fue dictaminada previamente con estado {dev['estado']}."

        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if accion == "APROBAR":
            sku = dev["sku"]
            lote = dev["lote"] or "LOT-DEV"
            cant = int(dev["cantidad"])

            # Asegurar ubicación de reintegro en el catálogo
            cursor.execute(
                """INSERT OR IGNORE INTO ubicaciones (codigo_qr, zona, pasillo, nivel, descripcion)
                   VALUES (?, ?, ?, ?, ?)""",
                (ubicacion_reintegro, "Almacenamiento", "Reintegros", "N1", "Ubicación de reintegro"),
            )

            # Sumar al inventario para que quede inmediatamente disponible (sin reserva)
            inv = cursor.execute(
                "SELECT id, cantidad FROM inventario WHERE sku = ? AND lote = ? AND ubicacion_qr = ?",
                (sku, lote, ubicacion_reintegro),
            ).fetchone()

            if inv:
                cursor.execute(
                    "UPDATE inventario SET cantidad = cantidad + ? WHERE id = ?",
                    (cant, inv["id"]),
                )
            else:
                cursor.execute(
                    """INSERT INTO inventario (sku, lote, ubicacion_qr, fecha_vencimiento, cantidad, cantidad_reservada)
                       VALUES (?, ?, ?, ?, ?, 0)""",
                    (sku, lote, ubicacion_reintegro, "2027-12-31", cant),
                )

            # Registrar movimiento contable
            cursor.execute(
                """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ahora, usuario, "REINTEGRO_DEVOLUCION", sku, ubicacion_reintegro, lote, cant, f"Devolución Factura {dev['numero_factura']}: Aprobado a stock disponible"),
            )

            # Actualizar devolución
            cursor.execute(
                """UPDATE devoluciones
                   SET estado = 'APROBADO_STOCK', fecha_revision = ?, usuario_revision = ?, observaciones_revision = ?
                   WHERE id = ?""",
                (ahora, usuario, observaciones.strip(), devolucion_id),
            )

            conn.commit()

            # Sincronización a Sheets
            sincronizar_devolucion_a_sheets(
                numero_factura=dev["numero_factura"],
                sku=sku,
                lote=lote,
                cantidad=cant,
                motivo=dev["motivo"],
                domiciliario=dev["domiciliario"] or "Sin domiciliario",
                estado="APROBADO_STOCK",
                usuario_revision=usuario,
            )
            registrar_bitacora_movimiento(
                factura=dev["numero_factura"],
                estacion="cierre",
                accion="DEVOLUCION_APROBADA",
                detalle=f"SKU {sku} Lote {lote} x{cant} reintegrado a {ubicacion_reintegro}",
                usuario=usuario,
            )

            return True, f"✅ Devolución de Factura {dev['numero_factura']} APROBADA. Se sumaron automáticamente +{cant} UND de {sku} al stock disponible en {ubicacion_reintegro}."

        elif accion == "RECHAZAR":
            sku = dev["sku"]
            cant = int(dev["cantidad"])
            cursor.execute(
                """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ahora, usuario, "BAJA_MERMA", sku, "LOC-DEV-01", dev["lote"], cant, f"Devolución Factura {dev['numero_factura']}: Rechazado a merma / avería"),
            )

            cursor.execute(
                """UPDATE devoluciones
                   SET estado = 'RECHAZADO_MERMA', fecha_revision = ?, usuario_revision = ?, observaciones_revision = ?
                   WHERE id = ?""",
                (ahora, usuario, observaciones.strip(), devolucion_id),
            )

            conn.commit()

            sincronizar_devolucion_a_sheets(
                numero_factura=dev["numero_factura"],
                sku=sku,
                lote=dev["lote"] or "",
                cantidad=cant,
                motivo=dev["motivo"],
                domiciliario=dev["domiciliario"] or "Sin domiciliario",
                estado="RECHAZADO_MERMA",
                usuario_revision=usuario,
            )
            registrar_bitacora_movimiento(
                factura=dev["numero_factura"],
                estacion="cierre",
                accion="DEVOLUCION_RECHAZADA",
                detalle=f"SKU {sku} x{cant} enviado a merma ({dev['motivo']})",
                usuario=usuario,
            )

            return True, f"⚠️ Devolución de Factura {dev['numero_factura']} RECHAZADA. Se asentó como merma sin sumar a stock disponible."

        else:
            return False, f"Acción '{accion}' no reconocida."

    except Exception as e:
        conn.rollback()
        return False, f"Error al procesar devolución: {str(e)}"
    finally:
        conn.close()


# Alias histórico
procesar_devolucion_cuarentena = procesar_devolucion_revision


def liquidar_caja_domiciliario(
    fecha: str,
    jornada: str,
    domiciliario: str,
    usuario_cierre: str,
    efectivo_declarado: float,
    transferencias_declaradas: float,
    recibos_declarados: float,
    observaciones: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Recepción, Devoluciones y Cierre (Liquidación y Cuadre de Caja):
    Calcula y asienta el cuadre: Despachados = Entregados + Devueltos.
    Compara recaudo declarado vs esperado.
    """
    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute(
            """SELECT numero_factura, cliente, estado, total_unidades, valor_total, metodo_pago
               FROM pedidos
               WHERE domiciliario = ? AND jornada = ? AND date(fecha_creacion) = date(?)""",
            (domiciliario, jornada, fecha),
        )
        pedidos = [dict(r) for r in cursor.fetchall()]

        total_despachados = len(pedidos)
        entregados = sum(1 for p in pedidos if p["estado"] == "ENTREGADO")
        devueltos = sum(1 for p in pedidos if p["estado"] == "DEVUELTO")
        pendientes = total_despachados - (entregados + devueltos)

        cuadre_pedidos_ok = (pendientes == 0) and (total_despachados == entregados + devueltos)

        total_esperado = sum(
            p["valor_total"]
            for p in pedidos
            if p["estado"] == "ENTREGADO" and p["metodo_pago"] == "EFECTIVO"
        )

        total_recaudado = float(efectivo_declarado) + float(transferencias_declaradas) + float(recibos_declarados)
        diferencia = total_recaudado - total_esperado

        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cursor.execute(
            """INSERT INTO liquidaciones_caja
               (fecha, jornada, domiciliario, usuario_cierre, total_pedidos, pedidos_entregados, pedidos_devueltos,
                efectivo_declarado, transferencias_declaradas, recibos_caja_declarados, total_recaudado, total_esperado, diferencia, cuadre_ok, fecha_hora, observaciones)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                fecha, jornada, domiciliario, usuario_cierre,
                total_despachados, entregados, devueltos,
                efectivo_declarado, transferencias_declaradas, recibos_declarados,
                total_recaudado, total_esperado, diferencia,
                1 if (cuadre_pedidos_ok and abs(diferencia) < 0.01) else 0,
                ahora, observaciones.strip(),
            ),
        )

        conn.commit()

        # Sincronización a Sheets
        sincronizar_liquidacion_a_sheets(
            fecha=fecha,
            jornada=jornada,
            domiciliario=domiciliario,
            total_despachados=total_despachados,
            entregados=entregados,
            devueltos=devueltos,
            total_recaudado=total_recaudado,
            total_esperado=total_esperado,
            diferencia=diferencia,
            usuario_cierre=usuario_cierre,
        )
        registrar_bitacora_movimiento(
            factura=f"CIERRE-{domiciliario}",
            estacion="cierre",
            accion="LIQUIDACION_CAJA",
            detalle=f"Jornada {jornada} | Entregados: {entregados} | Devueltos: {devueltos} | Recaudado: ${total_recaudado:,.0f}",
            usuario=usuario_cierre,
        )

        resumen = {
            "total_despachados": total_despachados,
            "entregados": entregados,
            "devueltos": devueltos,
            "pendientes": pendientes,
            "cuadre_pedidos_ok": cuadre_pedidos_ok,
            "total_esperado": total_esperado,
            "total_recaudado": total_recaudado,
            "diferencia": diferencia,
        }

        if cuadre_pedidos_ok:
            msg = f"✅ Liquidación asentada con éxito para {domiciliario}. Cuadre operativo completo ({total_despachados} despachados = {entregados} entregados + {devueltos} devueltos)."
        else:
            msg = f"⚠️ Liquidación asentada con pendientes: {pendientes} pedidos aún sin reporte de entrega/devolución."

        return True, msg, resumen

    except Exception as e:
        conn.rollback()
        return False, f"Error al liquidar caja: {str(e)}", {}
    finally:
        conn.close()


def obtener_informe_diario_operacion(fecha_consulta: str) -> Dict[str, Any]:
    """
    Genera el Informe Diario de Pagos, Devoluciones y Reclamos filtrable por fecha:
    - Listado de facturas con estado de pago y novedades/reclamos.
    - Resumen de devoluciones agrupado por domiciliario (unidades y valor $).
    - Comparativa con las devoluciones del día anterior.
    """
    conn = get_connection()
    try:
        fecha_obj = datetime.strptime(fecha_consulta, "%Y-%m-%d").date()
        fecha_ant_obj = fecha_obj - timedelta(days=1)
        fecha_ant_str = fecha_ant_obj.strftime("%Y-%m-%d")

        # 1. Facturas del día
        query_fac = """
        SELECT
            p.numero_factura AS Factura,
            p.cliente AS Cliente,
            p.oleada AS Despacho,
            COALESCE(p.domiciliario, 'Sin Asignar') AS Domiciliario,
            p.valor_total AS Valor_Total,
            p.metodo_pago AS Medio_Pago,
            p.estado AS Estado_Pedido,
            CASE
                WHEN p.estado = 'ENTREGADO' THEN '✅ Pagado / Recaudado'
                WHEN p.metodo_pago = 'YA PAGADO (Anticipado)' THEN '✅ Pagado Anticipado'
                WHEN p.estado = 'DEVUELTO' THEN '❌ No Cobrado (Devuelto)'
                ELSE '⏳ Pendiente de Cobro'
            END AS Estado_Pago,
            CASE
                WHEN p.estado = 'DEVUELTO' THEN '🛑 DEVOLUCIÓN: ' || COALESCE(p.motivo_devolucion, 'Sin motivo')
                WHEN (SELECT COUNT(*) FROM devoluciones d WHERE d.numero_factura = p.numero_factura) > 0 THEN '⚠️ Reclamo / Devolución Parcial'
                ELSE 'Conforme'
            END AS Novedad_Reclamo
        FROM pedidos p
        WHERE date(p.fecha_creacion) = date(?)
        ORDER BY p.fecha_creacion DESC
        """
        df_facturas = pd.read_sql_query(query_fac, conn, params=(fecha_consulta,))

        # 2. Devoluciones de la fecha seleccionada agrupadas por domiciliario
        query_dev_fecha = """
        SELECT
            COALESCE(d.domiciliario, 'Desconocido') AS Domiciliario,
            COUNT(DISTINCT d.numero_factura) AS Pedidos_Devueltos,
            SUM(d.cantidad) AS Unidades_Devueltas,
            SUM(COALESCE(p.valor_total, 0)) AS Dinero_Devuelto_Total,
            GROUP_CONCAT(DISTINCT d.motivo) AS Motivos_Reportados
        FROM devoluciones d
        LEFT JOIN pedidos p ON d.numero_factura = p.numero_factura
        WHERE date(d.fecha_devolucion) = date(?)
        GROUP BY d.domiciliario
        ORDER BY Dinero_Devuelto_Total DESC
        """
        df_dev_fecha = pd.read_sql_query(query_dev_fecha, conn, params=(fecha_consulta,))

        # 3. Devoluciones del DÍA ANTERIOR agrupadas por domiciliario
        df_dev_anterior = pd.read_sql_query(query_dev_fecha, conn, params=(fecha_ant_str,))

        # 4. Totales financieros
        total_facturado = float(df_facturas["Valor_Total"].sum()) if not df_facturas.empty else 0.0
        total_pagado = float(
            df_facturas[df_facturas["Estado_Pago"].str.contains("Pagado")]["Valor_Total"].sum()
        ) if not df_facturas.empty else 0.0
        total_devuelto_hoy = float(df_dev_fecha["Dinero_Devuelto_Total"].sum()) if not df_dev_fecha.empty else 0.0
        total_devuelto_ant = float(df_dev_anterior["Dinero_Devuelto_Total"].sum()) if not df_dev_anterior.empty else 0.0

        return {
            "fecha": fecha_consulta,
            "fecha_anterior": fecha_ant_str,
            "df_facturas": df_facturas,
            "df_devoluciones_fecha": df_dev_fecha,
            "df_devoluciones_anterior": df_dev_anterior,
            "total_facturado": total_facturado,
            "total_pagado": total_pagado,
            "total_devuelto_hoy": total_devuelto_hoy,
            "total_devuelto_anterior": total_devuelto_ant,
        }
    finally:
        conn.close()
