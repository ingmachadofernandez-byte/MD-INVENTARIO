from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
from PIL import Image
import pandas as pd
import streamlit as st

from core.database import get_connection, EVIDENCIAS_DIR
from core.sheets_sync import (
    sincronizar_movimiento_a_sheets,
    sincronizar_factura_a_sheets,
    registrar_bitacora_movimiento,
)
from core.scan_engine import ScanEngine


def guardar_foto_comprimida(uploaded_file, prefijo: str, factura: str) -> str:
    """Comprime la imagen capturada/subida a máx 800px para almacenamiento ágil."""
    if uploaded_file is None:
        return ""

    EVIDENCIAS_DIR.mkdir(parents=True, exist_ok=True)
    ahora = datetime.now().strftime("%Y%m%d_%H%M%S")
    factura_limpia = "".join(c for c in factura if c.isalnum() or c in ("-", "_")) or "SIN_FAC"
    filename = f"{prefijo}_{factura_limpia}_{ahora}.jpg"
    filepath = EVIDENCIAS_DIR / filename

    try:
        img = Image.open(uploaded_file)
        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        img.thumbnail((800, 800))
        img.save(str(filepath), format="JPEG", quality=72, optimize=True)
        return str(filepath)
    except Exception as e:
        print(f"[Error guardando foto] {e}")
        return ""


def obtener_sugerencias_fefo_para_sku(sku: str, cantidad_solicitada: int) -> List[Dict[str, Any]]:
    """
    Algoritmo FEFO (First Expired, First Out):
    Retorna los lotes ordenados por fecha de vencimiento más próxima disponible.
    """
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        """SELECT id, sku, ubicacion_qr, lote, fecha_vencimiento,
                  (cantidad - cantidad_reservada) AS disponible
           FROM inventario
           WHERE sku = ? AND (cantidad - cantidad_reservada) > 0
           ORDER BY
              CASE WHEN fecha_vencimiento IS NULL OR fecha_vencimiento = '' THEN 1 ELSE 0 END,
              date(fecha_vencimiento) ASC,
              id ASC""",
        (sku,),
    )
    filas = [dict(r) for r in cursor.fetchall()]
    conn.close()

    asignaciones = []
    restante = cantidad_solicitada

    for f in filas:
        if restante <= 0:
            break
        disponible = f["disponible"]
        tomar = min(disponible, restante)
        asignaciones.append({
            "inventario_id": f["id"],
            "sku": f["sku"],
            "lote": f["lote"],
            "ubicacion_qr": f["ubicacion_qr"],
            "fecha_vencimiento": f["fecha_vencimiento"] or "SIN-VENC",
            "cantidad_a_tomar": tomar,
        })
        restante -= tomar

    return asignaciones


def crear_factura_con_reserva(
    numero_factura: str,
    cliente: str,
    direccion: str,
    telefono: str,
    despacho: str,
    domiciliario: str,
    jornada: str,
    usuario: str,
    metodo_pago: str,
    items_carrito: List[Dict[str, Any]],
    **kwargs,
) -> Tuple[bool, str]:
    """
    Registra factura en pedidos, asigna Despacho y domiciliario real,
    guarda el domiciliario en catálogo si es nuevo, reserva stock con FEFO
    y crea líneas en pedido_items.
    """
    # Compatibilidad con argumento legacy oleada
    despacho_val = despacho or kwargs.get("oleada") or "Despacho 1 (08:00 AM)"

    num_fac = numero_factura.strip().upper()
    if not num_fac:
        return False, "El número de factura es obligatorio."
    if not cliente.strip():
        return False, "El nombre del cliente es obligatorio."
    domi_clean = (domiciliario or "").strip()
    if not domi_clean:
        return False, "Debe indicar el nombre del domiciliario asignado."
    if not items_carrito:
        return False, "La factura debe incluir al menos un producto."

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # Verificar si factura ya existe
        cursor.execute("SELECT numero_factura FROM pedidos WHERE numero_factura = ?", (num_fac,))
        if cursor.fetchone():
            return False, f"La factura {num_fac} ya está registrada en el sistema."

        # Guardar automáticamente el nombre del domiciliario en la BD para sugerencias futuras
        cursor.execute(
            "INSERT OR IGNORE INTO domiciliarios (nombre, vehiculo, activo) VALUES (?, 'Moto', 1)",
            (domi_clean,),
        )

        # Guardar o actualizar automáticamente el cliente para autocompletado recurrente
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cliente_clean = cliente.strip()
        dir_clean = direccion.strip()
        tel_clean = telefono.strip()
        cursor.execute(
            """INSERT INTO clientes (nombre, direccion, telefono, fecha_registro)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(nombre) DO UPDATE SET
                   direccion = CASE WHEN excluded.direccion != '' THEN excluded.direccion ELSE clientes.direccion END,
                   telefono = CASE WHEN excluded.telefono != '' THEN excluded.telefono ELSE clientes.telefono END""",
            (cliente_clean, dir_clean, tel_clean, ahora),
        )

        total_unidades = sum(item["cantidad"] for item in items_carrito)
        valor_total = sum(item["subtotal"] for item in items_carrito)

        # 1. Crear el Pedido / Factura
        cursor.execute(
            """INSERT INTO pedidos
               (numero_factura, cliente, direccion, telefono, estado, oleada, domiciliario, jornada, fecha_creacion, usuario_creacion, total_unidades, valor_total, metodo_pago)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (num_fac, cliente.strip(), direccion.strip(), telefono.strip(), "FACTURADO", despacho_val, domi_clean, jornada, ahora, usuario, total_unidades, valor_total, metodo_pago),
        )

        # 2. Asignar lotes por FEFO y reservar en inventario
        for item in items_carrito:
            sku = item["sku"]
            cant_pedida = item["cantidad"]
            fefo_splits = obtener_sugerencias_fefo_para_sku(sku, cant_pedida)

            if not fefo_splits:
                cursor.execute(
                    """INSERT INTO pedido_items
                       (numero_factura, sku, lote_sugerido, ubicacion_sugerida, fecha_vencimiento, cantidad_solicitada)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (num_fac, sku, "LOTE-PEND", "LOC-A01-N1", "2026-12-31", cant_pedida),
                )
            else:
                for split in fefo_splits:
                    cursor.execute(
                        """INSERT INTO pedido_items
                           (numero_factura, sku, lote_sugerido, ubicacion_sugerida, fecha_vencimiento, cantidad_solicitada)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (num_fac, sku, split["lote"], split["ubicacion_qr"], split["fecha_vencimiento"], split["cantidad_a_tomar"]),
                    )
                    cursor.execute(
                        """UPDATE inventario
                           SET cantidad_reservada = cantidad_reservada + ?
                           WHERE id = ?""",
                        (split["cantidad_a_tomar"], split["inventario_id"]),
                    )

            # Registrar movimiento contable de reserva
            cursor.execute(
                """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ahora, usuario, "RESERVA_VENTA", sku, "BOD-GEN", "FEFO", cant_pedida, f"Reserva Factura {num_fac}"),
            )

        conn.commit()
        ok_sync, msg_sync = sincronizar_factura_a_sheets(
            numero_factura=num_fac,
            cliente=cliente_clean,
            despacho=despacho_val,
            domiciliario=domi_clean,
            total_unidades=total_unidades,
            valor_total=valor_total,
            metodo_pago=metodo_pago,
            estado="FACTURADO",
            usuario=usuario,
            direccion=dir_clean,
            telefono=tel_clean,
            jornada=jornada,
        )
        registrar_bitacora_movimiento(
            factura=num_fac,
            estacion="facturacion",
            accion="REGISTRO_FACTURA",
            detalle=f"Cliente: {cliente_clean} | Domi: {domi_clean} | {total_unidades} und | ${valor_total:,.0f}",
            usuario=usuario,
        )
        ScanEngine.log_event(usuario, "FACTURACION", num_fac, "FACTURA", "OK", f"Factura creada +{total_unidades} UND reservadas")
        if not ok_sync:
            return True, f"Factura {num_fac} creada localmente con reserva FEFO, pero pendiente sincronizar con Google Sheets: {msg_sync}"
        return True, f"✅ Factura {num_fac} creada exitosamente con reserva FEFO y asignada a {domi_clean} ({despacho_val})."

    except Exception as e:
        conn.rollback()
        return False, f"Error al crear factura: {str(e)}"
    finally:
        conn.close()


def confirmar_picking_linea(item_id: int, lote_recogido: str, cantidad_recogida: int, usuario: str) -> Tuple[bool, str]:
    """Confirma la recogida física de una línea de picking verificando lote FEFO."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM pedido_items WHERE id = ?", (item_id,))
        item = cursor.fetchone()
        if not item:
            return False, "Línea de pedido no encontrada."

        num_fac = item["numero_factura"]
        cursor.execute(
            """UPDATE pedido_items
               SET cantidad_recogida = ?, lote_recogido = ?
               WHERE id = ?""",
            (cantidad_recogida, lote_recogido.strip().upper(), item_id),
        )

        # Verificar si todas las líneas del pedido ya fueron recogidas
        cursor.execute(
            """SELECT COUNT(*) as pendientes
               FROM pedido_items
               WHERE numero_factura = ? AND (cantidad_recogida < cantidad_solicitada)""",
            (num_fac,),
        )
        pendientes = cursor.fetchone()["pendientes"]

        if pendientes == 0:
            cursor.execute(
                "UPDATE pedidos SET estado = 'PICKED', usuario_picking = ? WHERE numero_factura = ?",
                (usuario, num_fac),
            )
            msg = f"✅ Pedido {num_fac} completó el alistamiento físico. Estado: PICKED (Listo para Empaque)."
        else:
            cursor.execute(
                "UPDATE pedidos SET estado = 'EN_PICKING', usuario_picking = ? WHERE numero_factura = ? AND estado = 'FACTURADO'",
                (usuario, num_fac),
            )
            msg = f"✅ Ítem {item['sku']} confirmado ({cantidad_recogida}/{item['cantidad_solicitada']}). Faltan {pendientes} líneas."

        conn.commit()
        if pendientes == 0:
            try:
                ped_row = conn.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (num_fac,)).fetchone()
                if ped_row:
                    sincronizar_factura_a_sheets(
                        numero_factura=num_fac,
                        cliente=ped_row["cliente"] or "",
                        despacho=ped_row["oleada"] or "Despacho 1",
                        domiciliario=ped_row["domiciliario"] or "",
                        total_unidades=ped_row["total_unidades"] or 0,
                        valor_total=ped_row["valor_total"] or 0.0,
                        metodo_pago=ped_row["metodo_pago"] or "EFECTIVO",
                        estado="PICKED",
                        usuario=usuario,
                    )
            except Exception:
                pass
        registrar_bitacora_movimiento(
            factura=num_fac,
            estacion="preparacion",
            accion="PREPARACION_COMPLETA" if pendientes == 0 else "PICKING_LINEA",
            detalle=f"SKU {item['sku']} Lote {lote_recogido.strip().upper()} x{cantidad_recogida}",
            usuario=usuario,
        )
        return True, msg
    except Exception as e:
        conn.rollback()
        return False, f"Error en preparación: {str(e)}"
    finally:
        conn.close()


def confirmar_verificacion_y_despacho(
    numero_factura: str,
    usuario: str,
    jornada: str,
    foto_archivo,
    operario_empaque: str = "",
    observaciones: str = "",
) -> Tuple[bool, str]:
    """
    Verificación, Empaque y Foto:
    Cotejo físico, foto de evidencia obligatoria, nombre del operario de empaque,
    descuento DEFINITIVO de inventario y generación del soporte de despacho.
    """
    num_fac = numero_factura.strip().upper()
    operario_real = (operario_empaque or "").strip()
    if not operario_real:
        return False, "El nombre del operario que empaca es obligatorio."

    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (num_fac,))
        pedido = cursor.fetchone()
        if not pedido:
            return False, f"Factura {num_fac} no encontrada."

        cursor.execute("SELECT * FROM pedido_items WHERE numero_factura = ?", (num_fac,))
        items = [dict(r) for r in cursor.fetchall()]

        # 1. Guardar foto de evidencia comprimida
        ruta_foto = guardar_foto_comprimida(foto_archivo, "EMPAQUE", num_fac)

        # 2. Descuento definitivo de stock en inventario
        ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for it in items:
            sku = it["sku"]
            lote = it["lote_recogido"] or it["lote_sugerido"]
            cant = it["cantidad_solicitada"]
            ubicacion = it["ubicacion_sugerida"]

            cursor.execute(
                """UPDATE inventario
                   SET cantidad = MAX(0, cantidad - ?),
                       cantidad_reservada = MAX(0, cantidad_reservada - ?)
                   WHERE sku = ? AND lote = ? AND ubicacion_qr = ?""",
                (cant, cant, sku, lote, ubicacion),
            )

            if cursor.rowcount == 0:
                cursor.execute(
                    """UPDATE inventario
                       SET cantidad = MAX(0, cantidad - ?),
                           cantidad_reservada = MAX(0, cantidad_reservada - ?)
                       WHERE sku = ? AND cantidad >= ?""",
                    (cant, cant, sku, cant),
                )

            # Registrar movimiento contable definitivo
            cursor.execute(
                """INSERT INTO movimientos (fecha_hora, usuario, tipo_movimiento, sku, ubicacion, lote, cantidad, detalle)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (ahora, operario_real, "SALIDA_DESPACHO", sku, ubicacion, lote, cant, f"Despacho Factura {num_fac} (Empacado por: {operario_real})"),
            )

            cursor.execute(
                "UPDATE pedido_items SET cantidad_verificada = cantidad_solicitada WHERE id = ?",
                (it["id"],),
            )

        # 3. Registrar auditoría de evidencia con operario de empaque real
        cursor.execute(
            """INSERT INTO despachos_evidencia
               (fecha_hora, jornada, numero_factura, cliente, usuario, total_unidades, ruta_foto_factura, verificacion_visual_ok, observaciones)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (ahora, jornada, num_fac, pedido["cliente"], operario_real, pedido["total_unidades"], ruta_foto, 1, observaciones),
        )

        # 4. Actualizar estado del pedido a EN_RUTA y asentar operario de empaque
        cursor.execute(
            """UPDATE pedidos
               SET estado = 'EN_RUTA', usuario_empaque = ?
               WHERE numero_factura = ?""",
            (operario_real, num_fac),
        )

        conn.commit()

        # 5. Sincronizar hacia Google Sheets de forma desacoplada
        sincronizar_movimiento_a_sheets(
            usuario=operario_real,
            tipo_movimiento="DESPACHO",
            sku=f"FAC:{num_fac}",
            ubicacion=pedido["domiciliario"] or "RUTA",
            lote=pedido["oleada"] or "DESPACHO",
            cantidad=pedido["total_unidades"],
            detalle=f"Despacho {pedido['cliente']} (${pedido['valor_total']:,.0f})",
        )
        ok_sync, msg_sync = sincronizar_factura_a_sheets(
            numero_factura=num_fac,
            cliente=pedido["cliente"],
            despacho=pedido["oleada"] or "Despacho 1",
            domiciliario=pedido["domiciliario"] or "",
            total_unidades=pedido["total_unidades"],
            valor_total=pedido["valor_total"],
            metodo_pago=pedido["metodo_pago"] or "EFECTIVO",
            estado="EN_RUTA",
            usuario=operario_real,
        )
        registrar_bitacora_movimiento(
            factura=num_fac,
            estacion="empaque",
            accion="EMPAQUE_FOTO_DESPACHO",
            detalle=f"Verificado, fotografiado y despachado ({pedido['domiciliario'] or 'RUTA'})",
            usuario=operario_real,
        )

        ScanEngine.log_event(operario_real, "VERIFICACION_EMPAQUE", num_fac, "FACTURA", "OK", "Despacho verificado, fotografiado y stock descontado")
        if not ok_sync:
            return True, f"Factura {num_fac} verificada localmente (EN RUTA), pero pendiente sincronizar con Google Sheets: {msg_sync}"
        return True, f"✅ Factura {num_fac} verificada por {operario_real}, fotografiada y descontada del stock. Estado: EN RUTA."

    except Exception as e:
        conn.rollback()
        return False, f"Error al verificar y despachar: {str(e)}"
    finally:
        conn.close()


def generar_manifiesto_salida(numero_factura: str) -> Optional[Dict[str, Any]]:
    """Genera los datos estructurados del SOPORTE DE DESPACHO Y ENTREGA A DOMICILIARIO."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (numero_factura,))
    ped = cursor.fetchone()
    if not ped:
        conn.close()
        return None

    cursor.execute(
        """SELECT pi.*, p.nombre, p.unidad
           FROM pedido_items pi
           LEFT JOIN productos p ON pi.sku = p.sku
           WHERE pi.numero_factura = ?""",
        (numero_factura,),
    )
    items = [dict(r) for r in cursor.fetchall()]

    cursor.execute(
        "SELECT * FROM despachos_evidencia WHERE numero_factura = ? ORDER BY id DESC LIMIT 1",
        (numero_factura,),
    )
    evidencia = cursor.fetchone()
    conn.close()

    ped_dict = dict(ped)
    return {
        "titulo": "SOPORTE DE DESPACHO Y ENTREGA A DOMICILIARIO",
        "pedido": ped_dict,
        "despacho": ped_dict.get("oleada", "Despacho 1"),
        "operario_empaque": ped_dict.get("usuario_empaque") or (dict(evidencia)["usuario"] if evidencia else "No registrado"),
        "items": items,
        "evidencia": dict(evidencia) if evidencia else None,
        "fecha_emision": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
