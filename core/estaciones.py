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

    domis_disponibles = ["Fernando", "Jannier", "Domiciliario 3", "David"]
    try:
        for d in (obtener_domiciliarios_ruta() or []):
            d_clean = str(d).strip()
            if d_clean and d_clean not in domis_disponibles:
                domis_disponibles.append(d_clean)
    except Exception:
        pass

    idx_default = 0
    if "sel_domi_ruta" in st.session_state and st.session_state["sel_domi_ruta"] in domis_disponibles:
        idx_default = domis_disponibles.index(st.session_state["sel_domi_ruta"])
    elif usuario in domis_disponibles:
        idx_default = domis_disponibles.index(usuario)

    domi_activo = st.selectbox("Domiciliario Activo", domis_disponibles, index=idx_default, key="sel_domi_ruta")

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
            f"SELECT {', '.join(sel_cols)} FROM pedidos WHERE domiciliario = ? AND estado IN ('EN_RUTA', 'ENTREGADO', 'DEVUELTO') {order_by}",
            conn,
            params=(domi_activo,),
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

    total_despachados = len(pedidos_ruta)
    entregados = int((pedidos_ruta["estado"] == "ENTREGADO").sum())
    devueltos = int((pedidos_ruta["estado"] == "DEVUELTO").sum())
    pendientes = int((pedidos_ruta["estado"] == "EN_RUTA").sum())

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
            if "EFECTIVO" in mpago.upper():
                total_efectivo += val_num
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
        st.markdown(f"#### Entregas Pendientes ({len(en_ruta_df)})")
        for _, ped in en_ruta_df.iterrows():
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
                    st.markdown(f"**### {num_fac}** · **{cliente_txt}**")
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
                        tiempos_cache.setdefault(num_fac, {})["fin"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        ok_ent = False
                        try:
                            res = marcar_pedido_entregado_ruta(num_fac, usuario)
                            ok_ent = bool(res[0]) if isinstance(res, tuple) else bool(res)
                        except Exception:
                            ok_ent = False

                        if not ok_ent:
                            c_upd = get_connection()
                            try:
                                cols_p = [r["name"] for r in c_upd.execute("PRAGMA table_info(pedidos)").fetchall()]
                                if "fecha_entrega" in cols_p:
                                    c_upd.execute(
                                        "UPDATE pedidos SET estado = 'ENTREGADO', fecha_entrega = ? WHERE numero_factura = ?",
                                        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), num_fac),
                                    )
                                else:
                                    c_upd.execute("UPDATE pedidos SET estado = 'ENTREGADO' WHERE numero_factura = ?", (num_fac,))
                                c_upd.commit()
                                ok_ent = True
                            finally:
                                c_upd.close()

                        if ok_ent:
                            try:
                                sincronizar_todo_a_sheets()
                            except Exception:
                                pass
                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.success(f"Factura {num_fac} marcada como ENTREGADA.")
                            st.rerun()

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

                            for fn_call in (
                                lambda: registrar_devolucion_ruta(num_fac, detalle_txt, usuario),
                                lambda: registrar_novedad_ruta_db(domi_activo, jornada, num_fac, cliente_txt, motivo_sel, obs_sel.strip(), usuario),
                                lambda: sincronizar_novedad_a_sheets(domi_activo, jornada, num_fac, cliente_txt, motivo_sel, obs_sel.strip()),
                                lambda: sincronizar_todo_a_sheets(),
                            ):
                                try:
                                    fn_call()
                                except Exception:
                                    pass

                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.rerun()

    st.divider()

    st.markdown("#### 💰 Relación de Recaudo, Medio de Pago y Tiempo de Entrega")
    mr1, mr2, mr3, mr4 = st.columns(4)
    mr1.metric("Efectivo", f"${total_efectivo:,.0f}")
    mr2.metric("Transferencias / Otros", f"${total_transf_otros:,.0f}")
    mr3.metric("Total Recaudado", f"${total_recaudado:,.0f}")
    mr4.metric("Total Devuelto", f"${total_devuelto_valor:,.0f}")

    if relacion_filas:
        st.dataframe(pd.DataFrame(relacion_filas), use_container_width=True, hide_index=True)
    else:
        st.caption("Sin domicilios registrados para este domiciliario.")

    st.divider()

    st.markdown("#### 📱 Novedades en Ruta y Envío Rápido por WhatsApp")
    facturas_lista = [str(x).strip() for x in pedidos_ruta["numero_factura"].tolist() if str(x).strip()]
    mapa_cliente_fac = {
        str(r["numero_factura"]).strip(): str(r["cliente"] or "Cliente sin dato").strip()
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
            cli_nov = mapa_cliente_fac.get(fac_nov, "Cliente sin dato")
            obs_limpia = (detalle_nov or "").strip()
            texto_nov = f"[{hora_now}] Fac {fac_nov} ({cli_nov}): {tipo_nov}" + (f" - {obs_limpia}" if obs_limpia else "")
            novedades_turno.append(texto_nov)
            for fn_nov in (
                lambda: registrar_novedad_ruta_db(domi_activo, jornada, fac_nov, cli_nov, tipo_nov, obs_limpia, usuario),
                lambda: sincronizar_novedad_a_sheets(domi_activo, jornada, fac_nov, cli_nov, tipo_nov, obs_limpia),
            ):
                try:
                    fn_nov()
                except Exception:
                    pass
            st.success("Novedad registrada en el cierre del turno.")
            st.rerun()

    fecha_hora_cierre = datetime.now().strftime("%Y-%m-%d %H:%M")
    lineas_nov_msg = (
        chr(10).join([f"  - {item}" for item in novedades_turno])
        if novedades_turno
        else "  - Sin novedades registradas"
    )

    mensaje_cierre = chr(10).join([
        "📋 CIERRE DE TURNO - NEXTURA CONTROL",
        f"- Domiciliario: {domi_activo} | Jornada: {jornada}",
        f"- Fecha/Hora cierre: {fecha_hora_cierre}",
        f"- Despachados: {total_despachados} | Entregados: {entregados} | Devueltos: {devueltos} | Pendientes: {pendientes}",
        f"- Resumen de Recaudo: Efectivo ${total_efectivo:,.0f} | Transferencias/Otros ${total_transf_otros:,.0f} | Total Recaudado ${total_recaudado:,.0f} | Total Devuelto ${total_devuelto_valor:,.0f}",
        "- Novedades del turno:",
        lineas_nov_msg,
    ])

    st.text_area(
        "Mensaje automático para WhatsApp (solo lectura)",
        value=mensaje_cierre,
        height=210,
        disabled=True,
        key=f"msg_wa_lock_{key_turno}",
    )

    wa_abierto_url = f"https://wa.me/?text={urllib.parse.quote(mensaje_cierre)}"
    st.link_button(
        "📲 Enviar Reporte por WhatsApp",
        url=wa_abierto_url,
        use_container_width=True,
    )

    hist_df = pedidos_ruta[pedidos_ruta["estado"].isin(["ENTREGADO", "DEVUELTO"])]
    with st.expander(f"Historial de Entregas Realizadas Hoy ({len(hist_df)})", expanded=False):
        if hist_df.empty:
            st.caption("Aún no hay entregas cerradas en esta ruta.")
        else:
            st.dataframe(pd.DataFrame(relacion_filas), use_container_width=True, hide_index=True)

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
