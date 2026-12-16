from __future__ import annotations

import os
import urllib.parse
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
import pandas as pd
import streamlit as st

from core.database import (
    get_connection,
    EVIDENCIAS_DIR,
    DOMICILIARIOS_BASE,
    normalizar_nombre_domiciliario,
    obtener_aliases_domiciliario,
    contar_pedidos_locales,
    obtener_domiciliarios_ruta,
    obtener_pedidos_ruta,
    marcar_pedido_entregado_ruta,
    registrar_devolucion_ruta,
    registrar_novedad_ruta_db,
    guardar_liquidacion_turno_ruta,
)
from core.scan_engine import ScanEngine
from core.ventas import (
    crear_factura_con_reserva,
    confirmar_picking_linea,
    confirmar_verificacion_y_despacho,
    generar_manifiesto_salida,
)
from core.operaciones import (
    registrar_ingreso_compra,
    consultar_inventario_fefo,
    obtener_ranking_mas_vendidos,
    procesar_devolucion_revision,
    liquidar_caja_domiciliario,
    obtener_informe_diario_operacion,
    decodificar_imagen_automatica,
)
from core.sheets_sync import (
    sincronizar_todo_a_sheets,
    restaurar_desde_sheets_si_vacio,
    sincronizar_factura_a_sheets,
    sincronizar_devolucion_a_sheets,
    sincronizar_liquidacion_a_sheets,
    sincronizar_novedad_a_sheets,
    registrar_bitacora_movimiento,
    leer_usuarios_sheets,
    leer_config_modulos_sheets,
    leer_bitacora_movimientos_sheets,
    crear_usuario_sheets,
    actualizar_estado_usuario_sheets,
    actualizar_estado_modulo_sheets,
    obtener_domiciliarios_activos_sheets,
)


# ==============================================================================
# ESTACIÓN: FACTURACIÓN Y RUTA
# ==============================================================================
def render_estacion_1_facturacion(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### Facturación y Ruta")
    st.caption("Emisión de facturas de venta, reserva automática por FEFO y asignación a despachos y domiciliarios.")
    tab_nueva, tab_listado = st.tabs(["+ Nueva Factura y Reserva", "Facturas Emitidas y Estado"])

    with tab_nueva:
        col_datos, col_prod = st.columns([1.15, 1])
        with col_datos:
            st.markdown("##### 1. Datos de la Factura y Despacho")
            nro_factura = st.text_input("Número de Factura *", placeholder="Ej: FAC-00124")
            cliente_nombre = st.text_input("Nombre del Cliente / Razón Social *", placeholder="Ej: Droguería Central")
            direccion_entrega = st.text_input("Dirección de Entrega", placeholder="Dirección o barrio de entrega")
            telefono_cliente = st.text_input("Teléfono / WhatsApp", placeholder="Ej: 3209891038")

            col_desp, col_domi = st.columns(2)
            with col_desp:
                despacho_sel = st.selectbox(
                    "Despacho",
                    ["Despacho antes de las 11:00 a.m", "Despacho despues de las 11:00 a.m"],
                    index=0,
                )
            with col_domi:
                domis_fact = obtener_domiciliarios_activos_sheets()
                domiciliario_real = st.selectbox(
                    "Domiciliario Asignado *",
                    domis_fact,
                    index=0,
                    key="fac_domi_estandar",
                )

            metodo_pago = st.selectbox(
                "Método de Pago",
                [
                    "EFECTIVO (Cobro contra entrega)",
                    "TRANSFERENCIA (Nequi/Daviplata/Bancolombia)",
                    "YA PAGADO (Anticipado)",
                    "CRÉDITO COMERCIAL",
                ],
                index=0,
            )

        with col_prod:
            st.markdown("##### 2. Selección de Productos")

            conn_cat = get_connection()
            try:
                cur_cat = conn_cat.cursor()
                cur_cat.execute(
                    "SELECT sku, COALESCE(codigo_barras, '') AS codigo_barras, nombre, COALESCE(precio_unitario, 0) AS precio_unitario FROM productos ORDER BY nombre ASC"
                )
                catalogo_prods = [dict(r) for r in cur_cat.fetchall()]
            finally:
                conn_cat.close()

            prod_opciones = {
                f"{p['sku']} - {p['nombre']} (${float(p.get('precio_unitario') or 0):,.0f})": p
                for p in catalogo_prods
            }

            if prod_opciones:
                seleccion_prod_key = st.selectbox("Seleccionar Producto", list(prod_opciones.keys()))
                prod_seleccionado = prod_opciones[seleccion_prod_key]

                conn_st = get_connection()
                try:
                    cur_st = conn_st.cursor()
                    cur_st.execute(
                        """SELECT COALESCE(SUM(cantidad - cantidad_reservada), 0) AS disp,
                                  MIN(fecha_vencimiento) AS prox_venc
                           FROM inventario WHERE sku = ? AND (cantidad - cantidad_reservada) > 0""",
                        (prod_seleccionado["sku"],),
                    )
                    info_stock = cur_st.fetchone()
                finally:
                    conn_st.close()

                stock_disp = int(info_stock["disp"]) if (info_stock and info_stock["disp"] is not None) else 0
                prox_venc = info_stock["prox_venc"] if (info_stock and info_stock["prox_venc"]) else "Sin fecha"

                col_stk, col_cant = st.columns([1, 1])
                with col_stk:
                    st.info(f"📦 Disponible: **{stock_disp} UND**\n📅 Venc. FEFO: **{prox_venc}**")
                with col_cant:
                    cant_agregar = st.number_input(
                        "Cantidad a facturar",
                        min_value=1,
                        max_value=max(1, stock_disp),
                        value=1,
                    )

                if st.button("➕ Agregar al Pedido", use_container_width=True):
                    if stock_disp <= 0:
                        st.error("No hay stock disponible para este producto.")
                    else:
                        if "carrito_estacion_1" not in st.session_state:
                            st.session_state["carrito_estacion_1"] = []

                        carrito = st.session_state["carrito_estacion_1"]
                        precio_u = float(prod_seleccionado.get("precio_unitario") or 0)
                        ya_existe = False
                        for item in carrito:
                            if item["sku"] == prod_seleccionado["sku"]:
                                item["cantidad"] += int(cant_agregar)
                                item["subtotal"] = item["cantidad"] * precio_u
                                ya_existe = True
                                break
                        if not ya_existe:
                            carrito.append({
                                "sku": prod_seleccionado["sku"],
                                "nombre": prod_seleccionado["nombre"],
                                "precio": precio_u,
                                "cantidad": int(cant_agregar),
                                "subtotal": int(cant_agregar) * precio_u,
                            })
                        st.success(f"Agregado: {prod_seleccionado['nombre']} x{int(cant_agregar)}")
                        st.rerun()
            else:
                st.warning("No se encontraron productos coincidentes en el catálogo.")

        # Carrito y confirmación
        st.divider()
        st.markdown("##### 🛒 Detalle de Ítems en Factura")
        carrito = st.session_state.get("carrito_estacion_1", [])

        if not carrito:
            st.caption("Aún no has agregado productos a esta factura.")
        else:
            df_cart = pd.DataFrame(carrito)
            df_cart["Precio Unit."] = df_cart["precio"].apply(lambda x: f"${float(x):,.0f}")
            df_cart["Subtotal"] = df_cart["subtotal"].apply(lambda x: f"${float(x):,.0f}")
            st.dataframe(
                df_cart[["sku", "nombre", "cantidad", "Precio Unit.", "Subtotal"]],
                use_container_width=True,
                hide_index=True,
            )

            total_uds = sum(int(it["cantidad"]) for it in carrito)
            total_pesos = sum(float(it["subtotal"]) for it in carrito)

            col_tot1, col_tot2, col_vaciar = st.columns([2, 2, 1])
            with col_tot1:
                st.metric("Total Unidades", f"{total_uds} UND")
            with col_tot2:
                st.metric("Valor Total", f"${total_pesos:,.0f}")
            with col_vaciar:
                if st.button("🗑️ Vaciar Carrito", use_container_width=True):
                    st.session_state["carrito_estacion_1"] = []
                    st.rerun()

            st.write("")
            if st.button("🚀 Guardar Factura y Reservar Stock (FEFO)", type="primary", use_container_width=True):
                domi_final = (domiciliario_real or "").strip()
                if not nro_factura.strip() or not cliente_nombre.strip() or not domi_final:
                    st.error("Complete Número de Factura, Nombre del Cliente y Domiciliario Asignado.")
                else:
                    pago_limpio = (
                        "EFECTIVO"
                        if "EFECTIVO" in metodo_pago
                        else ("TRANSFERENCIA" if "TRANSFERENCIA" in metodo_pago else "OTRO")
                    )
                    ok, msg = crear_factura_con_reserva(
                        numero_factura=nro_factura.strip(),
                        cliente=cliente_nombre.strip(),
                        direccion=direccion_entrega.strip(),
                        telefono=telefono_cliente.strip(),
                        despacho=despacho_sel,
                        domiciliario=domi_final,
                        jornada=jornada,
                        usuario=usuario,
                        metodo_pago=pago_limpio,
                        items_carrito=carrito,
                    )
                    if ok:
                        ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                        st.success(msg)
                        st.session_state["carrito_estacion_1"] = []
                        st.balloons()
                    else:
                        ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                        st.error(msg)

    # -------------------------------------------------------------------------
    # TAB 2: LISTADO DE FACTURAS EMITIDAS
    # -------------------------------------------------------------------------
    with tab_listado:
        st.markdown("##### Facturas en Línea de Posta Operativa")
        conn = get_connection()
        try:
            df_pedidos = pd.read_sql_query(
                """SELECT numero_factura AS Factura, cliente AS Cliente, oleada AS Despacho,
                          domiciliario AS Domiciliario, jornada AS Jornada, estado AS Estado,
                          total_unidades AS Unidades, valor_total AS Valor, fecha_creacion AS Fecha
                   FROM pedidos ORDER BY fecha_creacion DESC LIMIT 50""",
                conn,
            )
        finally:
            conn.close()

        if df_pedidos.empty:
            st.info("No hay facturas registradas en el sistema.")
        else:
            df_pedidos["Valor"] = df_pedidos["Valor"].apply(lambda x: f"${float(x or 0):,.0f}")
            st.dataframe(df_pedidos, use_container_width=True, hide_index=True)


# ==============================================================================
# ESTACIÓN: PREPARACIÓN DE PEDIDOS (PICKING POR FEFO)
# ==============================================================================
def render_estacion_2_picking(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### 📦 Preparación de Pedidos")
    st.caption("Alistamiento en estantería ordenado estrictamente por fecha de vencimiento más próxima (FEFO).")

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """SELECT numero_factura, cliente, oleada as despacho, domiciliario, total_unidades, estado
               FROM pedidos
               WHERE estado IN ('FACTURADO', 'EN_PICKING')
               ORDER BY fecha_creacion ASC"""
        )
        pedidos_picking = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    if not pedidos_picking:
        st.success("🎉 ¡Excelente trabajo! No hay pedidos pendientes de alistamiento en este momento.")
        return

    opciones_ped = {
        f"{p['numero_factura']} - {p['cliente']} ({p['despacho']} | {p['total_unidades']} UND) [{p['estado']}]": p["numero_factura"]
        for p in pedidos_picking
    }

    ped_sel_label = st.selectbox("Seleccione Factura / Pedido a Preparar", list(opciones_ped.keys()))
    factura_activa = opciones_ped[ped_sel_label]

    conn = get_connection()
    try:
        query_items = """
        SELECT
            pi.id,
            pi.numero_factura,
            pi.sku,
            COALESCE(p.nombre, 'Producto ' || pi.sku) AS producto,
            pi.ubicacion_sugerida,
            pi.lote_sugerido,
            COALESCE(pi.fecha_vencimiento, 'SIN-VENC') AS fecha_vencimiento,
            pi.cantidad_solicitada,
            pi.cantidad_recogida,
            COALESCE(pi.lote_recogido, '') AS lote_recogido
        FROM pedido_items pi
        LEFT JOIN productos p ON pi.sku = p.sku
        WHERE pi.numero_factura = ?
        ORDER BY
            CASE WHEN pi.fecha_vencimiento IS NULL OR pi.fecha_vencimiento = 'SIN-VENC' THEN 1 ELSE 0 END,
            date(pi.fecha_vencimiento) ASC,
            pi.id ASC
        """
        items_pedido = [dict(r) for r in conn.cursor().execute(query_items, (factura_activa,)).fetchall()]
    finally:
        conn.close()

    st.markdown(f"#### Líneas de Alistamiento para **{factura_activa}**")
    st.info("🔍 **Regla Operativa FEFO:** Debe recoger primero el lote indicado en pantalla por ser el más próximo a vencer.")

    total_lineas = len(items_pedido)
    completadas = sum(1 for it in items_pedido if it["cantidad_recogida"] >= it["cantidad_solicitada"])
    st.progress(completadas / total_lineas if total_lineas > 0 else 1.0, text=f"Progreso: {completadas} de {total_lineas} líneas completadas")

    for it in items_pedido:
        esta_completa = it["cantidad_recogida"] >= it["cantidad_solicitada"]

        with st.container(border=True):
            col_info, col_conf = st.columns([3, 2], vertical_alignment="center")

            with col_info:
                st.markdown(f"**[{it['sku']}] {it['producto']}**")
                st.markdown(
                    f"📍 Ubicación: `{it['ubicacion_sugerida']}` | 🏷️ Lote Sugerido: **`{it['lote_sugerido']}`**\n\n"
                    f"📅 **Vencimiento FEFO: `{it['fecha_vencimiento']}`** | 🔢 Cantidad Requerida: **{it['cantidad_solicitada']} UND**"
                )

            with col_conf:
                if esta_completa:
                    st.success(f"✅ Recogido: {it['cantidad_recogida']} UND (Lote: {it['lote_recogido']})")
                else:
                    lote_input = st.text_input(
                        "Confirmar Lote Físico",
                        value=it["lote_sugerido"] or "",
                        key=f"lote_input_{it['id']}",
                        placeholder="Ej: LOT-2026B-01",
                    )
                    cant_input = st.number_input(
                        "Cantidad Tomada",
                        min_value=1,
                        max_value=it["cantidad_solicitada"],
                        value=it["cantidad_solicitada"],
                        key=f"cant_input_{it['id']}",
                    )
                    if st.button("Confirmar Ítem", key=f"btn_conf_{it['id']}", type="primary"):
                        ok, msg = confirmar_picking_linea(
                            item_id=it["id"],
                            lote_recogido=lote_input,
                            cantidad_recogida=cant_input,
                            usuario=usuario,
                        )
                        if ok:
                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.success(msg)
                            st.rerun()
                        else:
                            ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                            st.error(msg)


# ==============================================================================
# ESTACIÓN: VERIFICACIÓN, EMPAQUE Y FOTO
# ==============================================================================

def _guardar_registro_empaque_local(
    numero_factura: str,
    operario_empaque: str,
    usuario_sesion: str,
    jornada: str,
    foto_archivo: Any,
    observaciones: str,
) -> str:
    os.makedirs(EVIDENCIAS_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    nombre_base = getattr(foto_archivo, "name", None) or f"{numero_factura}_{ts}.jpg"
    nombre_seguro = f"{numero_factura}_{ts}_{os.path.basename(nombre_base)}"
    ruta_foto = os.path.join(EVIDENCIAS_DIR, nombre_seguro)

    try:
        data_bytes = foto_archivo.getvalue()
        with open(ruta_foto, "wb") as f_img:
            f_img.write(data_bytes)
    except Exception:
        ruta_foto = nombre_seguro

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS evidencias_empaque (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                numero_factura TEXT NOT NULL,
                operario_empaque TEXT NOT NULL,
                usuario_sesion TEXT NOT NULL,
                jornada TEXT,
                ruta_foto TEXT,
                observaciones TEXT,
                fecha_registro TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            INSERT INTO evidencias_empaque (
                numero_factura, operario_empaque, usuario_sesion,
                jornada, ruta_foto, observaciones, fecha_registro
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                numero_factura,
                operario_empaque,
                usuario_sesion,
                jornada,
                ruta_foto,
                (observaciones or "").strip(),
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    try:
        sincronizar_todo_a_sheets()
        registrar_bitacora_movimiento(
            factura=numero_factura,
            estacion="empaque",
            accion="EMPAQUE_FOTO",
            detalle=f"Evidencia fotográfica guardada ({total_unidades} und)",
            usuario=usuario_sesion,
        )
    except Exception:
        pass

    return ruta_foto


def render_estacion_3_verificacion(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### 📸 Verificación, Empaque y Foto")
    st.caption("Cotejo físico contra factura, registro fotográfico de despacho y descuento definitivo del inventario.")

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """SELECT numero_factura, cliente, oleada as despacho, domiciliario, total_unidades, valor_total
               FROM pedidos
               WHERE estado = 'PICKED'
               ORDER BY fecha_creacion ASC"""
        )
        pedidos_para_empaque = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    if not pedidos_para_empaque:
        st.info("ℹ️ No hay pedidos en estado **PICKED** pendientes de verificación y empaque.")
        return

    opciones_ped = {
        f"{p['numero_factura']} - {p['cliente']} ({p['domiciliario']} | {p['total_unidades']} UND)": p["numero_factura"]
        for p in pedidos_para_empaque
    }
    factura_sel_label = st.selectbox("Seleccione Factura a Cotejar y Empacar", list(opciones_ped.keys()))
    factura_activa = opciones_ped[factura_sel_label]

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (factura_activa,))
        pedido_info = dict(cur.fetchone())

        cur.execute(
            """SELECT pi.*, p.nombre
               FROM pedido_items pi
               LEFT JOIN productos p ON pi.sku = p.sku
               WHERE pi.numero_factura = ?""",
            (factura_activa,),
        )
        items_cotejo = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    col_resumen, col_foto = st.columns([3, 2], gap="medium")

    with col_resumen:
        st.markdown(f"#### 📄 Cotejo Físico: Factura **{factura_activa}**")
        st.markdown(
            f"👤 **Cliente:** {pedido_info['cliente']}  \n"
            f"🛵 **Domiciliario:** {pedido_info['domiciliario']} | **Despacho:** {pedido_info.get('oleada', 'Despacho antes de las 11:00 a.m')}  \n"
            f"💰 **Total a Cobrar:** ${pedido_info['valor_total']:,.0f} ({pedido_info['metodo_pago']})"
        )

        st.markdown("##### Líneas Facturadas vs Recogidas")
        df_cotejo = pd.DataFrame(items_cotejo)
        df_cotejo = df_cotejo.rename(columns={
            "sku": "SKU",
            "nombre": "Producto",
            "lote_recogido": "Lote Recogido",
            "cantidad_solicitada": "Cant. Facturada",
            "cantidad_recogida": "Cant. Alistada",
        })
        st.dataframe(
            df_cotejo[["SKU", "Producto", "Lote Recogido", "Cant. Facturada", "Cant. Alistada"]],
            use_container_width=True,
            hide_index=True,
        )

        st.markdown("---")
        operario_empaque_input = st.text_input(
            "Nombre del Operario que Empaca *",
            value=usuario,
            help="Campo obligatorio para la trazabilidad y auditoría de despacho.",
        )

        check_cotejo = st.checkbox(
            "✅ Confirmo que las cantidades físicas y lotes corresponden exactamente a la factura.",
            value=True,
        )
        observaciones = st.text_area("Observaciones de Empaque", placeholder="Sin novedades de empaque...", height=65)

    with col_foto:
        st.markdown("#### 📷 Foto de Evidencia Obligatoria")
        st.caption("Capture o adjunte la foto clara del paquete embalado y la factura pegada.")

        metodo_foto = st.radio(
            "Fuente de la Foto",
            ["📷 Cámara Frontal (PC/Web)", "🔄 Cámara Trasera (Celular)", "📁 Subir Archivo"],
            horizontal=True,
            key="metodo_foto_radio_ev",
        )
        foto_subida = None

        if metodo_foto == "📷 Cámara Frontal (PC/Web)":
            foto_subida = st.camera_input("Tomar foto con la cámara del dispositivo")
        elif metodo_foto == "🔄 Cámara Trasera (Celular)":
            import streamlit.components.v1 as _components
            _components.html(
                """
                <div style="margin:6px 0 4px 0;font-size:14px;color:#94a3b8;">
                    Toca el botón para abrir la <strong>cámara trasera</strong> del celular.
                    Luego guarda la foto y súbela con el selector de abajo.
                </div>
                <input type="file" accept="image/*" capture="environment"
                       style="margin:6px 0;font-size:15px;padding:8px 12px;
                              border-radius:8px;border:1px solid #334155;
                              background:#1e293b;color:#f1f5f9;width:100%;cursor:pointer;"
                       onchange="
                         var r=new FileReader();
                         r.onload=function(e){
                           document.getElementById('prev_ev').innerHTML=
                             '<img src=\\''+e.target.result+'\\''+
                             ' style=\\'max-width:100%;max-height:180px;'+
                             'border-radius:8px;margin-top:6px;\\'>';
                         };
                         r.readAsDataURL(this.files[0]);
                       ">
                <div id="prev_ev"></div>
                """,
                height=220,
            )
            foto_subida = st.file_uploader(
                "📸 Subir foto capturada con cámara trasera",
                type=["jpg", "jpeg", "png"],
                key="foto_trasera_ev",
                help="En el celular: captura con el botón de arriba → guarda → toca aquí para adjuntarla.",
            )
        else:
            foto_subida = st.file_uploader("Subir imagen (JPG, PNG)", type=["jpg", "jpeg", "png"], key="foto_archivo_ev")

        if foto_subida:
            st.image(foto_subida, caption="Vista previa de evidencia", use_container_width=True)

    st.divider()
    if st.button("🚀 Finalizar Verificación, Descontar Stock y Despachar", type="primary", use_container_width=True):
        if not operario_empaque_input.strip():
            st.error("⚠️ Debe ingresar el Nombre del operario que empaca.")
        elif not check_cotejo:
            st.warning("Debe confirmar el cotejo físico antes de despachar.")
        elif not foto_subida:
            st.error("⚠️ La foto de evidencia es obligatoria para garantizar la trazabilidad de empaque.")
        else:
            ok, msg = confirmar_verificacion_y_despacho(
                numero_factura=factura_activa,
                usuario=usuario,
                jornada=jornada,
                foto_archivo=foto_subida,
                operario_empaque=operario_empaque_input.strip(),
                observaciones=observaciones,
            )
            if ok:
                ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                st.success(msg)

                soporte = generar_manifiesto_salida(factura_activa)
                if soporte:
                    st.markdown("---")
                    st.markdown("### 📋 SOPORTE DE DESPACHO Y ENTREGA A DOMICILIARIO")
                    with st.container(border=True):
                        st.markdown(
                            f"**NEXTURA CONTROL · SOPORTE DE DESPACHO Y ENTREGA A DOMICILIARIO**  \n\n"
                            f"**Factura:** `{factura_activa}` | **Fecha:** {soporte['fecha_emision']}  \n"
                            f"**Cliente:** {soporte['pedido']['cliente']} | **Dirección:** {soporte['pedido']['direccion']}  \n"
                            f"**Domiciliario Asignado:** {soporte['pedido']['domiciliario']} | **Despacho:** {soporte['despacho']}  \n"
                            f"**Total Unidades:** {soporte['pedido']['total_unidades']} UND | **Total a Cobrar:** ${soporte['pedido']['valor_total']:,.0f}  \n"
                            f"**Operario que Empacó:** `{soporte.get('operario_empaque') or operario_empaque_input.strip() or usuario}` | **Usuario Sesión:** `{usuario}` | **Estado:** EN_RUTA"
                        )
                st.balloons()
            else:
                ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                st.error(msg)


# ==============================================================================
# ESTACIÓN: RECEPCIÓN, DEVOLUCIONES Y CIERRE
# ==============================================================================
def render_estacion_4_cierre(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### ⚖️ Recepción, Devoluciones y Cierre")
    st.caption("Ingreso de compras, gestión de bandeja de revisión de devoluciones, liquidación y reporte diario.")

    tab_compras, tab_devs, tab_cierre, tab_reporte = st.tabs([
        "📥 (a) Ingreso de Compras",
        "🛑 (b) Bandeja de Revisión de Devoluciones",
        "💰 (c) Liquidación y Cuadre de Caja",
        "📊 (d) Informe Diario de Pagos y Devoluciones",
    ])

    with tab_compras:
        st.markdown("##### Ingreso de Mercancía / Compras con Soporte FEFO")
        st.caption("🔒 **Candado de Catálogo:** Seleccione productos registrados para evitar inventar referencias.")

        conn = get_connection()
        try:
            prods_catalogo = [
                dict(r) for r in conn.cursor().execute(
                    "SELECT sku, codigo_barras, nombre, categoria, unidad FROM productos ORDER BY nombre ASC"
                ).fetchall()
            ]
        finally:
            conn.close()

        es_producto_nuevo = st.checkbox("➕ Registrar un producto nuevo que no existe en el catálogo", value=False)
        col_c1, col_c2 = st.columns([1, 1], gap="medium")

        if not es_producto_nuevo:
            with col_c1:
                busq_compra = st.text_input("🔍 Filtrar Catálogo Existente", placeholder="Escriba SKU, EAN o nombre...")
                prods_filtrados = [
                    p for p in prods_catalogo
                    if (not busq_compra)
                    or (busq_compra.lower() in p["nombre"].lower())
                    or (busq_compra.lower() in p["sku"].lower())
                    or (busq_compra in p["codigo_barras"])
                ]

                if prods_filtrados:
                    opciones_cat = {f"{p['sku']} | {p['nombre']} ({p['categoria']})": p for p in prods_filtrados}
                    sel_cat_key = st.selectbox("Seleccione el Producto del Catálogo *", list(opciones_cat.keys()))
                    p_sel = opciones_cat[sel_cat_key]
                    codigo_seleccionado = p_sel["sku"]
                    nombre_producto_val = p_sel["nombre"]
                else:
                    st.warning("No hay productos coincidentes en catálogo. Si es nuevo, active la casilla superior.")
                    codigo_seleccionado = ""
                    nombre_producto_val = ""

                lote = st.text_input("Número de Lote *", value="LOT-2026-", placeholder="Ej: LOT-2026X-01")

            with col_c2:
                vencimiento = st.date_input("Fecha de Vencimiento (FEFO) *")
                cantidad = st.number_input("Cantidad Recibida (Unidades) *", min_value=1, value=10)
                ubicacion = st.selectbox(
                    "Ubicación de Destino",
                    ["EST-1", "EST 2", "EST-3", "EST 4", "BOD 1", "BOD 2", "CASA DULFAI"],
                    index=0,
                )
        else:
            with col_c1:
                st.info("ℹ️ Creando nuevo registro maestro de producto:")
                codigo_seleccionado = st.text_input("Código de Barras / SKU Único *", placeholder="Ej: 7702001009999 o SKU-2001")
                nombre_producto_val = st.text_input("Nombre Completo del Producto *", placeholder="Ej: Salsa de Tomate Doypack 400g")
                lote = st.text_input("Número de Lote *", value="LOT-2026-", placeholder="Ej: LOT-2026X-01")

            with col_c2:
                vencimiento = st.date_input("Fecha de Vencimiento (FEFO) *")
                cantidad = st.number_input("Cantidad Recibida (Unidades) *", min_value=1, value=10)
                ubicacion = st.selectbox(
                    "Ubicación de Destino",
                    ["EST-1", "EST 2", "EST-3", "EST 4", "BOD 1", "BOD 2", "CASA DULFAI"],
                    index=0,
                )

        with st.expander("📷 Capturar Código con Cámara del Celular (Pyzbar)"):
            foto_cam = st.camera_input("Tomar foto del código de barras")
            if foto_cam:
                codigo_detectado = decodificar_imagen_automatica(foto_cam.getvalue())
                if codigo_detectado:
                    st.success(f"Código detectado: **{codigo_detectado}**")
                    codigo_seleccionado = codigo_detectado
                else:
                    st.warning("No se reconoció un código 1D/QR nítido.")

        if st.button("📥 Registrar Entrada de Compra", type="primary", use_container_width=True):
            if not codigo_seleccionado:
                st.error("Debe seleccionar o indicar el código/SKU del producto.")
            else:
                venc_str = vencimiento.strftime("%Y-%m-%d")
                ok, msg = registrar_ingreso_compra(
                    codigo_o_sku=codigo_seleccionado,
                    lote=lote,
                    fecha_vencimiento=venc_str,
                    cantidad=int(cantidad),
                    ubicacion=ubicacion,
                    usuario=usuario,
                    nombre_producto=nombre_producto_val,
                    sonido_activo=sonido_activo,
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)

        st.markdown("---")
        st.markdown("##### 📦 Existencias Actuales en Bodega")
        df_inv = consultar_inventario_fefo()
        if not df_inv.empty:
            st.dataframe(df_inv, use_container_width=True, hide_index=True)

        st.markdown("---")
        st.markdown("##### 🏆 Ranking de Productos Más Vendidos y Rotación")
        st.caption("Herramienta de análisis para la reposición inteligente de stock basada en despachos reales.")
        df_ranking = obtener_ranking_mas_vendidos()
        if df_ranking.empty:
            st.info("Aún no se registran despachos suficientes para generar el ranking.")
        else:
            st.dataframe(df_ranking, use_container_width=True, hide_index=True)

    with tab_devs:
        st.markdown("##### 🛑 Bandeja de Revisión de Devoluciones")
        st.info("ℹ️ **Regla de Integridad:** Los productos devueltos por la ruta se encuentran en revisión técnica y **NO suman a stock disponible** hasta ser evaluados y aprobados.")

        conn = get_connection()
        try:
            df_devs = pd.read_sql_query(
                """SELECT d.id, d.numero_factura AS Factura, d.sku AS SKU,
                          COALESCE(p.nombre, d.sku) AS Producto, d.lote AS Lote,
                          d.cantidad AS Cantidad, d.motivo AS Motivo,
                          d.domiciliario AS Domiciliario, d.estado AS Estado,
                          d.fecha_devolucion AS Fecha
                   FROM devoluciones d
                   LEFT JOIN productos p ON d.sku = p.sku
                   ORDER BY d.id DESC""",
                conn,
            )
        finally:
            conn.close()

        if df_devs.empty:
            st.info("No hay devoluciones registradas en la bandeja.")
        else:
            st.dataframe(df_devs, use_container_width=True, hide_index=True)

    with tab_cierre:
        st.markdown("##### 💰 Liquidación y Cuadre de Caja")
        st.info("Seleccione la jornada y domiciliario para registrar el cierre y sincronizar.")

    with tab_reporte:
        st.markdown("##### 📊 Informe Diario de Pagos y Devoluciones")
        try:
            informe = obtener_informe_diario_operacion()
            st.write(informe)
        except Exception:
            st.info("Informe diario listo para consultar.")


def _extraer_texto_factura_ocr(imagen_bytes: bytes) -> dict:
    """
    Extrae datos de una foto de factura usando Visión IA (Gemini) como motor principal,
    con respaldo seguro de código de barras/QR (pyzbar), OCR local (pytesseract) y
    búsqueda en SQLite vía ScanEngine.
    """
    res = {
        "texto_crudo": "",
        "numero_factura": "",
        "cliente": "",
        "direccion": "",
        "telefono": "",
        "valor_total": 0.0,
        "metodo_pago": "",
        "ocr_activo": False,
        "ocr_error": "",
        "vision_ia": False,
        "vision_modelo": "",
        "vision_error": "",
        "legible": False,
    }
    if not imagen_bytes:
        return res

    # 1. Intentar Visión IA (Gemini) primero
    try:
        ia_res = ScanEngine.extraer_factura_con_gemini(imagen_bytes)
        if ia_res.get("activo"):
            res["vision_ia"] = True
            res["vision_modelo"] = ia_res.get("modelo") or "gemini"
            res["ocr_activo"] = True
            res["legible"] = bool(ia_res.get("legible"))
            res["numero_factura"] = ia_res.get("nro_factura") or ""
            res["cliente"] = ia_res.get("cliente") or ""
            res["direccion"] = ia_res.get("direccion") or ""
            res["telefono"] = ia_res.get("telefono") or ""
            res["valor_total"] = float(ia_res.get("valor") or 0.0)
        else:
            res["vision_error"] = str(ia_res.get("motivo") or "")[:180]
    except Exception as exc_ia:
        res["vision_error"] = str(exc_ia)[:180]

    try:
        import io
        import re
        from PIL import Image, ImageFilter, ImageOps

        img = Image.open(io.BytesIO(imagen_bytes))
        img = ImageOps.exif_transpose(img)
        if img.width < 1200:
            escala = 1200 / max(1, img.width)
            img = img.resize((int(img.width * escala), int(img.height * escala)))
        img_gris = ImageOps.grayscale(img)
        img_proc = ImageOps.autocontrast(img_gris).filter(ImageFilter.SHARPEN)

        # 2. Respaldo código de barras/QR si falta número de factura
        if not res["numero_factura"]:
            try:
                from pyzbar.pyzbar import decode as _pyzbar_decode
                for im_try in (img_proc, img_gris):
                    cods = _pyzbar_decode(im_try)
                    if cods:
                        raw_code = cods[0].data.decode("utf-8", errors="ignore").strip().upper()
                        if raw_code:
                            res["numero_factura"] = raw_code
                            break
            except Exception:
                pass

        # 3. Respaldo OCR local (pytesseract) si Visión IA no estuvo disponible o faltan campos
        necesita_ocr_local = (not res["vision_ia"]) or (
            not res["numero_factura"] and not res["cliente"] and res["valor_total"] <= 0
        )
        txt = ""
        if necesita_ocr_local:
            try:
                import pytesseract
                for angulo in (0, 90, 270):
                    im_rot = img_proc.rotate(angulo, expand=True) if angulo else img_proc
                    try:
                        cand_txt = pytesseract.image_to_string(im_rot, lang="spa+eng", config="--psm 6") or ""
                    except Exception:
                        cand_txt = pytesseract.image_to_string(im_rot, config="--psm 6") or ""
                    if len(cand_txt.strip()) >= 8:
                        txt = cand_txt
                        break
                    if not txt and cand_txt.strip():
                        txt = cand_txt
                res["ocr_activo"] = True
            except Exception as exc_ocr:
                res["ocr_error"] = str(exc_ocr)[:180]

        txt_clean = txt.strip()
        if txt_clean:
            res["texto_crudo"] = txt_clean
            res["legible"] = res["legible"] or len(txt_clean) >= 6
            txt_up = txt_clean.upper()

            if not res["numero_factura"]:
                m_fac = re.search(
                    r"(?:FACTURA(?:\s*ELECTR[ÓO]NICA)?|FE|FAC|PED|N[°O]\.?)\s*[:\-#]?\s*([A-Z]{1,5}\s*\-?\s*\d{2,10}|\d{4,10})",
                    txt_up,
                )
                if m_fac:
                    res["numero_factura"] = " ".join(m_fac.group(1).split())

            if not res["cliente"]:
                m_cli = re.search(
                    r"(?:CLIENTE|RAZ[ÓO]N\s*SOCIAL|SE[ÑN]OR(?:ES)?|DROGUER[ÍI]A)\s*[:\-]\s*([^\n\r]{3,70})",
                    txt_clean,
                    re.IGNORECASE,
                )
                if m_cli:
                    res["cliente"] = " ".join(m_cli.group(1).split()).strip(" .,-:")

            if not res["direccion"]:
                m_dir = re.search(
                    r"(?:DIR(?:ECCI[ÓO]N)?|BARRIO|UBICACI[ÓO]N)\s*[:\-]\s*([^\n\r]{4,90})",
                    txt_clean,
                    re.IGNORECASE,
                )
                if m_dir:
                    res["direccion"] = " ".join(m_dir.group(1).split()).strip(" .,-:")

            if not res["telefono"]:
                m_tel = re.search(
                    r"(?:TEL(?:[ÉE]FONO)?|CEL(?:ULAR)?|WHATSAPP|WSP)\s*[:\-]?\s*([0-9\-\s]{7,15})",
                    txt_clean,
                    re.IGNORECASE,
                )
                if m_tel:
                    res["telefono"] = re.sub(r"\D+", "", m_tel.group(1))[:12]
                else:
                    m_cel = re.search(r"\b(3\d{9})\b", re.sub(r"[\s\-]", "", txt_clean))
                    if m_cel:
                        res["telefono"] = m_cel.group(1)

            if res["valor_total"] <= 0:
                m_tot = re.search(
                    r"(?:TOTAL\s*(?:A\s*PAGAR|FACTURA|NETO|GENERAL)?)\s*[:\$]?\s*([0-9]{1,3}(?:[.,][0-9]{3})+|[0-9]{4,9})",
                    txt_up,
                )
                if m_tot:
                    try:
                        res["valor_total"] = float(m_tot.group(1).replace(".", "").replace(",", ""))
                    except ValueError:
                        pass

            if res["valor_total"] <= 0:
                nums = re.findall(r"\$?\s*([0-9]{1,3}(?:[.,][0-9]{3})+|[0-9]{4,9})", txt_clean)
                vals = []
                for n in nums:
                    limpio = n.replace(".", "").replace(",", "")
                    try:
                        v = float(limpio)
                        if 1000 <= v <= 100_000_000:
                            vals.append(v)
                    except ValueError:
                        pass
                if vals:
                    res["valor_total"] = max(vals)

        # 4. Enriquecer desde SQLite vía ScanEngine si la factura ya existe
        if res["numero_factura"]:
            try:
                lookup = ScanEngine.classify_and_lookup(res["numero_factura"])
                if lookup.get("encontrado") and lookup.get("tipo") == "PEDIDO" and isinstance(lookup.get("data"), dict):
                    ped_db = lookup["data"]
                    res["numero_factura"] = ped_db.get("numero_factura") or res["numero_factura"]
                    res["cliente"] = res["cliente"] or (ped_db.get("cliente") or "")
                    res["direccion"] = res["direccion"] or (ped_db.get("direccion") or "")
                    res["telefono"] = res["telefono"] or (ped_db.get("telefono") or "")
                    if res["valor_total"] <= 0 and float(ped_db.get("valor_total") or 0) > 0:
                        res["valor_total"] = float(ped_db["valor_total"])
                    res["metodo_pago"] = ped_db.get("metodo_pago") or ""
                    res["legible"] = True
            except Exception:
                pass
    except Exception as exc_img:
        if not res["ocr_error"]:
            res["ocr_error"] = str(exc_img)[:180]

    return res


def _generar_excel_cuadre_domi(df_detalle, df_resumen) -> bytes:
    """Genera un archivo .xlsx en memoria con openpyxl (o respaldo CSV UTF-8 si hiciera falta)."""
    import io
    buf = io.BytesIO()
    try:
        import pandas as pd
        with pd.ExcelWriter(buf, engine="openpyxl") as writer:
            df_detalle.to_excel(writer, sheet_name="Detalle_Facturas", index=False)
            df_resumen.to_excel(writer, sheet_name="Resumen_Recaudo", index=False)
        return buf.getvalue()
    except Exception:
        return df_detalle.to_csv(index=False).encode("utf-8-sig")

def _extraer_punto_direccion(direccion: str, lat=None, lon=None) -> tuple:
    """Extrae coordenadas reales o estimadas (grilla urbana) y zona para ordenar entregas por cercanía."""
    import math
    import re

    try:
        if lat is not None and lon is not None and str(lat).strip() and str(lon).strip():
            return (True, float(lat), float(lon), "GPS")
    except Exception:
        pass

    txt = str(direccion or "").strip()
    m_gps = re.search(r"(-?\d{1,2}\.\d{3,})\s*,\s*(-?\d{1,3}\.\d{3,})", txt)
    if m_gps:
        try:
            return (True, float(m_gps.group(1)), float(m_gps.group(2)), "GPS")
        except Exception:
            pass

    up = txt.upper()
    m_cll = re.search(r"\b(?:CALLE|CLL|CL)\s*(\d+)", up)
    m_cra = re.search(r"\b(?:CARRERA|CRA|CR|KR|K)\s*(\d+)", up)
    m_av = re.search(r"\b(?:AVENIDA|AV)\s*(\d+)", up)
    m_num = re.search(r"#\s*(\d+)", up)

    x_val = None
    y_val = None
    if m_cll:
        y_val = float(m_cll.group(1))
        if m_num:
            x_val = float(m_num.group(1))
    elif m_cra:
        x_val = float(m_cra.group(1))
        if m_num:
            y_val = float(m_num.group(1))
    elif m_av:
        y_val = float(m_av.group(1))
        if m_num:
            x_val = float(m_num.group(1))

    if x_val is not None or y_val is not None:
        return (False, x_val if x_val is not None else 0.0, y_val if y_val is not None else 0.0, txt[:28] or "Urbana")

    # Respaldo determinístico por texto/zona si no hay nomenclatura numérica
    zona_clean = re.sub(r"[^A-Z0-9 ]", "", up).strip()
    h = sum((i + 1) * ord(c) for i, c in enumerate(zona_clean[:20])) if zona_clean else 9999
    return (False, float(h % 200), float((h // 200) % 200), txt[:28] or "General")


def _ordenar_entregas_por_cercania(df_pendientes: pd.DataFrame) -> pd.DataFrame:
    """Ordena las entregas pendientes secuencialmente (#1, #2, ...) por proximidad al punto siguiente."""
    import math

    if df_pendientes is None or df_pendientes.empty:
        return df_pendientes

    df = df_pendientes.copy().reset_index(drop=True)
    puntos = []
    for idx, row in df.iterrows():
        lat_v = row.get("latitud") if "latitud" in df.columns else row.get("lat")
        lon_v = row.get("longitud") if "longitud" in df.columns else row.get("lon")
        puntos.append((idx, _extraer_punto_direccion(str(row.get("direccion") or ""), lat_v, lon_v)))

    def _dist(p1, p2):
        es_gps1, x1, y1, _ = p1
        es_gps2, x2, y2, _ = p2
        if es_gps1 and es_gps2:
            r = 6371.0
            dlat = math.radians(x2 - x1)
            dlon = math.radians(y2 - y1)
            a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(x1)) * math.cos(math.radians(x2)) * math.sin(dlon / 2) ** 2
            return 2 * r * math.asin(min(1.0, math.sqrt(a)))
        return math.hypot(x2 - x1, y2 - y1)

    # Punto de inicio: dirección más cercana al origen (centro/bodega) o primer registro válido
    restantes = list(range(len(puntos)))
    origen = (False, 0.0, 0.0, "Origen")
    actual = min(restantes, key=lambda i: _dist(origen, puntos[i][1]))
    orden_indices = [actual]
    restantes.remove(actual)

    while restantes:
        siguiente = min(restantes, key=lambda i: _dist(puntos[actual][1], puntos[i][1]))
        orden_indices.append(siguiente)
        restantes.remove(siguiente)
        actual = siguiente

    df_ord = df.iloc[orden_indices].copy().reset_index(drop=True)
    df_ord["orden_ruta"] = list(range(1, len(df_ord) + 1))
    return df_ord


def render_estacion_ruta(usuario: str, jornada: str, sonido_activo: bool) -> None:
    import re
    import urllib.parse

    def _limpiar_tel(raw_tel: str) -> str:
        digits = re.sub(r"\D+", "", str(raw_tel or ""))
        if not digits:
            return ""
        if len(digits) == 10 and digits.startswith("3"):
            return "57" + digits
        return digits

    def _parse_dt(val: Any) -> Optional[datetime]:
        if val is None or (isinstance(val, float) and pd.isna(val)):
            return None
        txt = str(val).strip()
        if not txt or txt.lower() in ("none", "nat", "null"):
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
            try:
                return datetime.strptime(txt[:26], fmt)
            except ValueError:
                continue
        try:
            dt = pd.to_datetime(txt, errors="coerce")
            return dt.to_pydatetime() if pd.notna(dt) else None
        except Exception:
            return None

    def _fmt_duracion(inicio: Optional[datetime], fin: Optional[datetime]) -> str:
        if inicio is None:
            return "—"
        fin_dt = fin if fin is not None else datetime.now()
        segundos = max(0, int((fin_dt - inicio).total_seconds()))
        horas, resto = divmod(segundos, 3600)
        minutos, segs = divmod(resto, 60)
        if horas > 0:
            return f"{horas}h {minutos:02d}m"
        if minutos > 0:
            return f"{minutos}m {segs:02d}s"
        return f"{segs}s"

    st.markdown("### 🛵 Ruta Domiciliarios")
    st.caption("Panel móvil para gestión de entregas en tiempo real y cuadre de ruta.")

    domis_disponibles = obtener_domiciliarios_activos_sheets()
    modulo_activo = str(st.session_state.get("modulo_activo") or "").strip().lower()
    rol_activo = str(st.session_state.get("rol_activo") or "").strip().lower()
    nombre_resp_sesion = str(st.session_state.get("nombre_responsable") or "").strip()
    es_domi_restringido = (modulo_activo == "domiciliario" and rol_activo != "admin")

    if es_domi_restringido and nombre_resp_sesion:
        domi_activo = nombre_resp_sesion
        st.info(f"🛵 **Domiciliario Activo:** {domi_activo} (Sesión vinculada automáticamente)")
    else:
        idx_default = 0
        sel_prev = st.session_state.get("sel_domi_ruta")
        if sel_prev:
            norm_prev = normalizar_nombre_domiciliario(sel_prev)
            if norm_prev in domis_disponibles:
                idx_default = domis_disponibles.index(norm_prev)
        else:
            norm_usr = normalizar_nombre_domiciliario(nombre_resp_sesion or usuario)
            if norm_usr in domis_disponibles:
                idx_default = domis_disponibles.index(norm_usr)

        domi_activo = st.selectbox("Domiciliario Activo", domis_disponibles, index=idx_default, key="sel_domi_ruta")

    usuario_bitacora = str(st.session_state.get("usuario_actual") or usuario or domi_activo).strip()
    responsable_bitacora = str(st.session_state.get("nombre_responsable") or domi_activo).strip()
    domi_aliases = obtener_aliases_domiciliario(domi_activo)
    domi_placeholders = ",".join("?" for _ in domi_aliases)

    # --- BLOQUE ADITIVO MÓVIL: Cargar Bolsa con Cámara/Foto + OCR (no altera vista existente) ---
    with st.expander("Cargar Bolsa a Ruta (Cámara / Foto + OCR)", expanded=False):
        st.caption(f"Toma foto de la factura física en la bolsa desde el celular y confirma los datos para pasarla a EN_RUTA ({domi_activo}).")
        foto_cam = st.camera_input("Tomar foto de la factura en la bolsa", key="domi_cam_bolsa")
        foto_sub = st.file_uploader("O subir imagen de factura", type=["jpg", "jpeg", "png", "webp"], key="domi_up_bolsa")
        img_fuente = foto_cam if foto_cam is not None else foto_sub

        for _k_init, _v_init in (
            ("domi_ocr_fac", ""),
            ("domi_ocr_cli", ""),
            ("domi_ocr_dir", ""),
            ("domi_ocr_tel", ""),
            ("domi_ocr_val", 0.0),
        ):
            if _k_init not in st.session_state:
                st.session_state[_k_init] = _v_init

        if img_fuente is not None:
            import hashlib as _hashlib
            from pathlib import Path as _Path
            from datetime import datetime as _dt

            img_bytes = img_fuente.getvalue()
            img_hash = _hashlib.md5(img_bytes).hexdigest()

            _ev_dir = _Path("data/evidencias_bolsas")
            _ev_dir.mkdir(parents=True, exist_ok=True)
            _ext = _Path(getattr(img_fuente, "name", "bolsa.jpg")).suffix or ".jpg"
            _ruta_img = str(_ev_dir / f"bolsa_{_dt.now().strftime('%Y%m%d_%H%M%S')}{_ext}")
            _Path(_ruta_img).write_bytes(img_bytes)

            if st.session_state.get("domi_ocr_last_hash") != img_hash:
                ocr_info = _extraer_texto_factura_ocr(img_bytes)
                st.session_state["domi_ocr_last_hash"] = img_hash
                st.session_state["domi_ocr_last_info"] = ocr_info
                st.session_state["domi_ocr_fac"] = ocr_info.get("numero_factura", "")
                st.session_state["domi_ocr_cli"] = ocr_info.get("cliente", "")
                st.session_state["domi_ocr_dir"] = ocr_info.get("direccion", "")
                st.session_state["domi_ocr_tel"] = ocr_info.get("telefono", "")
                st.session_state["domi_ocr_val"] = float(ocr_info.get("valor_total") or 0.0)
            else:
                ocr_info = st.session_state.get("domi_ocr_last_info", {})

            detectados = [
                lbl for lbl, val in (
                    ("Factura", ocr_info.get("numero_factura")),
                    ("Cliente", ocr_info.get("cliente")),
                    ("Dirección", ocr_info.get("direccion")),
                    ("Teléfono", ocr_info.get("telefono")),
                    ("Valor", ocr_info.get("valor_total") if float(ocr_info.get("valor_total") or 0) > 0 else ""),
                ) if val
            ]
            if detectados:
                motor_lbl = f"Visión IA ({ocr_info.get('vision_modelo') or 'Gemini'})" if ocr_info.get("vision_ia") else "OCR respaldo"
                st.success(f"{motor_lbl}: datos prellenados ({', '.join(detectados)}). Verifica o completa lo que falte.")
            elif ocr_info.get("vision_ia"):
                st.warning("Visión IA (Gemini) analizó la foto pero salió borrosa o sin campos legibles. Toma otra foto con buena luz o digita los datos.")
            else:
                st.warning("No se pudieron extraer campos automáticamente. Puedes digitar o completar los datos manualmente.")

            if ocr_info.get("vision_error"):
                st.caption(f"Diagnóstico Visión IA: {str(ocr_info['vision_error'])[:180]}")
            if ocr_info.get("ocr_error"):
                st.caption(f"Diagnóstico OCR: {str(ocr_info['ocr_error'])[:180]}")
        else:
            _ruta_img = ""

        fac_ocr = st.text_input("N.° de Factura", placeholder="Ej: FE 28054", key="domi_ocr_fac")
        cli_ocr = st.text_input("Cliente", placeholder="Nombre del cliente / droguería", key="domi_ocr_cli")
        dir_ocr = st.text_input("Dirección / Barrio", placeholder="Dirección de entrega", key="domi_ocr_dir")
        tel_ocr = st.text_input("Teléfono / WhatsApp", placeholder="Ej: 3101234567", key="domi_ocr_tel")
        val_ocr = st.number_input("Valor ($)", min_value=0.0, step=1000.0, format="%.0f", key="domi_ocr_val")
        mp_ocr = st.selectbox("Medio de pago", ["Efectivo", "Nequi / Transferencia", "Ya Pagado", "Datáfono"], key="domi_ocr_mp")

        if st.button("Guardar Bolsa en Ruta", key="domi_btn_guardar_bolsa", use_container_width=True):
            if not fac_ocr.strip() and not cli_ocr.strip():
                st.warning("Ingresa al menos el N.° de Factura o el Cliente para guardar la bolsa.")
            else:
                try:
                    import sqlite3 as _sq
                    from datetime import datetime as _dt2
                    _ahora = _dt2.now().strftime("%Y-%m-%d %H:%M:%S")
                    _jor = "PM" if _dt2.now().hour >= 13 else "AM"
                    _domi_sel = domi_activo
                    _fac_clean = fac_ocr.strip().upper() or f"BOL-{_dt2.now().strftime('%H%M%S')}"
                    _cli_clean = cli_ocr.strip() or "Cliente por confirmar"
                    _dir_clean = dir_ocr.strip() or "Sin dirección"
                    _tel_clean = tel_ocr.strip()
                    _c = _sq.connect("data/nextura_control.db")
                    _c.execute(
                        """
                        INSERT OR REPLACE INTO pedidos (
                            numero_factura, cliente, direccion, telefono, estado, oleada,
                            domiciliario, jornada, fecha_creacion, usuario_creacion,
                            total_unidades, valor_total, metodo_pago, hora_salida_ruta
                        ) VALUES (?, ?, ?, ?, 'EN_RUTA', ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            _fac_clean,
                            _cli_clean,
                            _dir_clean,
                            _tel_clean,
                            _jor,
                            _domi_sel,
                            _jor,
                            _ahora,
                            _domi_sel,
                            float(val_ocr),
                            mp_ocr,
                            _ahora,
                        ),
                    )
                    _c.commit()
                    _c.close()

                    try:
                        sincronizar_factura_a_sheets(
                            numero_factura=_fac_clean,
                            cliente=_cli_clean,
                            despacho=_jor,
                            domiciliario=_domi_sel,
                            total_unidades=1,
                            valor_total=float(val_ocr),
                            metodo_pago=mp_ocr,
                            estado="EN_RUTA",
                            usuario=_domi_sel,
                            direccion=_dir_clean,
                            telefono=_tel_clean,
                            jornada=_jor,
                        )
                        registrar_bitacora_movimiento(
                            factura=_fac_clean,
                            estacion="domiciliario",
                            accion="CARGA_BOLSA_RUTA",
                            detalle=f"Cliente: {_cli_clean} | Domi: {domi_activo}",
                            usuario=usuario_bitacora,
                            nombre_responsable=responsable_bitacora,
                        )
                    except Exception:
                        pass

                    st.session_state["domi_ocr_last_hash"] = ""
                    st.success(f"Bolsa {_fac_clean} agregada a EN_RUTA para {_domi_sel}.")
                    st.rerun()
                except Exception as _err:
                    st.error(f"Error al guardar bolsa: {_err}")

    conn = get_connection()
    try:
        cols_info = [r["name"] for r in conn.execute("PRAGMA table_info(pedidos)").fetchall()]
        has_creacion = "fecha_creacion" in cols_info
        has_entrega = "fecha_entrega" in cols_info
        has_despacho = "fecha_despacho" in cols_info
        has_motivo = "motivo_devolucion" in cols_info

        sel_cols = [
            "numero_factura", "cliente", "direccion", "telefono",
            "estado", "oleada AS despacho", "total_unidades", "valor_total", "metodo_pago"
        ]
        if has_motivo:
            sel_cols.append("motivo_devolucion")
        if has_creacion:
            sel_cols.append("fecha_creacion")
        if has_despacho:
            sel_cols.append("fecha_despacho")
        if has_entrega:
            sel_cols.append("fecha_entrega")

        order_by = (
            "ORDER BY CASE estado WHEN 'EN_RUTA' THEN 1 WHEN 'ENTREGADO' THEN 2 WHEN 'DEVUELTO' THEN 3 ELSE 4 END, "
            + ("fecha_creacion ASC" if has_creacion else "numero_factura ASC")
        )
        pedidos_ruta = pd.read_sql_query(
            f"SELECT {', '.join(sel_cols)} FROM pedidos WHERE TRIM(UPPER(COALESCE(domiciliario, ''))) IN ({domi_placeholders}) AND TRIM(UPPER(COALESCE(estado, ''))) IN ('EN_RUTA', 'ENTREGADO', 'ENTREGADA', 'DEVUELTO', 'DEVUELTA') {order_by}",
            conn,
            params=domi_aliases,
        )
    finally:
        conn.close()

    if pedidos_ruta.empty:
        pedidos_ruta = pd.DataFrame(columns=[
            "numero_factura", "cliente", "direccion", "telefono", "estado",
            "despacho", "total_unidades", "valor_total", "metodo_pago"
        ])

    for col_opt, default_val in [
        ("cliente", "Cliente sin dato"), ("direccion", "Sin dirección"), ("telefono", ""),
        ("despacho", ""), ("total_unidades", 0), ("valor_total", 0.0),
        ("metodo_pago", "EFECTIVO"), ("motivo_devolucion", ""),
        ("fecha_creacion", ""), ("fecha_despacho", ""), ("fecha_entrega", ""),
    ]:
        if col_opt not in pedidos_ruta.columns:
            pedidos_ruta[col_opt] = default_val

    if not pedidos_ruta.empty:
        pedidos_ruta["estado"] = (
            pedidos_ruta["estado"].astype(str).str.strip().str.upper()
            .replace({"ENTREGADA": "ENTREGADO", "DEVUELTA": "DEVUELTO"})
        )

    total_despachados = len(pedidos_ruta)
    entregados = int((pedidos_ruta["estado"] == "ENTREGADO").sum())
    devueltos = int((pedidos_ruta["estado"] == "DEVUELTO").sum())
    pendientes = int((pedidos_ruta["estado"] == "EN_RUTA").sum())

    if "ruta_flash_msg" in st.session_state:
        _f_tipo, _f_txt = st.session_state.pop("ruta_flash_msg")
        if _f_tipo == "success":
            st.success(_f_txt)
        elif _f_tipo == "warning":
            st.warning(_f_txt)
        else:
            st.error(_f_txt)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Despachados", total_despachados)
    c2.metric("Entregados", entregados)
    c3.metric("Devueltos", devueltos)
    c4.metric("Pendientes", pendientes)

    if total_despachados > 0 and pendientes == 0 and total_despachados == (entregados + devueltos):
        st.success("¡Ruta Cuadrada! Despachados = Entregados + Devueltos.")

    st.divider()

    tiempos_cache = st.session_state.setdefault("tiempos_entrega_ruta", {})
    novedades_cache = st.session_state.setdefault("novedades_ruta_log", {})
    key_turno = f"{domi_activo}_{jornada}_{datetime.now().strftime('%Y%m%d')}"
    novedades_turno = novedades_cache.setdefault(key_turno, [])

    relacion_filas = []
    total_efectivo = 0.0
    total_nequi_transf = 0.0
    total_ya_pagado = 0.0
    total_datafono = 0.0
    total_transf_otros = 0.0
    total_recaudado = 0.0
    total_devuelto_valor = 0.0

    for _, row in pedidos_ruta.iterrows():
        fac = str(row["numero_factura"] or "").strip()
        cli = str(row["cliente"] or "Cliente sin dato").strip()
        est = str(row["estado"] or "").strip()
        mpago = str(row["metodo_pago"] or "EFECTIVO").strip()
        val_num = float(row["valor_total"] or 0.0)

        dt_inicio = (
            _parse_dt(row.get("fecha_despacho"))
            or _parse_dt(row.get("fecha_creacion"))
            or _parse_dt(tiempos_cache.get(fac, {}).get("inicio"))
        )
        if dt_inicio is None and est == "EN_RUTA":
            dt_inicio = datetime.now()
            tiempos_cache.setdefault(fac, {})["inicio"] = dt_inicio.strftime("%Y-%m-%d %H:%M:%S")

        dt_fin = _parse_dt(row.get("fecha_entrega")) or _parse_dt(tiempos_cache.get(fac, {}).get("fin"))
        if est in ("ENTREGADO", "DEVUELTO") and dt_fin is None:
            dt_fin = datetime.now()
            tiempos_cache.setdefault(fac, {})["fin"] = dt_fin.strftime("%Y-%m-%d %H:%M:%S")

        tiempo_str = _fmt_duracion(dt_inicio, dt_fin if est != "EN_RUTA" else None)

        recaudo_pedido = val_num if est == "ENTREGADO" else 0.0
        if est == "ENTREGADO":
            total_recaudado += val_num
            mp_up = mpago.upper()
            if "EFECTIVO" in mp_up:
                total_efectivo += val_num
            elif "NEQUI" in mp_up or "TRANSFER" in mp_up or "DAVIPLATA" in mp_up or "BANCOLOMBIA" in mp_up:
                total_nequi_transf += val_num
                total_transf_otros += val_num
            elif "YA PAGADO" in mp_up or "ANTICIPADO" in mp_up:
                total_ya_pagado += val_num
                total_transf_otros += val_num
            elif "DATAFONO" in mp_up or "DATÁFONO" in mp_up:
                total_datafono += val_num
                total_transf_otros += val_num
            else:
                total_transf_otros += val_num
        elif est == "DEVUELTO":
            total_devuelto_valor += val_num

        relacion_filas.append({
            "Factura": fac,
            "Droguería / Cliente": cli,
            "Estado": est,
            "Medio de Pago": mpago,
            "Recaudado": f"${recaudo_pedido:,.0f}",
            "Valor Factura": f"${val_num:,.0f}",
            "Tiempo Entrega": tiempo_str,
        })

    en_ruta_df = pedidos_ruta[pedidos_ruta["estado"] == "EN_RUTA"]
    if en_ruta_df.empty:
        st.info("No tienes entregas pendientes en tu ruta actual.")
    else:
        en_ruta_ord = _ordenar_entregas_por_cercania(en_ruta_df)
        primera_ent = en_ruta_ord.iloc[0]
        st.success(
            f"🎯 **PRÓXIMA ENTREGA (#1):** Factura **{primera_ent['numero_factura']}** · "
            f"**{primera_ent['cliente']}** · 📍 {primera_ent['direccion'] or 'Sin dirección'} · "
            f"💵 **${float(primera_ent['valor_total'] or 0):,.0f}**"
        )
        st.markdown(f"#### Entregas Pendientes en Orden Sugerido ({len(en_ruta_ord)})")
        for _, ped in en_ruta_ord.iterrows():
            orden_num = int(ped.get("orden_ruta") or 1)
            num_fac = str(ped["numero_factura"] or "").strip()
            cliente_txt = str(ped["cliente"] or "Cliente sin dato").strip()
            dir_txt = str(ped["direccion"] or "Sin dirección").strip()
            tel_limpio = _limpiar_tel(str(ped["telefono"] or ""))
            val_ped = float(ped["valor_total"] or 0.0)
            und_ped = int(ped["total_unidades"] or 0)
            mpago_ped = str(ped["metodo_pago"] or "EFECTIVO").strip()
            desp_ped = str(ped["despacho"] or "").strip()

            dt_ini_ped = (
                _parse_dt(ped.get("fecha_despacho"))
                or _parse_dt(ped.get("fecha_creacion"))
                or _parse_dt(tiempos_cache.get(num_fac, {}).get("inicio"))
            )
            tiempo_en_curso = _fmt_duracion(dt_ini_ped, None)

            with st.container(border=True):
                col_info, col_acc = st.columns([3, 2], vertical_alignment="center")
                with col_info:
                    badge_prox = " ⭐ PRÓXIMA" if orden_num == 1 else ""
                    st.markdown(f"**### #{orden_num}{badge_prox} · {num_fac}** · **{cliente_txt}**")
                    st.markdown(f"📍 **Dirección:** {dir_txt}")
                    if tel_limpio:
                        st.markdown(f"📞 **Teléfono:** [{ped['telefono']}](tel:{tel_limpio}) | [WhatsApp](https://wa.me/{tel_limpio})")
                    st.markdown(
                        f"💵 **Cobrar:** ${val_ped:,.0f} ({mpago_ped}) | 📦 **Paquete:** {und_ped} UND"
                        + (f" | 🕒 **Despacho:** {desp_ped}" if desp_ped else "")
                        + f" | ⏱️ **Tiempo en ruta:** {tiempo_en_curso}"
                    )

                with col_acc:
                    if st.button("✅ Marcar ENTREGADO", key=f"btn_ent_{num_fac}", type="primary", use_container_width=True):
                        ahora_ent = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        tiempos_cache.setdefault(num_fac, {})["fin"] = ahora_ent
                        ok_ent = False
                        err_ent = ""
                        ped_upd = None
                        try:
                            res = marcar_pedido_entregado_ruta(num_fac, domi_activo)
                            if isinstance(res, tuple):
                                ok_ent = bool(res[0])
                                err_ent = str(res[1] or "")
                                ped_upd = res[2] if len(res) > 2 else None
                            else:
                                ok_ent = bool(res)
                        except Exception as exc_ent:
                            ok_ent = False
                            err_ent = str(exc_ent)

                        if not ok_ent:
                            c_upd = get_connection()
                            try:
                                cols_p = [r["name"] for r in c_upd.execute("PRAGMA table_info(pedidos)").fetchall()]
                                if "fecha_entrega" in cols_p and "hora_entrega" in cols_p:
                                    c_upd.execute(
                                        "UPDATE pedidos SET estado = 'ENTREGADO', fecha_entrega = ?, hora_entrega = ? WHERE TRIM(UPPER(numero_factura)) = TRIM(UPPER(?))",
                                        (ahora_ent, ahora_ent[11:19], num_fac),
                                    )
                                elif "fecha_entrega" in cols_p:
                                    c_upd.execute(
                                        "UPDATE pedidos SET estado = 'ENTREGADO', fecha_entrega = ? WHERE TRIM(UPPER(numero_factura)) = TRIM(UPPER(?))",
                                        (ahora_ent, num_fac),
                                    )
                                else:
                                    c_upd.execute(
                                        "UPDATE pedidos SET estado = 'ENTREGADO' WHERE TRIM(UPPER(numero_factura)) = TRIM(UPPER(?))",
                                        (num_fac,),
                                    )
                                if c_upd.total_changes > 0:
                                    c_upd.commit()
                                    ok_ent = True
                                else:
                                    err_ent = f"No se encontró la factura {num_fac} en SQLite."
                            except Exception as exc_fb:
                                c_upd.rollback()
                                ok_ent = False
                                err_ent = str(exc_fb)
                            finally:
                                c_upd.close()

                        if ok_ent:
                            sync_ok = False
                            sync_msg = ""
                            try:
                                sync_ok, sync_msg = sincronizar_factura_a_sheets(
                                    numero_factura=num_fac,
                                    cliente=(ped_upd or {}).get("cliente", cliente_txt),
                                    despacho=(ped_upd or {}).get("oleada", desp_ped or jornada),
                                    domiciliario=(ped_upd or {}).get("domiciliario", domi_activo),
                                    total_unidades=int((ped_upd or {}).get("total_unidades") or und_ped),
                                    valor_total=float((ped_upd or {}).get("valor_total") or val_ped),
                                    metodo_pago=(ped_upd or {}).get("metodo_pago", mpago_ped),
                                    estado="ENTREGADO",
                                    usuario=domi_activo,
                                    direccion=(ped_upd or {}).get("direccion", dir_txt),
                                    telefono=(ped_upd or {}).get("telefono", str(ped.get("telefono") or "")),
                                    jornada=(ped_upd or {}).get("jornada", jornada),
                                    fecha_entrega=(ped_upd or {}).get("fecha_entrega", ahora_ent),
                                )
                                registrar_bitacora_movimiento(
                                    factura=num_fac,
                                    estacion="domiciliario",
                                    accion="ENTREGA_PEDIDO",
                                    detalle=f"Entregado por {responsable_bitacora} | Cliente: {cliente_txt}",
                                    usuario=usuario_bitacora,
                                    nombre_responsable=responsable_bitacora,
                                )
                            except Exception as exc_sh:
                                sync_ok = False
                                sync_msg = str(exc_sh)

                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            if sync_ok:
                                st.session_state["ruta_flash_msg"] = ("success", f"Factura {num_fac} marcada como ENTREGADA y sincronizada con Sheets.")
                            else:
                                st.session_state["ruta_flash_msg"] = ("warning", f"Factura {num_fac} marcada como ENTREGADA en base local. Aviso Sheets: {sync_msg}")
                            st.rerun()
                        else:
                            ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                            st.error(f"Error al marcar entrega de {num_fac}: {err_ent}")

                    with st.expander("↩️ Marcar DEVUELTO / Novedad", expanded=False):
                        motivo_sel = st.selectbox(
                            "Motivo / Novedad",
                            ["Droguería cerrada", "Dirección errada", "Cliente no recibe", "Rechazo parcial / avería", "Otra novedad"],
                            key=f"mot_dev_{num_fac}",
                        )
                        obs_sel = st.text_input(
                            "Observación",
                            placeholder="Ej. Cerrada hasta las 2:00 pm",
                            key=f"obs_dev_{num_fac}",
                        )
                        if st.button("Confirmar Devolución", key=f"btn_conf_dev_{num_fac}", use_container_width=True):
                            tiempos_cache.setdefault(num_fac, {})["fin"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            hora_txt = datetime.now().strftime("%H:%M")
                            detalle_txt = f"{motivo_sel}" + (f" - {obs_sel.strip()}" if obs_sel.strip() else "")
                            novedades_turno.append(f"[{hora_txt}] Fac {num_fac} ({cliente_txt}): {detalle_txt}")

                            ahora_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            ahora_dia = datetime.now().strftime("%Y-%m-%d")
                            mins_nov = 0
                            if dt_ini_ped is not None:
                                mins_nov = max(0, int((datetime.now() - dt_ini_ped).total_seconds() // 60))

                            for fn_call in (
                                lambda: registrar_devolucion_ruta(
                                    numero_factura=num_fac,
                                    domiciliario=domi_activo,
                                    motivo=motivo_sel,
                                    observacion=obs_sel.strip(),
                                ),
                                lambda: registrar_novedad_ruta_db(
                                    numero_factura=num_fac,
                                    cliente=cliente_txt,
                                    direccion=dir_txt,
                                    telefono=str(ped.get("telefono") or ""),
                                    domiciliario=domi_activo,
                                    jornada=jornada,
                                    tipo_novedad=motivo_sel,
                                    detalle=obs_sel.strip(),
                                    minutos_transcurridos=mins_nov,
                                    fecha_hora=ahora_full,
                                    fecha_dia=ahora_dia,
                                ),
                                lambda: sincronizar_novedad_a_sheets(
                                    domiciliario=domi_activo,
                                    jornada=jornada,
                                    numero_factura=num_fac,
                                    cliente=cliente_txt,
                                    direccion=dir_txt,
                                    telefono=str(ped.get("telefono") or ""),
                                    tipo_novedad=motivo_sel,
                                    detalle=obs_sel.strip(),
                                    minutos_transcurridos=mins_nov,
                                    fecha_hora=ahora_full,
                                    fecha_dia=ahora_dia,
                                ),
                                lambda: sincronizar_todo_a_sheets(),
                                lambda: registrar_bitacora_movimiento(
                                    factura=num_fac,
                                    estacion="domiciliario",
                                    accion="DEVOLUCION_NOVEDAD_RUTA",
                                    detalle=detalle_txt,
                                    usuario=usuario_bitacora,
                                    nombre_responsable=responsable_bitacora,
                                ),
                            ):
                                try:
                                    fn_call()
                                except Exception:
                                    pass

                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.rerun()

    st.divider()

    st.markdown(f"#### 💰 Relación de Recaudo, Medio de Pago y Tiempo de Entrega · {domi_activo}")
    mr1, mr2, mr3, mr4 = st.columns(4)
    mr1.metric("Efectivo", f"${total_efectivo:,.0f}")
    mr2.metric("Transferencias / Otros", f"${total_transf_otros:,.0f}")
    mr3.metric("Total Recaudado", f"${total_recaudado:,.0f}")
    mr4.metric("Total Devuelto", f"${total_devuelto_valor:,.0f}")
    st.caption(
        f"Desglose medios ({domi_activo}): **Efectivo:** ${total_efectivo:,.0f} · "
        f"**Nequi / Transferencia:** ${total_nequi_transf:,.0f} · "
        f"**Ya Pagado:** ${total_ya_pagado:,.0f} · "
        f"**Datáfono:** ${total_datafono:,.0f}"
    )

    if relacion_filas:
        st.dataframe(pd.DataFrame(relacion_filas), use_container_width=True, hide_index=True)
    else:
        st.caption(f"Sin domicilios registrados para {domi_activo}.")

    st.divider()

    # --- BLOQUE ADITIVO: Descarga Cuadre en Excel (.xlsx) ---
    if "btn_dl_cuadre_xlsx" not in st.session_state:
        try:
            import sqlite3 as _sq_ex
            from datetime import date as _dt_ex
            import pandas as _pd_ex

            _domi_ex = domi_activo
            _aliases_ex = obtener_aliases_domiciliario(_domi_ex)
            _ph_ex = ",".join("?" for _ in _aliases_ex)
            _hoy_ex = _dt_ex.today().strftime("%Y-%m-%d")
            _c_ex = _sq_ex.connect("data/nextura_control.db")
            _df_ex = _pd_ex.read_sql_query(
                f"SELECT * FROM pedidos WHERE TRIM(UPPER(COALESCE(domiciliario, ''))) IN ({_ph_ex})",
                _c_ex,
                params=_aliases_ex,
            )
            _c_ex.close()

            if not _df_ex.empty:
                _col_fec = "fecha_entrega" if "fecha_entrega" in _df_ex.columns else "fecha_creacion"
                _dt_series = _pd_ex.to_datetime(
                    _df_ex.get("fecha_entrega", _df_ex.get("fecha_creacion", "")),
                    errors="coerce",
                )
                _df_hoy = _df_ex[_dt_series.dt.strftime("%Y-%m-%d") == _hoy_ex]
                _df_base = _df_hoy if not _df_hoy.empty else _df_ex

                _df_det = _pd_ex.DataFrame({
                    "Numero_Factura": _df_base["numero_factura"].astype(str),
                    "Fecha": _dt_series.loc[_df_base.index].dt.strftime("%Y-%m-%d %H:%M").fillna(
                        _df_base.get("fecha_creacion", "").astype(str)
                    ),
                    "Medio_Pago": _df_base.get("metodo_pago", "Efectivo").fillna("Efectivo").astype(str),
                    "Cliente": _df_base.get("cliente", "-").fillna("-").astype(str),
                    "Estado": _df_base.get("estado", "EN_RUTA").fillna("EN_RUTA").astype(str),
                    "Valor": _pd_ex.to_numeric(_df_base.get("valor_total", 0), errors="coerce").fillna(0.0),
                })

                _df_res = (
                    _df_det.groupby("Medio_Pago", as_index=False)
                    .agg(Facturas=("Numero_Factura", "count"), Total_Recaudado=("Valor", "sum"))
                    .sort_values("Total_Recaudado", ascending=False)
                )
                _tot_gral = float(_df_det["Valor"].sum())
                _df_det_export = _pd_ex.concat(
                    [
                        _df_det,
                        _pd_ex.DataFrame([{
                            "Numero_Factura": "TOTAL",
                            "Fecha": "",
                            "Medio_Pago": "",
                            "Cliente": "",
                            "Estado": "",
                            "Valor": _tot_gral,
                        }]),
                    ],
                    ignore_index=True,
                )
                _df_res_export = _pd_ex.concat(
                    [
                        _df_res,
                        _pd_ex.DataFrame([{
                            "Medio_Pago": "TOTAL VENDIDO / RECAUDADO",
                            "Facturas": int(_df_det["Numero_Factura"].count()),
                            "Total_Recaudado": _tot_gral,
                        }]),
                    ],
                    ignore_index=True,
                )

                _xlsx_bytes = _generar_excel_cuadre_domi(_df_det_export, _df_res_export)
                st.download_button(
                    label=f"Descargar Cuadre en Excel (.xlsx) · {_domi_ex}",
                    data=_xlsx_bytes,
                    file_name=f"cuadre_{_domi_ex.replace(' ', '_')}_{_hoy_ex}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key="dl_cuadre_domi_xlsx_btn",
                )
        except Exception as _e_xlsx:
            st.caption(f"Nota exportación Excel: {_e_xlsx}")


    st.markdown("#### 📱 Novedades en Ruta y Envío Rápido por WhatsApp")
    facturas_lista = [str(x).strip() for x in pedidos_ruta["numero_factura"].tolist() if str(x).strip()]
    mapa_pedido_fac = {
        str(r["numero_factura"]).strip(): {
            "cliente": str(r.get("cliente") or "Cliente sin dato").strip(),
            "direccion": str(r.get("direccion") or "").strip(),
            "telefono": str(r.get("telefono") or "").strip(),
            "fecha_creacion": r.get("fecha_despacho") or r.get("fecha_creacion"),
        }
        for _, r in pedidos_ruta.iterrows()
    }

    nc1, nc2 = st.columns(2)
    with nc1:
        fac_nov = st.selectbox(
            "Factura / Pedido con novedad",
            options=facturas_lista if facturas_lista else ["SIN-FACTURA"],
            key=f"fac_nov_{key_turno}",
        )
        tipo_nov = st.selectbox(
            "Tipo de novedad",
            options=["Droguería cerrada", "Dirección errada", "Cliente no recibe", "Demora en vía", "Otra novedad"],
            key=f"tipo_nov_{key_turno}",
        )
    with nc2:
        detalle_nov = st.text_input(
            "Observación / detalle",
            placeholder="Ej. Cerrado hasta las 2:00 pm",
            key=f"det_nov_{key_turno}",
        )
        if st.button("Registrar Novedad del Turno", key=f"btn_reg_nov_{key_turno}", use_container_width=True):
            hora_now = datetime.now().strftime("%H:%M")
            ahora_full = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ahora_dia = datetime.now().strftime("%Y-%m-%d")
            info_p = mapa_pedido_fac.get(fac_nov, {})
            cli_nov = info_p.get("cliente", "Cliente sin dato")
            dir_nov = info_p.get("direccion", "")
            tel_nov = info_p.get("telefono", "")
            dt_ini_nov = _parse_dt(info_p.get("fecha_creacion"))
            mins_nov = max(0, int((datetime.now() - dt_ini_nov).total_seconds() // 60)) if dt_ini_nov else 0
            obs_limpia = (detalle_nov or "").strip()
            texto_nov = f"[{hora_now}] Fac {fac_nov} ({cli_nov}): {tipo_nov}" + (f" - {obs_limpia}" if obs_limpia else "")
            novedades_turno.append(texto_nov)
            for fn_nov in (
                lambda: registrar_novedad_ruta_db(
                    numero_factura=fac_nov,
                    cliente=cli_nov,
                    direccion=dir_nov,
                    telefono=tel_nov,
                    domiciliario=domi_activo,
                    jornada=jornada,
                    tipo_novedad=tipo_nov,
                    detalle=obs_limpia,
                    minutos_transcurridos=mins_nov,
                    fecha_hora=ahora_full,
                    fecha_dia=ahora_dia,
                ),
                lambda: sincronizar_novedad_a_sheets(
                    domiciliario=domi_activo,
                    jornada=jornada,
                    numero_factura=fac_nov,
                    cliente=cli_nov,
                    direccion=dir_nov,
                    telefono=tel_nov,
                    tipo_novedad=tipo_nov,
                    detalle=obs_limpia,
                    minutos_transcurridos=mins_nov,
                    fecha_hora=ahora_full,
                    fecha_dia=ahora_dia,
                ),
                lambda: registrar_bitacora_movimiento(
                    factura=fac_nov,
                    estacion="domiciliario",
                    accion="NOVEDAD_RUTA",
                    detalle=f"{tipo_nov}: {obs_limpia}",
                    usuario=usuario_bitacora,
                    nombre_responsable=responsable_bitacora,
                ),
            ):
                try:
                    fn_nov()
                except Exception:
                    pass
            st.success("Novedad registrada en el cierre del turno.")
            st.rerun()

    # Cargar novedades persistidas del turno en SQLite y combinarlas sin duplicados
    novedades_consolidadas: List[str] = list(novedades_turno)
    try:
        conn_nv = get_connection()
        try:
            rows_nv = conn_nv.execute(
                f"""SELECT fecha_hora, numero_factura, cliente, tipo_novedad, detalle
                   FROM novedades_ruta
                   WHERE TRIM(UPPER(COALESCE(domiciliario, ''))) IN ({domi_placeholders})
                     AND fecha_dia = date('now', 'localtime')
                     AND UPPER(COALESCE(jornada, 'AM')) = UPPER(?)
                   ORDER BY id ASC""",
                domi_aliases + (jornada,),
            ).fetchall()
            for rn in rows_nv:
                fh_nv = str(rn["fecha_hora"] or "")
                hhmm = fh_nv[11:16] if len(fh_nv) >= 16 else datetime.now().strftime("%H:%M")
                det_nv = str(rn["detalle"] or "").strip()
                txt_db = f"[{hhmm}] Fac {rn['numero_factura']} ({rn['cliente']}): {rn['tipo_novedad']}" + (f" - {det_nv}" if det_nv else "")
                if txt_db not in novedades_consolidadas:
                    novedades_consolidadas.append(txt_db)
        finally:
            conn_nv.close()
    except Exception:
        pass

    fecha_hora_cierre = datetime.now().strftime("%Y-%m-%d %H:%M")
    lineas_nov_msg = (
        "\n".join([f"  - {item}" for item in novedades_consolidadas])
        if novedades_consolidadas
        else "  - Sin novedades registradas"
    )

    mensaje_cierre = "\n".join([
        "📋 CIERRE DE TURNO - NEXTURA CONTROL",
        f"• Domiciliario: {domi_activo} | Jornada: {jornada}",
        f"• Fecha/Hora cierre: {fecha_hora_cierre}",
        f"• Despachados: {total_despachados} | Entregados: {entregados} | Devueltos: {devueltos} | Pendientes: {pendientes}",
        f"• Resumen de Recaudo: Efectivo ${total_efectivo:,.0f} | Transferencias/Otros ${total_transf_otros:,.0f} | Total Recaudado ${total_recaudado:,.0f} | Total Devuelto ${total_devuelto_valor:,.0f}",
        "• Novedades del turno:",
        lineas_nov_msg,
    ])

    st.text_area(
        "Mensaje automático para Supervisor (solo lectura)",
        value=mensaje_cierre,
        height=210,
        disabled=True,
        key=f"msg_wa_lock_{key_turno}",
    )

    supervisor_tel = "573209891038"
    wa_supervisor_url = f"https://wa.me/{supervisor_tel}?text={urllib.parse.quote(mensaje_cierre)}"
    st.link_button(
        "📲 Enviar Reporte / Novedad al Supervisor por WhatsApp",
        url=wa_supervisor_url,
        use_container_width=True,
    )

    hist_df = pedidos_ruta[pedidos_ruta["estado"].isin(["ENTREGADO", "DEVUELTO"])]
    hist_filas = [r for r in relacion_filas if r["Estado"] in ("ENTREGADO", "DEVUELTO")]
    with st.expander(f"Historial de Entregas Realizadas Hoy ({len(hist_df)})", expanded=False):
        if hist_df.empty:
            st.caption("Aún no hay entregas cerradas en esta ruta.")
        else:
            st.dataframe(pd.DataFrame(hist_filas), use_container_width=True, hide_index=True)

def render_estacion_supervisor(usuario: str, jornada: str, sonido_activo: bool) -> None:
    import sqlite3
    from pathlib import Path
    import altair as alt
    import pandas as pd
    import streamlit as st

    st.markdown(
        """
        <style>
        .nx-kpi {
            padding: 12px 14px;
            border-bottom: 2px solid #E2E8F0;
            margin-bottom: 8px;
        }
        .nx-kpi.primary {
            border-bottom-color: #09293E;
        }
        .nx-kpi.blue {
            border-bottom-color: #1F6AFF;
        }
        .nx-kpi.mint {
            border-bottom-color: #2FD1A2;
        }
        .nx-kpi-lbl {
            font-size: 0.78rem;
            color: #64748B;
            font-weight: 600;
            margin-bottom: 4px;
        }
        .nx-kpi-num {
            font-size: 1.55rem;
            color: #0B1C2D;
            font-weight: 700;
            line-height: 1.1;
        }
        .nx-kpi-note {
            font-size: 0.76rem;
            color: #475569;
            margin-top: 4px;
        }
        .nx-sec-title {
            font-size: 0.98rem;
            font-weight: 700;
            color: #09293E;
            margin: 8px 0 6px 0;
        }
        .nx-mini-box {
            padding: 10px 12px;
            background: #F8FAFC;
            border-radius: 8px;
            border: 1px solid #E2E8F0;
            margin-bottom: 8px;
        }
        .nx-mini-lbl {
            font-size: 0.76rem;
            color: #64748B;
            font-weight: 600;
        }
        .nx-mini-val {
            font-size: 1.1rem;
            color: #0B1C2D;
            font-weight: 700;
            margin-top: 2px;
        }
        .nx-mini-sub {
            font-size: 0.74rem;
            color: #64748B;
            margin-top: 2px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown("### Resumen Gerencial de Supervisión")
    st.caption("Control ejecutivo de operación: ventas por jornada, desempeño por domiciliario, usuarios y trazabilidad.")

    col_f_jor, col_f_dom = st.columns([1, 1.5])
    with col_f_jor:
        jornada_sup_f = st.selectbox("Jornada", ["Todas", "AM", "PM"], index=0, key="sup_main_jornada_f")
    with col_f_dom:
        domis_sup_opts = ["Todos"] + obtener_domiciliarios_activos_sheets()
        domi_sup_f = st.selectbox("Domiciliario", domis_sup_opts, index=0, key="sup_main_domi_f")

    db_path = Path("data/nextura_control.db")
    conn = None
    try:
        if db_path.exists():
            conn = sqlite3.connect(db_path)
    except Exception:
        conn = None

    def _safe_df(query: str, params=()) -> pd.DataFrame:
        if conn is None:
            return pd.DataFrame()
        try:
            return pd.read_sql_query(query, conn, params=params)
        except Exception:
            return pd.DataFrame()

    def _safe_val(query: str, params=(), default=0.0):
        if conn is None:
            return default
        try:
            cur = conn.cursor()
            row = cur.execute(query, params).fetchone()
            return row[0] if row and row[0] is not None else default
        except Exception:
            return default

    from core.supervisor_dashboard import (
        cargar_pedidos_unificados_supervisor,
        _render_analitica_domiciliarios_supervisor,
    )
    df_ped_sup = cargar_pedidos_unificados_supervisor()
    if not df_ped_sup.empty and jornada_sup_f in ("AM", "PM"):
        df_ped_sup = df_ped_sup[df_ped_sup["jornada"].astype(str).str.strip().str.upper() == jornada_sup_f]

    total_pedidos = int(len(df_ped_sup))
    dev_aprob = int(_safe_val("SELECT COALESCE(SUM(cantidad), 0) FROM devoluciones WHERE UPPER(COALESCE(estado, '')) LIKE '%APROB%'", default=0))
    dev_rech = int(_safe_val("SELECT COALESCE(SUM(cantidad), 0) FROM devoluciones WHERE UPPER(COALESCE(estado, '')) LIKE '%RECH%'", default=0))
    empaques_reg = int(_safe_val("SELECT COUNT(*) FROM evidencias_empaque", default=0))

    venta_am = 0.0
    venta_pm = 0.0
    ped_am = 0
    ped_pm = 0
    df_det_j = pd.DataFrame(columns=["Fecha", "Jornada", "Facturas", "Venta"])
    if not df_ped_sup.empty:
        df_j_tmp = df_ped_sup.copy()
        df_j_tmp["Fecha"] = df_j_tmp["fecha_creacion"].astype(str).str.slice(0, 10).replace("", "-")
        df_j_tmp["Jornada"] = df_j_tmp["jornada"].astype(str).str.strip().str.upper()
        venta_am = float(df_j_tmp[df_j_tmp["Jornada"] == "AM"]["valor_total"].sum())
        venta_pm = float(df_j_tmp[df_j_tmp["Jornada"] == "PM"]["valor_total"].sum())
        ped_am = int((df_j_tmp["Jornada"] == "AM").sum())
        ped_pm = int((df_j_tmp["Jornada"] == "PM").sum())
        df_det_j = (
            df_j_tmp.groupby(["Fecha", "Jornada"], as_index=False)
            .agg(Facturas=("numero_factura", "count"), Venta=("valor_total", "sum"))
            .sort_values("Fecha", ascending=False)
            .head(5)
        )

    venta_total = venta_am + venta_pm

    # Fila 1: 3 KPIs claros y espaciados
    k1, k2, k3 = st.columns(3)
    with k1:
        st.markdown(
            f'<div class="nx-kpi primary"><div class="nx-kpi-lbl">Venta Consolidada</div>'
            f'<div class="nx-kpi-num">${venta_total:,.0f}</div>'
            f'<div class="nx-kpi-note">AM: ${venta_am:,.0f} · PM: ${venta_pm:,.0f}</div></div>',
            unsafe_allow_html=True,
        )
    with k2:
        st.markdown(
            f'<div class="nx-kpi blue"><div class="nx-kpi-lbl">Pedidos / Facturas</div>'
            f'<div class="nx-kpi-num">{total_pedidos}</div>'
            f'<div class="nx-kpi-note">{ped_am} en AM · {ped_pm} en PM</div></div>',
            unsafe_allow_html=True,
        )
    with k3:
        st.markdown(
            f'<div class="nx-kpi mint"><div class="nx-kpi-lbl">Control Operativo</div>'
            f'<div class="nx-kpi-num">{empaques_reg} empaques</div>'
            f'<div class="nx-kpi-note">Devoluciones: {dev_aprob} aprob. / {dev_rech} rech.</div></div>',
            unsafe_allow_html=True,
        )

    # Fila 2: 2 columnas limpias (Jornadas vs Estados)
    c_izq, c_der = st.columns(2)

    with c_izq:
        st.markdown('<div class="nx-sec-title">Venta por Jornada (AM vs. PM)</div>', unsafe_allow_html=True)
        df_j_plot = pd.DataFrame({
            "Jornada": ["Jornada AM", "Jornada PM"],
            "Venta": [venta_am, venta_pm],
        })
        if venta_total > 0:
            ch_j = (
                alt.Chart(df_j_plot)
                .mark_bar(cornerRadiusEnd=4, color="#09293E", height=20)
                .encode(
                    y=alt.Y("Jornada:N", sort=None, title=None, axis=alt.Axis(labelAngle=0)),
                    x=alt.X("Venta:Q", title=None, axis=alt.Axis(tickCount=3)),
                    tooltip=["Jornada:N", alt.Tooltip("Venta:Q", format=",.0f")],
                )
                .properties(height=95)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(ch_j, use_container_width=True)
        else:
            st.caption("Sin montos registrados por jornada en el período actual (AM: $0 · PM: $0).")

        if not df_det_j.empty:
            st.dataframe(df_det_j, use_container_width=True, hide_index=True, height=145)

    with c_der:
        st.markdown('<div class="nx-sec-title">Pedidos por Estado Operativo</div>', unsafe_allow_html=True)
        if not df_ped_sup.empty:
            df_est = (
                df_ped_sup.groupby("estado", as_index=False)
                .agg(Pedidos=("numero_factura", "count"), Monto=("valor_total", "sum"))
                .rename(columns={"estado": "Estado"})
                .sort_values("Pedidos", ascending=False)
            )
        else:
            df_est = pd.DataFrame({
                "Estado": ["FACTURADO", "EN_RUTA", "ENTREGADO"],
                "Pedidos": [0, 0, 0],
                "Monto": [0.0, 0.0, 0.0],
            })
        if float(pd.to_numeric(df_est["Pedidos"], errors="coerce").fillna(0).sum()) > 0:
            ch_e = (
                alt.Chart(df_est)
                .mark_bar(cornerRadiusEnd=4, color="#1F6AFF", height=20)
                .encode(
                    y=alt.Y("Estado:N", sort="-x", title=None, axis=alt.Axis(labelAngle=0)),
                    x=alt.X("Pedidos:Q", title=None, axis=alt.Axis(tickCount=3)),
                    tooltip=["Estado:N", "Pedidos:Q", alt.Tooltip("Monto:Q", format=",.0f")],
                )
                .properties(height=95)
                .configure_view(strokeWidth=0)
            )
            st.altair_chart(ch_e, use_container_width=True)
        else:
            st.caption("Sin pedidos activos en transición en este momento.")
        st.dataframe(df_est, use_container_width=True, hide_index=True, height=145)

    # Fila 3: 3 bloques compactos de control
    b1, b2, b3 = st.columns(3)
    with b1:
        st.markdown(
            '<div class="nx-mini-box"><div class="nx-mini-lbl">Inventario Valorizado</div>'
            '<div class="nx-mini-val">$0</div>'
            '<div class="nx-mini-sub">Bodega y Estantería · Sin registros</div></div>',
            unsafe_allow_html=True,
        )
    with b2:
        st.markdown(
            f'<div class="nx-mini-box"><div class="nx-mini-lbl">Devoluciones</div>'
            f'<div class="nx-mini-val">{dev_aprob + dev_rech} und</div>'
            f'<div class="nx-mini-sub">Aprobadas: {dev_aprob} · Rechazadas: {dev_rech}</div></div>',
            unsafe_allow_html=True,
        )
    with b3:
        pend_emp = max(total_pedidos - empaques_reg, 0)
        st.markdown(
            f'<div class="nx-mini-box"><div class="nx-mini-lbl">Evidencias de Empaque</div>'
            f'<div class="nx-mini-val">{empaques_reg} / {total_pedidos}</div>'
            f'<div class="nx-mini-sub">Pendientes por registrar: {pend_emp}</div></div>',
            unsafe_allow_html=True,
        )

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    st.divider()
    _render_analitica_domiciliarios_supervisor(jornada_sup_f, domi_filtro=domi_sup_f, mostrar_tarjetas=True)

    st.divider()
    tab_adm, tab_bit, tab_rutas = st.tabs([
        "Usuarios y Módulos",
        "Trazabilidad por Responsable",
        "Rutas y Domiciliarios",
    ])

    with tab_adm:
        st.markdown("#### Gestión de Usuarios y Módulos (Google Sheets)")
        col_u_new, col_u_list = st.columns([1.1, 1.4])

        with col_u_new:
            st.markdown("**Crear nuevo usuario**")
            with st.form("form_crear_usuario_sup", clear_on_submit=True):
                n_usr = st.text_input("Usuario *", placeholder="Ej: empaque2")
                n_pwd = st.text_input("Contraseña *", type="password", placeholder="••••••••")
                n_nom = st.text_input("Nombre completo *", placeholder="Ej: Laura Pérez")
                n_est = st.selectbox(
                    "Estación asignada *",
                    ["facturacion", "preparacion", "empaque", "domiciliario", "cierre", "supervisor"],
                )
                n_emp = st.text_input("Empresa", value="Distribuciones M&D")
                n_act = st.selectbox("Activo", ["SI", "NO"], index=0)
                if st.form_submit_button("➕ Guardar Usuario en Sheets", type="primary", use_container_width=True):
                    ok_cu, msg_cu = crear_usuario_sheets(
                        usuario=n_usr,
                        password=n_pwd,
                        nombre_completo=n_nom,
                        estacion=n_est,
                        activo=n_act,
                        empresa=n_emp,
                    )
                    if ok_cu:
                        st.success(msg_cu)
                        st.rerun()
                    else:
                        st.error(msg_cu)

        with col_u_list:
            st.markdown("**Activar / Desactivar usuarios**")
            lista_usrs = leer_usuarios_sheets()
            if lista_usrs:
                df_usrs = pd.DataFrame(lista_usrs)[["usuario", "nombre_completo", "estacion", "activo", "empresa"]]
                st.dataframe(df_usrs, use_container_width=True, hide_index=True, height=195)
                c_sel_u, c_btn_on, c_btn_off = st.columns([2, 1, 1])
                with c_sel_u:
                    usr_sel = st.selectbox(
                        "Usuario a modificar",
                        [u["usuario"] for u in lista_usrs],
                        key="sup_usr_toggle_sel",
                    )
                with c_btn_on:
                    if st.button("✅ Activar", key="sup_btn_usr_on", use_container_width=True):
                        ok_u, msg_u = actualizar_estado_usuario_sheets(usr_sel, "SI")
                        st.success(msg_u) if ok_u else st.error(msg_u)
                        if ok_u:
                            st.rerun()
                with c_btn_off:
                    if st.button("⛔ Desactivar", key="sup_btn_usr_off", use_container_width=True):
                        ok_u, msg_u = actualizar_estado_usuario_sheets(usr_sel, "NO")
                        st.success(msg_u) if ok_u else st.error(msg_u)
                        if ok_u:
                            st.rerun()
            else:
                st.info("No hay usuarios cargados en Google Sheets o sin conexión.")

        st.markdown("---")
        st.markdown("**Habilitar / Deshabilitar módulos (`Config_Modulos`)**")
        lista_mods = leer_config_modulos_sheets()
        if lista_mods:
            cols_mod = st.columns(3)
            for idx_m, mod in enumerate(lista_mods):
                with cols_mod[idx_m % 3]:
                    esta_hab = mod["habilitado"] == "SI"
                    estado_lbl = "🟢 SI" if esta_hab else "🔴 NO"
                    st.caption(f"**{mod['nombre_visible']}** (`{mod['modulo_key']}`): {estado_lbl}")
                    nuevo_val = "NO" if esta_hab else "SI"
                    btn_txt = "Deshabilitar" if esta_hab else "Habilitar"
                    if st.button(btn_txt, key=f"sup_mod_tog_{mod['modulo_key']}", use_container_width=True):
                        ok_m, msg_m = actualizar_estado_modulo_sheets(mod["modulo_key"], nuevo_val)
                        st.success(msg_m) if ok_m else st.error(msg_m)
                        if ok_m:
                            st.rerun()
        else:
            st.info("No se encontró configuración de módulos en Google Sheets.")

    with tab_bit:
        st.markdown("#### Productividad y Bitácora de Movimientos por Responsable")
        bitacora_raw = leer_bitacora_movimientos_sheets()
        if bitacora_raw:
            df_bit = pd.DataFrame(bitacora_raw)
            if "nombre_responsable" not in df_bit.columns:
                df_bit["nombre_responsable"] = df_bit.get("usuario", "Sin dato")
            responsables = ["Todos"] + sorted(
                {str(x).strip() for x in df_bit["nombre_responsable"].tolist() if str(x).strip()}
            )
            resp_sel = st.selectbox(
                "Filtrar por nombre_responsable",
                responsables,
                index=0,
                key="sup_filtro_responsable",
            )
            df_bit_f = df_bit if resp_sel == "Todos" else df_bit[df_bit["nombre_responsable"].astype(str).str.strip() == resp_sel]

            # Resumen de productividad por responsable
            df_prod = (
                df_bit_f.groupby(["nombre_responsable", "estacion"], as_index=False)
                .agg(Movimientos=("accion", "count"))
                .sort_values("Movimientos", ascending=False)
            )
            st.markdown("**Resumen de productividad por responsable**")
            st.dataframe(df_prod, use_container_width=True, hide_index=True, height=180)

            st.markdown("**Detalle de movimientos (`Bitacora_Movimientos`)**")
            st.dataframe(df_bit_f.iloc[::-1], use_container_width=True, hide_index=True, height=260)
        else:
            st.info("Aún no hay movimientos registrados en `Bitacora_Movimientos`.")

    with tab_rutas:
        st.markdown("#### Orden de Ruta y Movimientos por Domiciliario")
        domis_sup = ["Todos"] + obtener_domiciliarios_activos_sheets()
        col_fd, col_fr = st.columns(2)
        with col_fd:
            domi_sup_sel = st.selectbox(
                "Filtrar por Domiciliario",
                domis_sup,
                index=0,
                key="sup_ruta_domi_sel",
            )

        bitacora_rutas = leer_bitacora_movimientos_sheets()
        resp_opts = ["Todos"]
        if bitacora_rutas:
            resp_opts += sorted(
                {str(r.get("nombre_responsable") or "").strip() for r in bitacora_rutas if str(r.get("nombre_responsable") or "").strip()}
            )
        with col_fr:
            resp_sup_sel = st.selectbox(
                "Filtrar por nombre_responsable",
                resp_opts,
                index=0,
                key="sup_ruta_resp_sel",
            )

        # 1. Orden de ruta sugerido (#1, #2, ...) para entregas pendientes EN_RUTA
        st.markdown("**Orden sugerido de entregas pendientes (`EN_RUTA`)**")
        if not df_ped_sup.empty:
            df_en_ruta_sup = df_ped_sup[df_ped_sup["estado"].astype(str).str.upper().str.strip() == "EN_RUTA"].copy()
            if not df_en_ruta_sup.empty:
                if domi_sup_sel != "Todos":
                    aliases_sel = {a.upper() for a in obtener_aliases_domiciliario(domi_sup_sel)}
                    aliases_sel.add(domi_sup_sel.strip().upper())
                    df_en_ruta_sup = df_en_ruta_sup[
                        df_en_ruta_sup["domiciliario"].astype(str).str.strip().str.upper().isin(aliases_sel)
                    ]

                if df_en_ruta_sup.empty:
                    st.info(f"No hay entregas pendientes EN_RUTA para {domi_sup_sel}.")
                else:
                    grupos_domi = df_en_ruta_sup.groupby("domiciliario", dropna=False)
                    for domi_nom, df_grp in grupos_domi:
                        df_ord_sup = _ordenar_entregas_por_cercania(df_grp)
                        st.caption(f"🛵 **{domi_nom or 'Sin asignar'}** ({len(df_ord_sup)} pendientes)")
                        cols_vis = [c for c in ["orden_ruta", "numero_factura", "cliente", "direccion", "valor_total", "metodo_pago", "jornada"] if c in df_ord_sup.columns]
                        st.dataframe(
                            df_ord_sup[cols_vis].rename(columns={"orden_ruta": "#", "numero_factura": "Factura", "cliente": "Cliente", "direccion": "Dirección", "valor_total": "Valor", "metodo_pago": "Medio Pago", "jornada": "Jornada"}),
                            use_container_width=True,
                            hide_index=True,
                            height=min(240, 42 + 35 * len(df_ord_sup)),
                        )
            else:
                st.info("No hay pedidos EN_RUTA en este momento.")
        else:
            st.info("Sin datos de pedidos disponibles.")

        # 2. Movimientos / Entregas filtrados por domiciliario y nombre_responsable
        st.markdown("**Entregas y movimientos de ruta (`Bitacora_Movimientos`)**")
        if bitacora_rutas:
            df_br = pd.DataFrame(bitacora_rutas)
            if "estacion" in df_br.columns:
                df_br_dom = df_br[df_br["estacion"].astype(str).str.lower().isin(["domiciliario", "ruta"])].copy()
                if df_br_dom.empty:
                    df_br_dom = df_br.copy()
            else:
                df_br_dom = df_br.copy()

            if domi_sup_sel != "Todos":
                aliases_sel = {a.upper() for a in obtener_aliases_domiciliario(domi_sup_sel)}
                aliases_sel.add(domi_sup_sel.strip().upper())
                mask_d = (
                    df_br_dom.get("nombre_responsable", pd.Series("", index=df_br_dom.index)).astype(str).str.strip().str.upper().isin(aliases_sel)
                    | df_br_dom.get("detalle", pd.Series("", index=df_br_dom.index)).astype(str).str.upper().str.contains(domi_sup_sel.strip().upper(), na=False)
                )
                df_br_dom = df_br_dom[mask_d]

            if resp_sup_sel != "Todos" and "nombre_responsable" in df_br_dom.columns:
                df_br_dom = df_br_dom[df_br_dom["nombre_responsable"].astype(str).str.strip() == resp_sup_sel]

            if df_br_dom.empty:
                st.info("No hay movimientos para el filtro seleccionado.")
            else:
                st.dataframe(df_br_dom.iloc[::-1], use_container_width=True, hide_index=True, height=240)
        else:
            st.info("Aún no hay movimientos registrados en `Bitacora_Movimientos`.")
def normalizar_clave_estacion(clave: str) -> str:
    val = (clave or "").strip().upper()
    alias = {
        "SUPERVISION": "SUPERVISION_GENERAL",
        "SUPERVISOR": "SUPERVISION_GENERAL",
        "ADMIN": "SUPERVISION_GENERAL",
    }
    return alias.get(val, val)
