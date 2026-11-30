from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
import pandas as pd
import streamlit as st

from core.database import get_connection, EVIDENCIAS_DIR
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
from core.sheets_sync import sincronizar_todo_a_sheets


# ==============================================================================
# ESTACIÓN: FACTURACIÓN Y RUTA
# ==============================================================================
def render_estacion_1_facturacion(usuario: str, jornada: str, sonido_activo: bool) -> None:
    st.markdown("### 🧾 Facturación y Ruta")
    st.caption("Emisión de facturas de venta, reserva automática por FEFO y asignación a despachos y domiciliarios.")

    tab_nueva, tab_listado = st.tabs(["➕ Nueva Factura y Reserva", "📋 Facturas Emitidas y Estado"])

    conn = get_connection()
    try:
        cur = conn.cursor()
        # Obtener domiciliarios reales existentes (excluyendo cualquier nombre ficticio previo)
        cur.execute(
            """SELECT DISTINCT nombre FROM domiciliarios
               WHERE activo = 1 AND nombre NOT IN ('Carlos Moto 1', 'Juan Moto 2', 'Andrea Furgón 1', 'Pedro Moto 3')
               UNION
               SELECT DISTINCT domiciliario FROM pedidos
               WHERE domiciliario IS NOT NULL AND domiciliario != '' AND domiciliario NOT IN ('Carlos Moto 1', 'Juan Moto 2', 'Andrea Furgón 1', 'Pedro Moto 3')
               ORDER BY 1 ASC"""
        )
        domiciliarios_disponibles = [r[0] for r in cur.fetchall() if r[0]]

        # Clientes registrados para autocompletado
        cur.execute("SELECT nombre, direccion, telefono FROM clientes ORDER BY nombre ASC")
        clientes_guardados = [dict(r) for r in cur.fetchall()]

        cur.execute("SELECT sku, codigo_barras, nombre, categoria, precio_unitario FROM productos ORDER BY nombre ASC")
        catalogo_prods = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    # -------------------------------------------------------------------------
    # TAB 1: NUEVA FACTURA
    # -------------------------------------------------------------------------
    with tab_nueva:
        col_datos, col_prod = st.columns([1, 1], gap="medium")

        with col_datos:
            st.markdown("##### 1. Datos de la Factura y Despacho")
            conn_temp = get_connection()
            cur_temp = conn_temp.cursor()
            cur_temp.execute("SELECT COUNT(*) FROM pedidos")
            sig_num = cur_temp.fetchone()[0] + 101
            conn_temp.close()

            numero_factura = st.text_input(
                "Número de Factura *",
                value=f"FAC-00{sig_num}",
                help="Código único de la factura de venta.",
            )

            # Autocompletado de Clientes Recurrentes
            nombres_clientes_opciones = ["➕ [Nuevo Cliente / Digitar libremente]"] + [c["nombre"] for c in clientes_guardados]
            cliente_sel = st.selectbox(
                "Cliente Registrado (Autocompletar)",
                nombres_clientes_opciones,
                index=0,
                help="Seleccione un cliente registrado para rellenar sus datos automáticamente o elija nuevo para digitarlo.",
            )

            cliente_match = next((c for c in clientes_guardados if c["nombre"] == cliente_sel), None)
            def_nombre = cliente_match["nombre"] if cliente_match else ""
            def_dir = (cliente_match["direccion"] or "") if cliente_match else ""
            def_tel = (cliente_match["telefono"] or "") if cliente_match else ""

            cliente = st.text_input(
                "Nombre del Cliente / Razón Social *",
                value=def_nombre,
                key=f"cli_nom_{cliente_sel}",
                placeholder="Ej: Droguería La Esperanza",
            )
            direccion = st.text_input(
                "Dirección de Entrega",
                value=def_dir,
                key=f"cli_dir_{cliente_sel}",
                placeholder="Ej: Carrera 15 # 85-20",
            )
            telefono = st.text_input(
                "Teléfono / WhatsApp",
                value=def_tel,
                key=f"cli_tel_{cliente_sel}",
                placeholder="Ej: 3101234567",
            )

            col_despacho, col_domi = st.columns(2)
            with col_despacho:
                despacho = st.selectbox(
                    "Despacho",
                    [
                        "Despacho 1 (08:00 AM)",
                        "Despacho 2 (10:30 AM)",
                        "Despacho 3 (02:00 PM)",
                        "Despacho 4 (04:30 PM)",
                        "Despacho Express",
                    ],
                    index=0,
                )
            with col_domi:
                # Domiciliarios reales: seleccionar existente o digitar libremente
                if domiciliarios_disponibles:
                    opciones_domi = ["➕ [Digitar otro domiciliario...]"] + domiciliarios_disponibles
                    domi_seleccionado = st.selectbox("Domiciliario Asignado *", opciones_domi, index=1)
                    if domi_seleccionado == "➕ [Digitar otro domiciliario...]":
                        domiciliario_real = st.text_input("Escriba el nombre real del domiciliario *", placeholder="Ej: Lucas")
                    else:
                        domiciliario_real = domi_seleccionado
                else:
                    domiciliario_real = st.text_input("Nombre del Domiciliario Asignado *", placeholder="Ej: Lucas")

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
            prods_filtrados = [
                p for p in catalogo_prods
                if (not busqueda)
                or (busqueda.lower() in p["nombre"].lower())
                or (busqueda.lower() in p["sku"].lower())
                or (busqueda in p["codigo_barras"])
            ]

            prod_opciones = {f"{p['sku']} - {p['nombre']} (${p['precio_unitario']:,.0f})": p for p in prods_filtrados}

            if prod_opciones:
                seleccion_prod_key = st.selectbox("Seleccionar Producto", list(prod_opciones.keys()))
                prod_seleccionado = prod_opciones[seleccion_prod_key]

                conn_st = get_connection()
                cur_st = conn_st.cursor()
                cur_st.execute(
                    """SELECT COALESCE(SUM(cantidad - cantidad_reservada), 0) as disp,
                              MIN(fecha_vencimiento) as prox_venc
                       FROM inventario WHERE sku = ? AND (cantidad - cantidad_reservada) > 0""",
                    (prod_seleccionado["sku"],),
                )
                info_stock = cur_st.fetchone()
                conn_st.close()

                stock_disp = info_stock["disp"] if info_stock else 0
                prox_venc = info_stock["prox_venc"] if (info_stock and info_stock["prox_venc"]) else "Sin fecha"

                col_stk, col_cant = st.columns([1, 1])
                with col_stk:
                    st.info(f"📦 Disponible: **{stock_disp} UND**\n📅 Venc. FEFO: **{prox_venc}**")
                with col_cant:
                    cant_agregar = st.number_input("Cantidad a facturar", min_value=1, max_value=max(1, stock_disp), value=1)

                if st.button("➕ Agregar al Pedido", use_container_width=True):
                    if "carrito_estacion_1" not in st.session_state:
                        st.session_state["carrito_estacion_1"] = []

                    carrito = st.session_state["carrito_estacion_1"]
                    ya_existe = False
                    for item in carrito:
                        if item["sku"] == prod_seleccionado["sku"]:
                            item["cantidad"] += cant_agregar
                            item["subtotal"] = item["cantidad"] * prod_seleccionado["precio_unitario"]
                            ya_existe = True
                            break
                    if not ya_existe:
                        carrito.append({
                            "sku": prod_seleccionado["sku"],
                            "nombre": prod_seleccionado["nombre"],
                            "precio": prod_seleccionado["precio_unitario"],
                            "cantidad": cant_agregar,
                            "subtotal": cant_agregar * prod_seleccionado["precio_unitario"],
                        })
                    st.success(f"Agregado: {prod_seleccionado['nombre']} x{cant_agregar}")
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
            df_cart["Precio Unit."] = df_cart["precio"].apply(lambda x: f"${x:,.0f}")
            df_cart["Subtotal"] = df_cart["subtotal"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(
                df_cart[["sku", "nombre", "cantidad", "Precio Unit.", "Subtotal"]],
                use_container_width=True,
                hide_index=True,
            )

            total_uds = sum(it["cantidad"] for it in carrito)
            total_pesos = sum(it["subtotal"] for it in carrito)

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
                pago_limpio = "EFECTIVO" if "EFECTIVO" in metodo_pago else ("TRANSFERENCIA" if "TRANSFERENCIA" in metodo_pago else "OTRO")
                ok, msg = crear_factura_con_reserva(
                    numero_factura=numero_factura,
                    cliente=cliente,
                    direccion=direccion,
                    telefono=telefono,
                    despacho=despacho,
                    domiciliario=domiciliario_real,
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
            df_pedidos["Valor"] = df_pedidos["Valor"].apply(lambda x: f"${x:,.0f}")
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
            f"🛵 **Domiciliario:** {pedido_info['domiciliario']} | **Despacho:** {pedido_info.get('oleada', 'Despacho 1')}  \n"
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
        # Campo OBLIGATORIO: Nombre del operario que empaca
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
            key="metodo_foto_radio_ev"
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

                # Generar SOPORTE DE DESPACHO Y ENTREGA A DOMICILIARIO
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
                            f"**Operario que Empacó:** `{soporte['operario_empaque']}` | **Estado:** EN_RUTA"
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

    # -------------------------------------------------------------------------
    # PESTAÑA A: INGRESO DE COMPRAS (CON CANDADO DE CATÁLOGO)
    # -------------------------------------------------------------------------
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

        # Switch explícito para nuevo producto
        es_producto_nuevo = st.checkbox("➕ Registrar un producto nuevo que no existe en el catálogo", value=False)

        col_c1, col_c2 = st.columns([1, 1], gap="medium")

        if not es_producto_nuevo:
            with col_c1:
                # Buscador candado de catálogo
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

        # Escáner opcional por foto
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

        # Existencias Actuales
        st.markdown("---")
        st.markdown("##### 📦 Existencias Actuales en Bodega")
        df_inv = consultar_inventario_fefo()
        if not df_inv.empty:
            st.dataframe(df_inv, use_container_width=True, hide_index=True)

        # Ranking de Más Vendidos
        st.markdown("---")
        st.markdown("##### 🏆 Ranking de Productos Más Vendidos y Rotación")
        st.caption("Herramienta de análisis para la reposición inteligente de stock basada en despachos reales.")
        df_ranking = obtener_ranking_mas_vendidos()
        if df_ranking.empty:
            st.info("Aún no se registran despachos suficientes para generar el ranking.")
        else:
            st.dataframe(df_ranking, use_container_width=True, hide_index=True)

    # -------------------------------------------------------------------------
    # PESTAÑA B: BANDEJA DE REVISIÓN DE DEVOLUCIONES
    # -------------------------------------------------------------------------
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

            devs_pendientes = df_devs[df_devs["Estado"] == "EN_REVISION"]
            if not devs_pendientes.empty:
                st.markdown("---")
                st.markdown("##### 🔍 Dictaminar Devolución en Revisión")

                opciones_dev = {
                    f"ID #{r['id']} - Factura {r['Factura']}: {r['Producto']} x{r['Cantidad']} UND ({r['Motivo']})": r['id']
                    for _, r in devs_pendientes.iterrows()
                }
                dev_sel_label = st.selectbox("Seleccione Devolución a Procesar", list(opciones_dev.keys()))
                dev_id_sel = opciones_dev[dev_sel_label]

                col_d1, col_d2 = st.columns([1, 1])
                with col_d1:
                    ubicacion_reintegro = st.selectbox(
                        "Ubicación de Reintegro a Stock Disponible",
                        ["LOC-A01-N1", "LOC-A01-N2", "LOC-B01-N1", "LOC-REC-01"],
                    )
                with col_d2:
                    obs_revision = st.text_input("Observaciones de Inspección", placeholder="Ej: Empaque sellado, producto intacto.")

                col_btn_aprob, col_btn_rech = st.columns(2)
                with col_btn_aprob:
                    if st.button("✅ Aprobar Reintegro a Stock Disponible", use_container_width=True, type="primary"):
                        ok, msg = procesar_devolucion_revision(
                            devolucion_id=dev_id_sel,
                            accion="APROBAR",
                            usuario=usuario,
                            ubicacion_reintegro=ubicacion_reintegro,
                            observaciones=obs_revision,
                        )
                        if ok:
                            ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                            st.success(msg)
                            st.rerun()
                        else:
                            st.error(msg)

                with col_btn_rech:
                    if st.button("❌ Rechazar a Merma / Avería (No Disponible)", use_container_width=True):
                        ok, msg = procesar_devolucion_revision(
                            devolucion_id=dev_id_sel,
                            accion="RECHAZAR",
                            usuario=usuario,
                            observaciones=obs_revision,
                        )
                        if ok:
                            ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                            st.warning(msg)
                            st.rerun()
                        else:
                            st.error(msg)
            else:
                st.success("🎉 Todas las devoluciones recibidas han sido dictaminadas.")

    # -------------------------------------------------------------------------
    # PESTAÑA C: LIQUIDACIÓN Y CUADRE DE CAJA
    # -------------------------------------------------------------------------
    with tab_cierre:
        st.markdown("##### 💰 Cuadre Operativo y Liquidación de Domiciliarios")
        st.caption("Fórmula de Control: Despachados = Entregados + Devueltos")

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
            domis = [r[0] for r in cur.fetchall() if r[0]]
        finally:
            conn.close()

        if not domis:
            st.info("ℹ️ No hay domiciliarios con despachos asignados para liquidar todavía.")
            return

        col_f1, col_f2, col_f3 = st.columns(3)
        with col_f1:
            fecha_cierre = st.date_input("Fecha Operativa", value=datetime.now())
        with col_f2:
            jornada_cierre = st.selectbox("Jornada", ["AM", "PM"], index=0 if jornada == "AM" else 1)
        with col_f3:
            domi_cierre = st.selectbox("Domiciliario a Liquidar", domis)

        fecha_str = fecha_cierre.strftime("%Y-%m-%d")

        conn = get_connection()
        try:
            pedidos_domi = pd.read_sql_query(
                """SELECT numero_factura AS Factura, cliente AS Cliente, oleada AS Despacho, estado AS Estado,
                          valor_total AS Valor, metodo_pago AS Metodo_Pago, motivo_devolucion AS Motivo_Devolucion
                   FROM pedidos
                   WHERE domiciliario = ? AND jornada = ? AND date(fecha_creacion) = date(?)""",
                conn,
                params=(domi_cierre, jornada_cierre, fecha_str),
            )
        finally:
            conn.close()

        total_despachados = len(pedidos_domi)
        entregados = len(pedidos_domi[pedidos_domi["Estado"] == "ENTREGADO"])
        devueltos = len(pedidos_domi[pedidos_domi["Estado"] == "DEVUELTO"])
        pendientes = total_despachados - (entregados + devueltos)

        col_m1, col_m2, col_m3, col_m4 = st.columns(4)
        with col_m1:
            st.metric("Total Despachados", total_despachados)
        with col_m2:
            st.metric("Entregados", entregados)
        with col_m3:
            st.metric("Devueltos", devueltos)
        with col_m4:
            st.metric("Pendientes en Ruta", pendientes)

        cuadre_pedidos_completo = (total_despachados > 0) and (pendientes == 0) and (total_despachados == entregados + devueltos)

        if total_despachados == 0:
            st.info(f"No hay despachos registrados para **{domi_cierre}** en la jornada {jornada_cierre} del {fecha_str}.")
        elif cuadre_pedidos_completo:
            st.success(f"🟢 **Cuadre Operativo 100% Completo:** Despachados ({total_despachados}) = Entregados ({entregados}) + Devueltos ({devueltos}).")
        else:
            st.warning(f"🟡 **Atención:** Quedan {pendientes} pedidos pendientes de reporte por el domiciliario antes del cierre definitivo.")

        if not pedidos_domi.empty:
            with st.expander("Ver Detalle de Pedidos del Domiciliario"):
                st.dataframe(pedidos_domi, use_container_width=True, hide_index=True)

        pedidos_efectivo = pedidos_domi[(pedidos_domi["Estado"] == "ENTREGADO") & (pedidos_domi["Metodo_Pago"] == "EFECTIVO")]
        esperado_efectivo = float(pedidos_efectivo["Valor"].sum()) if not pedidos_efectivo.empty else 0.0

        st.markdown("---")
        st.markdown("##### Arqueo de Fondos y Valores Recaudados")

        col_din1, col_din2, col_din3 = st.columns(3)
        with col_din1:
            efectivo_input = st.number_input("Efectivo Físico Entregado ($)", min_value=0.0, value=esperado_efectivo, step=1000.0)
        with col_din2:
            transf_input = st.number_input("Transferencias Verificadas ($)", min_value=0.0, value=0.0, step=1000.0)
        with col_din3:
            recibos_input = st.number_input("Recibos de Caja / Vales ($)", min_value=0.0, value=0.0, step=1000.0)

        total_rec = efectivo_input + transf_input + recibos_input
        dif = total_rec - esperado_efectivo

        col_tot_esp, col_tot_rec, col_dif = st.columns(3)
        with col_tot_esp:
            st.metric("Esperado por Entregas", f"${esperado_efectivo:,.0f}")
        with col_tot_rec:
            st.metric("Total Declarado", f"${total_rec:,.0f}")
        with col_dif:
            st.metric("Diferencia / Cuadre", f"${dif:,.0f}", delta=f"${dif:,.0f}" if dif != 0 else "Exacto")

        obs_cierre = st.text_input("Observaciones de Liquidación", placeholder="Todo conforme en arqueo.")

        if st.button("🔒 Asentar Liquidación y Cierre de Jornada", type="primary", use_container_width=True):
            ok, msg, res = liquidar_caja_domiciliario(
                fecha=fecha_str,
                jornada=jornada_cierre,
                domiciliario=domi_cierre,
                usuario_cierre=usuario,
                efectivo_declarado=efectivo_input,
                transferencias_declaradas=transf_input,
                recibos_declarados=recibos_input,
                observaciones=obs_cierre,
            )
            if ok:
                ScanEngine.play_feedback_sound("OK", enabled=sonido_activo)
                st.success(msg)
            else:
                ScanEngine.play_feedback_sound("ERROR", enabled=sonido_activo)
                st.error(msg)

    # -------------------------------------------------------------------------
    # PESTAÑA D: INFORME DIARIO DE PAGOS, DEVOLUCIONES Y RECLAMOS
    # -------------------------------------------------------------------------
    with tab_reporte:
        st.markdown("##### 📊 Informe Diario de Pagos, Devoluciones y Reclamos")
        st.caption("Consolidado auditable de facturación, estado de recaudo y devoluciones agrupadas por domiciliario.")

        col_filtro_f, col_btn_ayer, col_btn_hoy = st.columns([2, 1, 1], vertical_alignment="bottom")

        # Control de fecha del informe
        if "fecha_reporte_activa" not in st.session_state:
            st.session_state["fecha_reporte_activa"] = datetime.now().date()

        with col_filtro_f:
            fecha_sel = st.date_input("Fecha a Consultar", value=st.session_state["fecha_reporte_activa"], key="date_reporte_input")
            st.session_state["fecha_reporte_activa"] = fecha_sel

        with col_btn_ayer:
            if st.button("⏪ Ver Día Anterior", use_container_width=True):
                st.session_state["fecha_reporte_activa"] = datetime.now().date() - timedelta(days=1)
                st.rerun()

        with col_btn_hoy:
            if st.button("📅 Ver Hoy", use_container_width=True):
                st.session_state["fecha_reporte_activa"] = datetime.now().date()
                st.rerun()

        fecha_str_rep = st.session_state["fecha_reporte_activa"].strftime("%Y-%m-%d")
        reporte = obtener_informe_diario_operacion(fecha_str_rep)

        # Tarjetas de Totales Financieros
        col_r1, col_r2, col_r3, col_r4 = st.columns(4)
        with col_r1:
            st.metric("Total Facturado", f"${reporte['total_facturado']:,.0f}")
        with col_r2:
            st.metric("Total Recaudado / Pagado", f"${reporte['total_pagado']:,.0f}")
        with col_r3:
            st.metric(f"Devoluciones {fecha_str_rep}", f"${reporte['total_devuelto_hoy']:,.0f}")
        with col_r4:
            st.metric(f"Devoluciones Día Anterior ({reporte['fecha_anterior']})", f"${reporte['total_devuelto_anterior']:,.0f}")

        st.markdown("---")
        # 1. Resumen de Devoluciones del Día Anterior y Día Seleccionado
        st.markdown(f"##### 🛵 Resumen de Devoluciones por Domiciliario ({fecha_str_rep})")
        df_dev_hoy = reporte["df_devoluciones_fecha"]
        if df_dev_hoy.empty:
            st.success(f"No hubo devoluciones registradas el {fecha_str_rep}.")
        else:
            df_dev_hoy_fmt = df_dev_hoy.copy()
            df_dev_hoy_fmt["Dinero_Devuelto_Total"] = df_dev_hoy_fmt["Dinero_Devuelto_Total"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(df_dev_hoy_fmt, use_container_width=True, hide_index=True)

        st.markdown(f"##### ⏪ Devoluciones del Día Anterior ({reporte['fecha_anterior']}) por Domiciliario")
        df_dev_ant = reporte["df_devoluciones_anterior"]
        if df_dev_ant.empty:
            st.info(f"No hubo devoluciones registradas en el día anterior ({reporte['fecha_anterior']}).")
        else:
            df_dev_ant_fmt = df_dev_ant.copy()
            df_dev_ant_fmt["Dinero_Devuelto_Total"] = df_dev_ant_fmt["Dinero_Devuelto_Total"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(df_dev_ant_fmt, use_container_width=True, hide_index=True)

        st.markdown("---")
        # 2. Listado Detallado de Facturas
        st.markdown(f"##### 📋 Listado Diario de Facturas ({fecha_str_rep})")
        df_facs = reporte["df_facturas"]

        if df_facs.empty:
            st.info(f"No se registraron facturas en la fecha {fecha_str_rep}.")
        else:
            df_facs_fmt = df_facs.copy()
            df_facs_fmt["Valor_Total"] = df_facs_fmt["Valor_Total"].apply(lambda x: f"${x:,.0f}")
            st.dataframe(df_facs_fmt, use_container_width=True, hide_index=True)

            col_down_csv, col_sync_sh = st.columns([1, 1])
            with col_down_csv:
                csv_bytes = df_facs.to_csv(index=False).encode("utf-8")
                st.download_button(
                    label="📥 Descargar Informe en CSV",
                    data=csv_bytes,
                    file_name=f"informe_operacion_{fecha_str_rep}.csv",
                    mime="text/csv",
                    use_container_width=True,
                )

            with col_sync_sh:
                if st.button("🔄 Sincronizar Reporte con Google Sheets", use_container_width=True):
                    ok_sh, msg_sh, stats_sh = sincronizar_todo_a_sheets()
                    if ok_sh:
                        st.success(f"{msg_sh} Facturas: {stats_sh['pedidos']}, Devoluciones: {stats_sh['devoluciones']}.")
                    else:
                        st.info(msg_sh)


# ==============================================================================
# ESTACIÓN: RUTA DOMICILIARIOS
# ==============================================================================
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
