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
    registrar_gasto_domicilio_sheets,
    leer_gastos_domicilios_sheets,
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

def render_estacion_ruta(usuario: str, jornada: str, sonido_activo: bool) -> None:
    import re
    import urllib.parse

    st.markdown("### 🛵 Ruta Domiciliarios · Control Contable y Cuadre de Caja")
    st.caption("Carga rápida desde Excel, registro de entregas/abonos, compras externas y cuadre de caja final.")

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

    if "ruta_flash_msg" in st.session_state:
        _f_tipo, _f_txt = st.session_state.pop("ruta_flash_msg")
        if _f_tipo == "success":
            st.success(_f_txt)
        elif _f_tipo == "warning":
            st.warning(_f_txt)
        else:
            st.error(_f_txt)

    # 1. Carga rápida desde Excel (N.° de Factura y Valor opcional)
    with st.expander("📥 Cargar Facturas desde Excel (N.° de Factura y Valor opcional)", expanded=False):
        st.caption("Pega desde Excel una factura por línea (ej: `FE 28054`) o pares `Factura` + `Valor` separados por tabulación, coma o espacio.")
        texto_excel = st.text_area(
            "Pegar facturas desde Excel",
            placeholder="FE 28054\t145000\nFE 28055\t89000\nFE 28056",
            height=110,
            key="domi_excel_paste",
        )
        if st.button("📥 Cargar Facturas a Ruta", key="domi_btn_cargar_excel", use_container_width=True):
            lineas = [ln.strip() for ln in (texto_excel or "").splitlines() if ln.strip()]
            if not lineas:
                st.warning("Pega al menos una línea con el N.° de Factura.")
            else:
                ahora_xl = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                cargadas = 0
                conn_xl = get_connection()
                try:
                    for ln in lineas:
                        partes = re.split(r"[\t,;]+|\s{2,}", ln)
                        if len(partes) == 1 and " " in ln:
                            tokens = ln.rsplit(" ", 1)
                            num_cand = re.sub(r"[^\d.]", "", tokens[1])
                            if num_cand and len(num_cand) >= 3:
                                partes = tokens
                        fac_xl = str(partes[0]).strip().upper()
                        if not fac_xl:
                            continue
                        val_xl = 0.0
                        if len(partes) > 1:
                            val_clean = re.sub(r"[^\d.]", "", str(partes[1]).replace(",", ""))
                            try:
                                val_xl = float(val_clean) if val_clean else 0.0
                            except Exception:
                                val_xl = 0.0

                        existe = conn_xl.execute("SELECT 1 FROM pedidos WHERE numero_factura = ?", (fac_xl,)).fetchone()
                        if existe:
                            if val_xl > 0:
                                conn_xl.execute(
                                    "UPDATE pedidos SET estado = 'EN_RUTA', domiciliario = ?, jornada = ?, valor_total = ?, hora_salida_ruta = COALESCE(hora_salida_ruta, ?) WHERE numero_factura = ?",
                                    (domi_activo, jornada, val_xl, ahora_xl, fac_xl),
                                )
                            else:
                                conn_xl.execute(
                                    "UPDATE pedidos SET estado = 'EN_RUTA', domiciliario = ?, jornada = ?, hora_salida_ruta = COALESCE(hora_salida_ruta, ?) WHERE numero_factura = ?",
                                    (domi_activo, jornada, ahora_xl, fac_xl),
                                )
                        else:
                            conn_xl.execute(
                                """INSERT INTO pedidos (
                                    numero_factura, cliente, direccion, telefono, estado, oleada,
                                    domiciliario, jornada, fecha_creacion, usuario_creacion,
                                    total_unidades, valor_total, metodo_pago, hora_salida_ruta
                                ) VALUES (?, 'Cliente ruta', '', '', 'EN_RUTA', ?, ?, ?, ?, ?, 1, ?, 'Efectivo', ?)""",
                                (fac_xl, jornada, domi_activo, jornada, ahora_xl, usuario_bitacora, val_xl, ahora_xl),
                            )
                        try:
                            sincronizar_factura_a_sheets(
                                numero_factura=fac_xl,
                                cliente="Cliente ruta",
                                despacho=jornada,
                                domiciliario=domi_activo,
                                total_unidades=1,
                                valor_total=val_xl,
                                metodo_pago="Efectivo",
                                estado="EN_RUTA",
                                usuario=usuario_bitacora,
                                jornada=jornada,
                                responsable=responsable_bitacora,
                            )
                            registrar_bitacora_movimiento(
                                factura=fac_xl,
                                estacion="domiciliario",
                                accion="CARGA_EXCEL_RUTA",
                                detalle=f"Jornada {jornada} | Cargada en ruta (${val_xl:,.0f})",
                                usuario=usuario_bitacora,
                                nombre_responsable=responsable_bitacora,
                            )
                        except Exception:
                            pass
                        cargadas += 1
                    conn_xl.commit()
                finally:
                    conn_xl.close()
                try:
                    st.cache_data.clear()
                except Exception:
                    pass
                st.session_state["ruta_flash_msg"] = ("success", f"{cargadas} factura(s) cargada(s) a EN_RUTA para {domi_activo}.")
                st.rerun()

    # Consultar pedidos del domiciliario en SQLite
    conn = get_connection()
    try:
        pedidos_ruta = pd.read_sql_query(
            f"""
            SELECT
                numero_factura,
                COALESCE(cliente, 'Cliente ruta') AS cliente,
                COALESCE(direccion, '') AS direccion,
                COALESCE(telefono, '') AS telefono,
                estado,
                COALESCE(oleada, '') AS despacho,
                COALESCE(total_unidades, 1) AS total_unidades,
                COALESCE(valor_total, 0.0) AS valor_total,
                COALESCE(metodo_pago, 'Efectivo') AS metodo_pago,
                COALESCE(valor_abonado, 0.0) AS valor_abonado,
                COALESCE(saldo_pendiente, 0.0) AS saldo_pendiente,
                COALESCE(motivo_devolucion, '') AS motivo_devolucion,
                fecha_creacion,
                COALESCE(hora_salida_ruta, '') AS fecha_despacho,
                COALESCE(fecha_entrega, '') AS fecha_entrega
            FROM pedidos
            WHERE TRIM(UPPER(COALESCE(domiciliario, ''))) IN ({domi_placeholders})
              AND UPPER(COALESCE(jornada, 'AM')) = UPPER(?)
              AND date(fecha_creacion) = date('now', 'localtime')
            ORDER BY
                CASE estado
                    WHEN 'EN_RUTA' THEN 1
                    WHEN 'ENTREGADO' THEN 2
                    WHEN 'DEVUELTO' THEN 3
                    ELSE 4
                END,
                fecha_creacion ASC
            """,
            conn,
            params=domi_aliases + (jornada,),
        )
    finally:
        conn.close()

    if pedidos_ruta.empty:
        pedidos_ruta = pd.DataFrame(columns=[
            "numero_factura", "cliente", "direccion", "telefono", "estado",
            "despacho", "total_unidades", "valor_total", "metodo_pago",
            "valor_abonado", "saldo_pendiente", "motivo_devolucion",
            "fecha_creacion", "fecha_despacho", "fecha_entrega",
        ])

    pedidos_ruta["estado"] = (
        pedidos_ruta["estado"].astype(str).str.strip().str.upper()
        .replace({"ENTREGADA": "ENTREGADO", "DEVUELTA": "DEVUELTO"})
    )

    # 2. Registro simple de Factura, Valor, Abono y Medio de Pago
    st.markdown("#### Registro de Entrega, Abono o Devolución")
    en_ruta_df = pedidos_ruta[pedidos_ruta["estado"] == "EN_RUTA"]
    opciones_fac = ["Escribir nueva factura..."] + [str(f).strip() for f in en_ruta_df["numero_factura"].tolist() if str(f).strip()]
    mapa_en_ruta = {
        str(r["numero_factura"]).strip(): r
        for _, r in en_ruta_df.iterrows()
    }

    with st.container(border=True):
        c_sel1, c_sel2 = st.columns([1.4, 1])
        with c_sel1:
            idx_ini = 1 if len(opciones_fac) > 1 else 0
            fac_pick = st.selectbox("Seleccionar Factura pendiente", opciones_fac, index=idx_ini, key="domi_reg_fac_pick")
            if fac_pick == "Escribir nueva factura...":
                fac_reg = st.text_input("N.° de Factura *", placeholder="Ej: FE 28054", key="domi_reg_fac_txt").strip().upper()
                val_sug = 0.0
                cli_sug = "Cliente ruta"
            else:
                fac_reg = fac_pick
                info_r = mapa_en_ruta.get(fac_reg, {})
                val_sug = float(info_r.get("valor_total") or 0.0)
                cli_sug = str(info_r.get("cliente") or "Cliente ruta")
                st.caption(f"Cliente: **{cli_sug}**")

        with c_sel2:
            val_reg = st.number_input(
                "Valor Total ($) *",
                min_value=0.0,
                value=float(val_sug),
                step=1000.0,
                format="%.0f",
                key=f"domi_reg_val_{fac_pick}",
            )

        medio_reg = st.selectbox(
            "Estado / Medio de Pago *",
            ["Efectivo", "Nequi / Transf.", "Ya Pagado", "Datáfono", "Abono", "Devuelto / Novedad"],
            key="domi_reg_medio",
        )

        valor_abono = 0.0
        saldo_pend = 0.0
        medio_abono = "Efectivo"
        motivo_dev = ""
        obs_dev = ""

        if medio_reg == "Abono":
            ca1, ca2 = st.columns(2)
            with ca1:
                valor_abono = st.number_input(
                    "Valor Abonado ($) *",
                    min_value=0.0,
                    value=0.0,
                    step=1000.0,
                    format="%.0f",
                    key="domi_reg_abono_val",
                )
            with ca2:
                medio_abono = st.selectbox(
                    "Medio de Pago del Abono *",
                    ["Efectivo", "Nequi / Transf.", "Datáfono"],
                    key="domi_reg_abono_mp",
                )
            saldo_pend = max(0.0, float(val_reg) - float(valor_abono))
            st.info(f"Saldo Pendiente calculado: **${saldo_pend:,.0f}** (Valor Total ${val_reg:,.0f} - Abonado ${valor_abono:,.0f})")
        elif medio_reg == "Devuelto / Novedad":
            cd1, cd2 = st.columns(2)
            with cd1:
                motivo_dev = st.selectbox(
                    "Motivo / Novedad",
                    ["Droguería cerrada", "Dirección errada", "Cliente no recibe", "Rechazo parcial / avería", "Otra novedad"],
                    key="domi_reg_motivo_dev",
                )
            with cd2:
                obs_dev = st.text_input("Observación", placeholder="Detalle breve...", key="domi_reg_obs_dev")

        if st.button("✅ Confirmar Registro", key="domi_btn_confirmar_reg", type="primary", use_container_width=True):
            if not fac_reg:
                st.warning("Ingresa o selecciona un N.° de Factura.")
            else:
                ahora_reg = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                conn_chk = get_connection()
                try:
                    ex = conn_chk.execute("SELECT 1 FROM pedidos WHERE numero_factura = ?", (fac_reg,)).fetchone()
                    if not ex:
                        conn_chk.execute(
                            """INSERT INTO pedidos (
                                numero_factura, cliente, direccion, telefono, estado, oleada,
                                domiciliario, jornada, fecha_creacion, usuario_creacion,
                                total_unidades, valor_total, metodo_pago, hora_salida_ruta
                            ) VALUES (?, ?, '', '', 'EN_RUTA', ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                            (fac_reg, cli_sug, jornada, domi_activo, jornada, ahora_reg, usuario_bitacora, float(val_reg), medio_reg, ahora_reg),
                        )
                        conn_chk.commit()
                finally:
                    conn_chk.close()

                if medio_reg == "Devuelto / Novedad":
                    det_dev = f"{motivo_dev}" + (f" - {obs_dev.strip()}" if obs_dev.strip() else "")
                    for fn_d in (
                        lambda: registrar_devolucion_ruta(fac_reg, domi_activo, motivo_dev, obs_dev.strip()),
                        lambda: registrar_novedad_ruta_db(
                            numero_factura=fac_reg, cliente=cli_sug, direccion="", telefono="",
                            domiciliario=domi_activo, jornada=jornada, tipo_novedad=motivo_dev,
                            detalle=obs_dev.strip(), minutos_transcurridos=0,
                            fecha_hora=ahora_reg, fecha_dia=ahora_reg[:10],
                        ),
                        lambda: sincronizar_novedad_a_sheets(
                            domiciliario=domi_activo, jornada=jornada, numero_factura=fac_reg,
                            cliente=cli_sug, direccion="", telefono="", tipo_novedad=motivo_dev,
                            detalle=obs_dev.strip(), minutos_transcurridos=0,
                            fecha_hora=ahora_reg, fecha_dia=ahora_reg[:10],
                        ),
                        lambda: sincronizar_factura_a_sheets(
                            numero_factura=fac_reg, cliente=cli_sug, despacho=jornada,
                            domiciliario=domi_activo, total_unidades=1, valor_total=float(val_reg),
                            metodo_pago="Devuelto", estado="DEVUELTO", usuario=usuario_bitacora,
                            jornada=jornada, responsable=responsable_bitacora,
                        ),
                        lambda: registrar_bitacora_movimiento(
                            factura=fac_reg, estacion="domiciliario", accion="DEVOLUCION_NOVEDAD_RUTA",
                            detalle=f"Jornada {jornada} | {det_dev}",
                            usuario=usuario_bitacora, nombre_responsable=responsable_bitacora,
                        ),
                    ):
                        try:
                            fn_d()
                        except Exception:
                            pass
                    ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                    st.session_state["ruta_flash_msg"] = ("warning", f"Factura {fac_reg} registrada como DEVUELTO ({motivo_dev}).")
                    st.rerun()
                else:
                    mp_final = f"Abono - {medio_abono}" if medio_reg == "Abono" else medio_reg
                    abono_final = float(valor_abono) if medio_reg == "Abono" else float(val_reg)
                    saldo_final = float(saldo_pend) if medio_reg == "Abono" else 0.0
                    ok_e, err_e, ped_u = marcar_pedido_entregado_ruta(
                        numero_factura=fac_reg,
                        usuario_entrega=domi_activo,
                        valor_total=float(val_reg),
                        metodo_pago=mp_final,
                        valor_abonado=abono_final,
                        saldo_pendiente=saldo_final,
                    )
                    if ok_e:
                        try:
                            sincronizar_factura_a_sheets(
                                numero_factura=fac_reg,
                                cliente=(ped_u or {}).get("cliente", cli_sug),
                                despacho=jornada,
                                domiciliario=domi_activo,
                                total_unidades=int((ped_u or {}).get("total_unidades") or 1),
                                valor_total=float(val_reg),
                                metodo_pago=mp_final,
                                estado="ENTREGADO",
                                usuario=usuario_bitacora,
                                jornada=jornada,
                                fecha_entrega=ahora_reg,
                                responsable=responsable_bitacora,
                                valor_abonado=abono_final,
                                saldo_pendiente=saldo_final,
                            )
                            registrar_bitacora_movimiento(
                                factura=fac_reg,
                                estacion="domiciliario",
                                accion="ENTREGA_PEDIDO",
                                detalle=f"Jornada {jornada} | {mp_final} | Total: ${val_reg:,.0f}" + (f" | Abono: ${abono_final:,.0f} | Saldo: ${saldo_final:,.0f}" if medio_reg == "Abono" else ""),
                                usuario=usuario_bitacora,
                                nombre_responsable=responsable_bitacora,
                            )
                        except Exception:
                            pass
                        ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                        st.session_state["ruta_flash_msg"] = ("success", f"Factura {fac_reg} registrada ({mp_final}).")
                        st.rerun()
                    else:
                        st.error(err_e)

    # 3. Compras Externas / Gastos con dinero de la caja
    st.markdown("#### Compras Externas / Gastos")
    with st.form("form_compra_externa_domi", clear_on_submit=True):
        cg1, cg2, cg3, cg4 = st.columns([1.8, 1, 1.3, 1])
        with cg1:
            g_concepto = st.text_input("Concepto / Producto comprado *", placeholder="Ej: Gasolina / Bolsa / Compra farmacia")
        with cg2:
            g_valor = st.number_input("Valor pagado ($) *", min_value=0.0, step=1000.0, format="%.0f")
        with cg3:
            g_lugar = st.text_input("Lugar / Proveedor o Factura (opcional)", placeholder="Ej: Estación Terpel / FE-123")
        with cg4:
            g_medio = st.selectbox("Medio usado", ["Efectivo", "Nequi / Transf."], index=0)

        if st.form_submit_button("🧾 Registrar Compra Externa / Gasto", use_container_width=True):
            ok_g, msg_g = registrar_gasto_domicilio_sheets(
                concepto=g_concepto,
                valor=g_valor,
                lugar_factura=g_lugar,
                medio_pago=g_medio,
                jornada=jornada,
                domiciliario=domi_activo,
                usuario=usuario_bitacora,
                nombre_responsable=responsable_bitacora,
            )
            if ok_g:
                st.session_state["ruta_flash_msg"] = ("success", msg_g)
                st.rerun()
            else:
                st.error(msg_g)

    # 4. Cuadre de Caja Final
    st.divider()
    st.markdown(f"#### 💰 Cuadre de Caja Final · {domi_activo} ({jornada})")

    total_facturas = len(pedidos_ruta)
    entregadas_df = pedidos_ruta[pedidos_ruta["estado"] == "ENTREGADO"]
    total_entregadas = len(entregadas_df)

    total_efectivo = 0.0
    total_nequi_transf = 0.0
    total_datafono = 0.0
    total_ya_pagado = 0.0
    total_saldo_pendiente = 0.0
    relacion_filas = []

    for _, row in pedidos_ruta.iterrows():
        fac = str(row["numero_factura"] or "").strip()
        cli = str(row["cliente"] or "Cliente ruta").strip()
        est = str(row["estado"] or "").strip()
        mpago = str(row["metodo_pago"] or "Efectivo").strip()
        val_num = float(row["valor_total"] or 0.0)
        abono_num = float(row.get("valor_abonado") or 0.0)
        saldo_num = float(row.get("saldo_pendiente") or 0.0)

        mp_up = mpago.upper()
        recaudado_fac = 0.0
        if est == "ENTREGADO":
            if "ABONO" in mp_up:
                monto_rec = abono_num if abono_num > 0 else max(0.0, val_num - saldo_num)
                recaudado_fac = monto_rec
                total_saldo_pendiente += saldo_num
                if "NEQUI" in mp_up or "TRANSF" in mp_up:
                    total_nequi_transf += monto_rec
                elif "DATAFONO" in mp_up or "DATÁFONO" in mp_up:
                    total_datafono += monto_rec
                else:
                    total_efectivo += monto_rec
            elif "EFECTIVO" in mp_up:
                recaudado_fac = val_num
                total_efectivo += val_num
            elif "NEQUI" in mp_up or "TRANSFER" in mp_up or "DAVIPLATA" in mp_up or "BANCOLOMBIA" in mp_up:
                recaudado_fac = val_num
                total_nequi_transf += val_num
            elif "DATAFONO" in mp_up or "DATÁFONO" in mp_up:
                recaudado_fac = val_num
                total_datafono += val_num
            elif "YA PAGADO" in mp_up or "ANTICIPADO" in mp_up:
                recaudado_fac = val_num
                total_ya_pagado += val_num
            else:
                recaudado_fac = val_num
                total_efectivo += val_num

        relacion_filas.append({
            "Factura": fac,
            "Cliente": cli,
            "Estado": est,
            "Medio de Pago": mpago,
            "Valor Total": f"${val_num:,.0f}",
            "Recaudado": f"${recaudado_fac:,.0f}",
            "Saldo Pendiente": f"${saldo_num:,.0f}",
        })

    gastos_hoy_rows = []
    try:
        conn_g = get_connection()
        gastos_db = pd.read_sql_query(
            f"""SELECT fecha_hora, concepto, valor, COALESCE(lugar_factura, '') AS lugar_factura, COALESCE(medio_pago, 'Efectivo') AS medio_pago
                FROM gastos_domicilios
                WHERE TRIM(UPPER(COALESCE(domiciliario, ''))) IN ({domi_placeholders})
                  AND UPPER(COALESCE(jornada, 'AM')) = UPPER(?)
                  AND fecha_dia = date('now', 'localtime')
                ORDER BY id DESC""",
            conn_g,
            params=domi_aliases + (jornada,),
        )
        conn_g.close()
        if not gastos_db.empty:
            gastos_hoy_rows = gastos_db.to_dict("records")
    except Exception:
        gastos_hoy_rows = []

    total_gastos = sum(float(g.get("valor") or 0.0) for g in gastos_hoy_rows)
    total_gastos_efectivo = sum(
        float(g.get("valor") or 0.0)
        for g in gastos_hoy_rows
        if "EFECTIVO" in str(g.get("medio_pago") or "EFECTIVO").upper()
    )
    efectivo_neto_entregar = total_efectivo - total_gastos_efectivo

    q1, q2, q3, q4 = st.columns(4)
    q1.metric("Facturas / Entregadas", f"{total_facturas} / {total_entregadas}")
    q2.metric("Efectivo Recaudado", f"${total_efectivo:,.0f}")
    q3.metric("Nequi / Transf.", f"${total_nequi_transf:,.0f}")
    q4.metric("Datáfono", f"${total_datafono:,.0f}")

    q5, q6, q7, q8 = st.columns(4)
    q5.metric("Ya Pagado", f"${total_ya_pagado:,.0f}")
    q6.metric("Saldo Pendiente (Abonos)", f"${total_saldo_pendiente:,.0f}")
    q7.metric("(-) Compras Externas", f"${total_gastos:,.0f}", help=f"En efectivo: ${total_gastos_efectivo:,.0f}")
    q8.metric("(=) Efectivo Neto a Entregar", f"${efectivo_neto_entregar:,.0f}")

    if relacion_filas:
        st.dataframe(pd.DataFrame(relacion_filas), use_container_width=True, hide_index=True)
    else:
        st.caption(f"Sin facturas registradas hoy para {domi_activo}.")

    if gastos_hoy_rows:
        st.caption("**Detalle de Compras Externas / Gastos del turno:**")
        st.dataframe(pd.DataFrame(gastos_hoy_rows), use_container_width=True, hide_index=True)

    try:
        _hoy_ex = datetime.now().strftime("%Y-%m-%d")
        _df_det_ex = pd.DataFrame(relacion_filas) if relacion_filas else pd.DataFrame([{"Factura": "Sin registros"}])
        _df_res_ex = pd.DataFrame([
            {"Concepto": "Facturas / Entregadas", "Valor": f"{total_facturas} / {total_entregadas}"},
            {"Concepto": "Efectivo Recaudado", "Valor": total_efectivo},
            {"Concepto": "Nequi / Transf.", "Valor": total_nequi_transf},
            {"Concepto": "Datáfono", "Valor": total_datafono},
            {"Concepto": "Ya Pagado", "Valor": total_ya_pagado},
            {"Concepto": "Saldo Pendiente (Abonos)", "Valor": total_saldo_pendiente},
            {"Concepto": "(-) Compras Externas Efectivo", "Valor": total_gastos_efectivo},
            {"Concepto": "(=) Efectivo Neto a Entregar", "Valor": efectivo_neto_entregar},
        ])
        _xlsx_bytes = _generar_excel_cuadre_domi(_df_det_ex, _df_res_ex)
        st.download_button(
            label=f"Descargar Cuadre en Excel (.xlsx) · {domi_activo}",
            data=_xlsx_bytes,
            file_name=f"cuadre_{domi_activo.replace(' ', '_')}_{_hoy_ex}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
            key="dl_cuadre_domi_xlsx_btn",
        )
    except Exception:
        pass

    mensaje_cierre = "\n".join([
        "📋 CUADRE DE CAJA - NEXTURA CONTROL",
        f"• Domiciliario: {domi_activo} | Jornada: {jornada}",
        f"• Facturas / Entregadas: {total_facturas} / {total_entregadas}",
        f"• Efectivo Recaudado: ${total_efectivo:,.0f}",
        f"• Nequi / Transf.: ${total_nequi_transf:,.0f} | Datáfono: ${total_datafono:,.0f} | Ya Pagado: ${total_ya_pagado:,.0f}",
        f"• Saldo Pendiente (Abonos): ${total_saldo_pendiente:,.0f}",
        f"• (-) Compras Externas Efectivo: ${total_gastos_efectivo:,.0f}",
        f"• (=) Efectivo Neto a Entregar: ${efectivo_neto_entregar:,.0f}",
    ])
    wa_supervisor_url = f"https://wa.me/573209891038?text={urllib.parse.quote(mensaje_cierre)}"
    st.link_button("📲 Enviar Cuadre al Supervisor por WhatsApp", url=wa_supervisor_url, use_container_width=True)


render_estacion_domiciliario = render_estacion_ruta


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
            background: #F8FAFC;
            border: 1px solid #E2E8F0;
            border-top: 3px solid #09293E;
            border-radius: 10px;
            padding: 12px 14px;
            margin-bottom: 10px;
        }
        .nx-kpi.primary {
            border-top-color: #09293E;
        }
        .nx-kpi.blue {
            border-top-color: #1F6AFF;
        }
        .nx-kpi.mint {
            border-top-color: #2FD1A2;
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

    col_f_jor, col_f_dom, col_f_ref = st.columns([1, 1.4, 1], vertical_alignment="bottom")
    with col_f_jor:
        jornada_sup_f = st.selectbox("Jornada", ["Todas", "AM", "PM"], index=0, key="sup_main_jornada_f")
    with col_f_dom:
        domis_sup_opts = ["Todos"] + obtener_domiciliarios_activos_sheets()
        domi_sup_f = st.selectbox("Domiciliario", domis_sup_opts, index=0, key="sup_main_domi_f")
    with col_f_ref:
        if st.button("🔄 Actualizar datos en vivo", key="sup_btn_refresh_live", type="primary", use_container_width=True):
            try:
                st.cache_data.clear()
            except Exception:
                pass
            st.rerun()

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
        _render_carga_pool_facturas_supervisor,
        _render_seguimiento_vivo_domiciliarios_supervisor,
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

    # Fila 2: 2 columnas limpias y compactas (Jornadas vs Estados)
    c_izq, c_der = st.columns(2)

    with c_izq:
        st.markdown('<div class="nx-sec-title">Venta por Jornada (AM vs. PM)</div>', unsafe_allow_html=True)
        if not df_det_j.empty:
            st.dataframe(df_det_j, use_container_width=True, hide_index=True, height=145)
        else:
            st.caption("Sin montos registrados por jornada en el período actual (AM: $0 · PM: $0).")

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
        st.dataframe(df_est, use_container_width=True, hide_index=True, height=145)

    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass

    st.divider()
    _render_carga_pool_facturas_supervisor()

    st.divider()
    _render_analitica_domiciliarios_supervisor(jornada_sup_f, domi_filtro=domi_sup_f, mostrar_tarjetas=False)

    st.divider()
    _render_seguimiento_vivo_domiciliarios_supervisor(jornada_sup_f, domi_filtro=domi_sup_f)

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
                        st.caption(f"**{domi_nom or 'Sin asignar'}** ({len(df_grp)} pendientes)")
                        cols_vis = [c for c in ["numero_factura", "cliente", "direccion", "valor_total", "metodo_pago", "jornada"] if c in df_grp.columns]
                        st.dataframe(
                            df_grp[cols_vis].rename(columns={"numero_factura": "Factura", "cliente": "Cliente", "direccion": "Dirección", "valor_total": "Valor", "metodo_pago": "Medio Pago", "jornada": "Jornada"}),
                            use_container_width=True,
                            hide_index=True,
                            height=min(240, 42 + 35 * len(df_grp)),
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

        # 3. Compras Externas / Gastos filtrables
        st.markdown("**Compras Externas / Gastos registrados (`Gastos_Domicilios`)**")
        gastos_sup = leer_gastos_domicilios_sheets()
        if gastos_sup:
            df_gs = pd.DataFrame(gastos_sup)
            if domi_sup_sel != "Todos":
                aliases_sel = {a.upper() for a in obtener_aliases_domiciliario(domi_sup_sel)}
                aliases_sel.add(domi_sup_sel.strip().upper())
                mask_g = (
                    df_gs.get("domiciliario", pd.Series("", index=df_gs.index)).astype(str).str.strip().str.upper().isin(aliases_sel)
                    | df_gs.get("nombre_responsable", pd.Series("", index=df_gs.index)).astype(str).str.strip().str.upper().isin(aliases_sel)
                )
                df_gs = df_gs[mask_g]
            if resp_sup_sel != "Todos" and "nombre_responsable" in df_gs.columns:
                df_gs = df_gs[df_gs["nombre_responsable"].astype(str).str.strip() == resp_sup_sel]
            if df_gs.empty:
                st.info("No hay compras externas para el filtro seleccionado.")
            else:
                st.dataframe(df_gs.iloc[::-1], use_container_width=True, hide_index=True, height=220)
        else:
            st.info("Aún no hay compras externas registradas.")
def normalizar_clave_estacion(clave: str) -> str:
    val = (clave or "").strip().upper()
    alias = {
        "SUPERVISION": "SUPERVISION_GENERAL",
        "SUPERVISOR": "SUPERVISION_GENERAL",
        "ADMIN": "SUPERVISION_GENERAL",
    }
    return alias.get(val, val)
