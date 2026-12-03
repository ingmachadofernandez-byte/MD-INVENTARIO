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
                opciones_domi = ["Fernando", "Jannier", "Domiciliario 3", "➕ [Digitar otro domiciliario...]"]
                domi_seleccionado = st.selectbox("Domiciliario Asignado *", opciones_domi, index=0)
                if domi_seleccionado == "➕ [Digitar otro domiciliario...]":
                    domiciliario_real = st.text_input(
                        "Escriba el nombre real del domiciliario *",
                        placeholder="Ej: Lucas",
                    )
                else:
                    domiciliario_real = domi_seleccionado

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
            st.markdown("##### 2. Búsqueda y Selección de Productos")
            busqueda = st.text_input("🔍 Buscar por Código EAN, SKU o Nombre", placeholder="Escribe para filtrar catálogo...")

            conn_cat = get_connection()
            try:
                cur_cat = conn_cat.cursor()
                cur_cat.execute(
                    "SELECT sku, COALESCE(codigo_barras, '') AS codigo_barras, nombre, COALESCE(precio_unitario, 0) AS precio_unitario FROM productos ORDER BY nombre ASC"
                )
                catalogo_prods = [dict(r) for r in cur_cat.fetchall()]
            finally:
                conn_cat.close()

            q_busq = (busqueda or "").strip().lower()
            prods_filtrados = [
                p for p in catalogo_prods
                if (not q_busq)
                or (q_busq in str(p.get("nombre", "")).lower())
                or (q_busq in str(p.get("sku", "")).lower())
                or (q_busq in str(p.get("codigo_barras", "")).lower())
            ]

            prod_opciones = {
                f"{p['sku']} - {p['nombre']} (${float(p.get('precio_unitario') or 0):,.0f})": p
                for p in prods_filtrados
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
                    ["LOC-REC-01", "LOC-A01-N1", "LOC-A01-N2", "LOC-B01-N1"],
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
                    ["LOC-REC-01", "LOC-A01-N1", "LOC-A01-N2", "LOC-B01-N1"],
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

def render_estacion_ruta(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### 🛵 Ruta Domiciliarios")
    st.caption("Panel móvil para gestión de entregas en tiempo real y cuadre de ruta.")

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """SELECT DISTINCT nombre FROM domiciliarios
               WHERE activo = 1 AND nombre NOT IN ('Carlos Moto 1', 'Juan Moto 2', 'Andrea Furgón 1', 'Pedro Moto 3')
               UNION
               SELECT DISTINCT domiciliario FROM pedidos
               WHERE domiciliario IS NOT NULL AND domiciliario != '' AND domiciliario NOT IN ('Carlos Moto 1', 'Juan Moto 2', 'Andrea Furgón 1', 'Pedro Moto 3')
               ORDER BY 1 ASC"""
        )
        lista_domis = [r[0] for r in cur.fetchall() if r[0]]
    finally:
        conn.close()

    if not lista_domis:
        st.info("ℹ️ No hay domiciliarios registrados aún. Se registrarán automáticamente al asignar despachos en Facturación y Ruta.")
        return

    domi_activo = st.selectbox(
        "Domiciliario Activo",
        lista_domis,
        index=0,
    )

    conn = get_connection()
    try:
        pedidos_ruta = pd.read_sql_query(
            """SELECT numero_factura, cliente, direccion, telefono, estado, oleada as despacho,
                      total_unidades, valor_total, metodo_pago, motivo_devolucion
               FROM pedidos
               WHERE domiciliario = ? AND estado IN ('EN_RUTA', 'ENTREGADO', 'DEVUELTO')
               ORDER BY
                  CASE estado
                     WHEN 'EN_RUTA' THEN 1
                     WHEN 'ENTREGADO' THEN 2
                     WHEN 'DEVUELTO' THEN 3
                     ELSE 4
                  END,
                  fecha_creacion ASC""",
            conn,
            params=(domi_activo,),
        )
    finally:
        conn.close()

    total_despachados = len(pedidos_ruta)
    entregados = len(pedidos_ruta[pedidos_ruta["estado"] == "ENTREGADO"])
    devueltos = len(pedidos_ruta[pedidos_ruta["estado"] == "DEVUELTO"])
    pendientes = len(pedidos_ruta[pedidos_ruta["estado"] == "EN_RUTA"])

    col_k1, col_k2, col_k3, col_k4 = st.columns(4)
    with col_k1:
        st.metric("Despachados", total_despachados)
    with col_k2:
        st.metric("Entregados", entregados)
    with col_k3:
        st.metric("Devueltos", devueltos)
    with col_k4:
        st.metric("Pendientes", pendientes)

    if total_despachados > 0 and pendientes == 0:
        st.success("🟢 **¡Ruta Cuadrada!** Despachados = Entregados + Devueltos.")

    st.divider()

    pedidos_en_curso = pedidos_ruta[pedidos_ruta["estado"] == "EN_RUTA"]
    if pedidos_en_curso.empty:
        st.info("No tienes entregas pendientes en tu ruta actual.")
    else:
        st.markdown(f"#### 📦 Entregas Pendientes ({len(pedidos_en_curso)})")

        for _, ped in pedidos_en_curso.iterrows():
            num_fac = ped["numero_factura"]
            with st.container(border=True):
                col_info, col_acciones = st.columns([3, 2], vertical_alignment="center")

                with col_info:
                    st.markdown(f"### **{num_fac}** · {ped['cliente']}")
                    st.markdown(f"📍 **Dirección:** {ped['direccion'] or 'Sin dirección'}")
                    if ped["telefono"]:
                        st.markdown(f"📞 **Teléfono:** [{ped['telefono']}](tel:{ped['telefono']}) | [WhatsApp](https://wa.me/57{ped['telefono']})")
                    st.markdown(f"💰 **Cobrar:** `${ped['valor_total']:,.0f}` ({ped['metodo_pago']}) | **Paquete:** {ped['total_unidades']} UND | **Despacho:** {ped['despacho']}")

                with col_acciones:
                    if st.button("✅ Marcar ENTREGADO", key=f"entregado_{num_fac}", type="primary", use_container_width=True):
                        conn = get_connection()
                        try:
                            ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            conn.execute(
                                "UPDATE pedidos SET estado = 'ENTREGADO', fecha_entrega = ? WHERE numero_factura = ?",
                                (ahora, num_fac),
                            )
                            conn.commit()
                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.success(f"Factura {num_fac} marcada como ENTREGADA.")
                            st.rerun()
                        finally:
                            conn.close()

                    with st.expander("❌ Marcar DEVUELTO"):
                        motivo = st.selectbox(
                            "Motivo de Devolución",
                            [
                                "Cliente ausente en domicilio",
                                "Dirección errada / no existe",
                                "Cliente no tenía el dinero",
                                "Rechazado por cliente",
                                "Avería durante transporte",
                            ],
                            key=f"motivo_{num_fac}",
                        )
                        if st.button("Confirmar Devolución", key=f"btn_dev_{num_fac}", use_container_width=True):
                            conn = get_connection()
                            try:
                                ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                conn.execute(
                                    "UPDATE pedidos SET estado = 'DEVUELTO', motivo_devolucion = ? WHERE numero_factura = ?",
                                    (motivo, num_fac),
                                )
                                cur = conn.cursor()
                                cur.execute("SELECT sku, lote_recogido, lote_sugerido, cantidad_solicitada FROM pedido_items WHERE numero_factura = ?", (num_fac,))
                                items_dev = cur.fetchall()

                                for it in items_dev:
                                    lote_dev = it["lote_recogido"] or it["lote_sugerido"] or "LOT-DEV"
                                    cur.execute(
                                        """INSERT INTO devoluciones
                                           (numero_factura, sku, lote, cantidad, motivo, domiciliario, estado, fecha_devolucion)
                                           VALUES (?, ?, ?, ?, ?, ?, 'EN_REVISION', ?)""",
                                        (num_fac, it["sku"], lote_dev, it["cantidad_solicitada"], motivo, domi_activo, ahora),
                                    )
                                conn.commit()
                                ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                                st.warning(f"Factura {num_fac} marcada como DEVUELTA. Enviada a la Bandeja de Revisión de Devoluciones.")
                                st.rerun()
                            finally:
                                conn.close()

    pedidos_completos = pedidos_ruta[pedidos_ruta["estado"].isin(["ENTREGADO", "DEVUELTO"])]
    if not pedidos_completos.empty:
        with st.expander(f"Historial de Entregas Realizadas Hoy ({len(pedidos_completos)})"):
            df_hist = pedidos_completos[["numero_factura", "cliente", "estado", "valor_total", "motivo_devolucion"]].copy()
            df_hist["valor_total"] = df_hist["valor_total"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(df_hist, use_container_width=True, hide_index=True)

def render_estacion_supervisor(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### 📊 Tablero del Supervisor")
    st.caption(
        "Resumen general de operación: ventas diarias (AM vs. PM), estados de pedidos, "
        "valor de venta en inventario (Bodega vs. Estantería), devoluciones y evidencias de empaque."
    )

    conn = get_connection()
    try:
        # 1. Resumen por estado de pedidos
        try:
            df_est = pd.read_sql_query(
                """
                SELECT
                    COALESCE(estado, 'SIN_ESTADO') AS Estado_Pedido,
                    COUNT(*) AS Cantidad_Pedidos,
                    COALESCE(SUM(total_unidades), 0) AS Unidades,
                    COALESCE(SUM(valor_total), 0) AS Valor_Total
                FROM pedidos
                GROUP BY COALESCE(estado, 'SIN_ESTADO')
                ORDER BY Cantidad_Pedidos DESC
                """,
                conn,
            )
        except Exception:
            df_est = pd.DataFrame()

        # 2. Venta diaria por jornada (AM vs. PM)
        try:
            df_jornada = pd.read_sql_query(
                """
                SELECT
                    date(COALESCE(fecha_creacion, CURRENT_TIMESTAMP)) AS Fecha,
                    UPPER(COALESCE(jornada, 'SIN_JORNADA')) AS Jornada,
                    COUNT(*) AS Facturas,
                    COALESCE(SUM(total_unidades), 0) AS Unidades_Vendidas,
                    COALESCE(SUM(valor_total), 0) AS Venta_Total
                FROM pedidos
                GROUP BY date(COALESCE(fecha_creacion, CURRENT_TIMESTAMP)), UPPER(COALESCE(jornada, 'SIN_JORNADA'))
                ORDER BY Fecha DESC, Jornada ASC
                """,
                conn,
            )
        except Exception:
            df_jornada = pd.DataFrame()

        # 3. Valor de venta en inventario separado entre Bodega y Estantería
        try:
            df_inv_raw = pd.read_sql_query(
                """
                SELECT
                    i.sku,
                    COALESCE(p.nombre, i.sku) AS Producto,
                    COALESCE(i.ubicacion, 'SIN-UBIC') AS Ubicacion,
                    COALESCE(i.cantidad, 0) AS Cantidad,
                    COALESCE(p.precio_unitario, 0) AS Precio_Venta
                FROM inventario i
                LEFT JOIN productos p ON i.sku = p.sku
                WHERE COALESCE(i.cantidad, 0) > 0
                """,
                conn,
            )
        except Exception:
            df_inv_raw = pd.DataFrame()

        # 4. Devoluciones registradas
        try:
            df_devs = pd.read_sql_query(
                """
                SELECT
                    d.id,
                    COALESCE(d.numero_factura, 'SIN-FACTURA') AS Factura,
                    d.sku AS SKU,
                    COALESCE(p.nombre, d.sku) AS Producto,
                    COALESCE(d.lote, 'SIN-LOTE') AS Lote,
                    COALESCE(d.cantidad, 0) AS Cantidad,
                    COALESCE(d.motivo, '') AS Motivo,
                    COALESCE(d.domiciliario, '') AS Domiciliario,
                    COALESCE(d.estado, 'EN_REVISION') AS Estado,
                    COALESCE(d.fecha_devolucion, '') AS Fecha
                FROM devoluciones d
                LEFT JOIN productos p ON d.sku = p.sku
                ORDER BY d.id DESC
                """,
                conn,
            )
        except Exception:
            df_devs = pd.DataFrame()

        # 5. Evidencias de empaque y usuario que empacó
        try:
            df_emp = pd.read_sql_query(
                """
                SELECT
                    id,
                    numero_factura AS Factura,
                    operario_empaque AS Operario_Empaque,
                    usuario_sesion AS Usuario_Sesion,
                    COALESCE(jornada, '') AS Jornada,
                    COALESCE(ruta_foto, '') AS Evidencia_Foto,
                    COALESCE(observaciones, '') AS Observaciones,
                    fecha_registro AS Fecha
                FROM evidencias_empaque
                ORDER BY id DESC
                LIMIT 50
                """,
                conn,
            )
        except Exception:
            df_emp = pd.DataFrame()
    finally:
        conn.close()

    venta_am = 0.0
    venta_pm = 0.0
    if not df_jornada.empty:
        hoy_str = datetime.now().strftime("%Y-%m-%d")
        df_hoy = df_jornada[df_jornada["Fecha"] == hoy_str]
        base_j = df_hoy if not df_hoy.empty else df_jornada
        venta_am = float(base_j[base_j["Jornada"] == "AM"]["Venta_Total"].sum())
        venta_pm = float(base_j[base_j["Jornada"] == "PM"]["Venta_Total"].sum())

    valor_bodega = 0.0
    valor_estanteria = 0.0
    uds_bodega = 0
    uds_estanteria = 0

    if not df_inv_raw.empty:
        df_inv_raw["Valor_Venta"] = df_inv_raw["Cantidad"].astype(float) * df_inv_raw["Precio_Venta"].astype(float)

        def _clasificar_zona(ub: str) -> str:
            u = (ub or "").strip().upper()
            if u.startswith("LOC-A") or u.startswith("EST") or "ESTANTER" in u:
                return "Estantería"
            return "Bodega"

        df_inv_raw["Zona"] = df_inv_raw["Ubicacion"].apply(_clasificar_zona)
        valor_bodega = float(df_inv_raw[df_inv_raw["Zona"] == "Bodega"]["Valor_Venta"].sum())
        valor_estanteria = float(df_inv_raw[df_inv_raw["Zona"] == "Estantería"]["Valor_Venta"].sum())
        uds_bodega = int(df_inv_raw[df_inv_raw["Zona"] == "Bodega"]["Cantidad"].sum())
        uds_estanteria = int(df_inv_raw[df_inv_raw["Zona"] == "Estantería"]["Cantidad"].sum())

    uds_dev_aprobadas = 0
    cant_dev_rechazadas = 0
    if not df_devs.empty:
        uds_dev_aprobadas = int(df_devs[df_devs["Estado"] == "APROBADA"]["Cantidad"].sum())
        cant_dev_rechazadas = int((df_devs["Estado"] == "RECHAZADA").sum())

    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.metric("☀️ Venta Jornada AM", f"${venta_am:,.0f}")
    with m2:
        st.metric("🌙 Venta Jornada PM", f"${venta_pm:,.0f}")
    with m3:
        st.metric("🏬 Valor Venta Bodega", f"${valor_bodega:,.0f}", f"{uds_bodega} UND")
    with m4:
        st.metric("🗄️ Valor Venta Estantería", f"${valor_estanteria:,.0f}", f"{uds_estanteria} UND")

    m5, m6, m7, m8 = st.columns(4)
    with m5:
        total_ped = int(df_est["Cantidad_Pedidos"].sum()) if not df_est.empty else 0
        st.metric("🧾 Total Pedidos / Facturas", total_ped)
    with m6:
        st.metric("↩️ UND Devueltas Aprobadas", uds_dev_aprobadas)
    with m7:
        st.metric("🚫 Devoluciones Rechazadas", cant_dev_rechazadas)
    with m8:
        st.metric("📦 Empaques Registrados", len(df_emp))

    st.divider()

    col_left, col_right = st.columns([1, 1], gap="medium")
    with col_left:
        st.markdown("##### 📍 Resumen por Estación / Estado")
        if df_est.empty:
            st.info("No hay pedidos registrados aún para resumir por estación.")
        else:
            df_est_show = df_est.copy()
            df_est_show["Valor_Total"] = df_est_show["Valor_Total"].apply(lambda x: f"${float(x or 0):,.0f}")
            st.dataframe(df_est_show, use_container_width=True, hide_index=True)

    with col_right:
        st.markdown("##### 🕒 Venta Diaria por Jornada (AM vs. PM)")
        if df_jornada.empty:
            st.info("No hay ventas registradas por jornada todavía.")
        else:
            df_j_show = df_jornada.copy()
            df_j_show["Venta_Total"] = df_j_show["Venta_Total"].apply(lambda x: f"${float(x or 0):,.0f}")
            st.dataframe(df_j_show, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.markdown("##### 📦 Detalle de Valor de Venta en Inventario (Bodega vs. Estantería)")
    if df_inv_raw.empty:
        st.info("No hay existencias con valor de venta registradas en inventario.")
    else:
        df_zona_res = (
            df_inv_raw.groupby("Zona", as_index=False)
            .agg(Unidades=("Cantidad", "sum"), Valor_Venta=("Valor_Venta", "sum"))
        )
        df_zona_res["Valor_Venta"] = df_zona_res["Valor_Venta"].apply(lambda x: f"${float(x or 0):,.0f}")
        st.dataframe(df_zona_res, use_container_width=True, hide_index=True)

        df_det = df_inv_raw[["Zona", "Ubicacion", "sku", "Producto", "Cantidad", "Precio_Venta", "Valor_Venta"]].copy()
        df_det["Precio_Venta"] = df_det["Precio_Venta"].apply(lambda x: f"${float(x or 0):,.0f}")
        df_det["Valor_Venta"] = df_det["Valor_Venta"].apply(lambda x: f"${float(x or 0):,.0f}")
        st.dataframe(df_det, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.markdown("##### 🛑 Resumen de Devoluciones")
    if df_devs.empty:
        st.info("No hay devoluciones registradas.")
    else:
        st.dataframe(df_devs, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.markdown("##### 📸 Evidencias y Usuarios de Empaque")
    if df_emp.empty:
        st.info("Aún no hay registros de empaque guardados.")
    else:
        st.dataframe(df_emp, use_container_width=True, hide_index=True)


def normalizar_clave_estacion(clave: str) -> str:
    val = (clave or "").strip().upper()
    alias = {
        "SUPERVISION": "SUPERVISION_GENERAL",
        "SUPERVISOR": "SUPERVISION_GENERAL",
        "ADMIN": "SUPERVISION_GENERAL",
    }
    return alias.get(val, val)
