from __future__ import annotations
from core.supervisor_dashboard import render_tablero_supervisor

from pathlib import Path
import streamlit as st
import streamlit.components.v1 as components

from core.database import init_db
from core.sheets_sync import restaurar_desde_sheets_si_vacio
from core.auth import (
    CREDENCIALES_ESTACIONES,
    verificar_credenciales,
    cerrar_sesion,
    normalizar_clave_estacion,
)
from core.estaciones import (
    render_estacion_1_facturacion,
    render_estacion_2_picking,
    render_estacion_3_verificacion,
    render_estacion_4_cierre,
    render_estacion_ruta,
    render_estacion_supervisor,
)


# Configuración de página
st.set_page_config(
    page_title="Nextura Control · Posta Operativa",
    page_icon="⚡",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# -----------------------------------------------------------------------------
# 1. BLOQUEO ANTI-TRADUCCIÓN Y PREVENCIÓN DE ERRORES DOM (NotFoundError)
# Evita que extensiones del navegador o Google Chrome modifiquen el árbol DOM
# -----------------------------------------------------------------------------
st.markdown(
    """
    <meta name="google" content="notranslate">
    <div translate="no" class="notranslate" style="display:none;"></div>
    <script>
        (function() {
            try {
                document.documentElement.setAttribute('translate', 'no');
                document.documentElement.classList.add('notranslate');
                if (document.body) {
                    document.body.setAttribute('translate', 'no');
                    document.body.classList.add('notranslate');
                }
            } catch(e) {}
        })();
    </script>
    <style>
        /* Desactivar traducción automática que rompe React DOM en Streamlit */
        .notranslate, [translate="no"] {
            -webkit-user-select: text;
        }

        /* Centrado elegante y respiro visual en escritorio y móvil */
        .block-container {
            max-width: 980px;
            padding-top: 1.8rem;
            padding-bottom: 3.5rem;
            margin: 0 auto;
        }

        /* Tarjetas limpias para bloques operativos */
        div[data-testid="stVerticalBlockBorderWrapper"] {
            border-radius: 14px;
            border: 1px solid rgba(148, 163, 184, 0.22);
            background: rgba(15, 23, 42, 0.45);
            padding: 18px 20px;
            box-shadow: 0 8px 24px rgba(0, 0, 0, 0.18);
            margin-bottom: 1.2rem;
        }

        /* Botón principal con acento ejecutivo */
        .stButton > button[kind="primary"],
        div[data-testid="stFormSubmitButton"] > button[kind="primary"] {
            background: linear-gradient(135deg, #1F6AFF 0%, #0EA5E9 100%);
            color: #FFFFFF;
            border: none;
            border-radius: 10px;
            font-weight: 600;
            padding: 0.65rem 1.4rem;
            transition: transform 0.12s ease, filter 0.12s ease;
        }

        .stButton > button[kind="primary"]:hover,
        div[data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
            filter: brightness(1.08);
            transform: translateY(-1px);
        }

        /* Inputs y Selects estilizados */
        div[data-baseweb="input"] > div,
        div[data-baseweb="select"] > div {
            border-radius: 9px;
        }

        /* Badge visual para estación activa */
        .station-badge {
            display: inline-block;
            background: rgba(31, 106, 255, 0.18);
            color: #38BDF8;
            border: 1px solid rgba(56, 189, 248, 0.35);
            border-radius: 6px;
            padding: 2px 10px;
            font-size: 0.85rem;
            font-weight: 600;
        }
    </style>
    """,
    unsafe_allow_html=True,
)


def _render_logo(width: int = 180):
    base_dir = Path(__file__).resolve().parent
    candidatos = [
        base_dir / "assets" / "LOGO N .jpeg",
        base_dir.parent / "assets" / "LOGO N .jpeg",
    ]
    for p in candidatos:
        if p.exists():
            st.image(str(p), width=width)
            return


def _render_pantalla_login():
    """Pantalla de inicio / Login con nombres de estaciones en español sin números."""
    with st.container(border=True):
        col_l, col_r = st.columns([1, 4], vertical_alignment="center")
        with col_l:
            _render_logo(width=140)
        with col_r:
            st.markdown("## NEXTURA CONTROL")
            st.caption("Sistema Integrado de Posta Operativa por Estaciones · MYD")

    with st.container(border=True):
        st.markdown("#### 🔐 Inicio de Sesión por Estación")
        st.write("Seleccione su estación de trabajo y la jornada operativa para ingresar al perfil correspondiente.")

        # Nombres de estaciones exactos en español sin números
        estaciones_keys = [
            "FACTURACION_RUTA",
            "PREPARACION_PEDIDOS",
            "VERIFICACION_EMPAQUE",
            "RECEPCION_CIERRE",
            "RUTA_DOMICILIARIOS",
        "SUPERVISION_GENERAL",
        ]
        if "SUPERVISION_GENERAL" not in CREDENCIALES_ESTACIONES:
            _b = CREDENCIALES_ESTACIONES.get("SUPERVISION") or CREDENCIALES_ESTACIONES.get("ADMIN") or {}
            CREDENCIALES_ESTACIONES["SUPERVISION_GENERAL"] = {
                "nombre": _b.get("nombre", "Supervisión General"),
                "icono": _b.get("icono", "📊"),
                "descripcion": _b.get("descripcion", "Resumen general de operación, ventas AM/PM, devoluciones e inventario"),
                "usuario": _b.get("usuario", "admin"),
                "password": _b.get("password", "admin123"),
            }
        opciones_map = {
            f"{CREDENCIALES_ESTACIONES[k]['icono']} {CREDENCIALES_ESTACIONES[k]['nombre']}": k
            for k in estaciones_keys
        }

        col_est, col_jor = st.columns([3, 1])
        with col_est:
            estacion_sel_label = st.selectbox(
                "Estación de Trabajo *",
                list(opciones_map.keys()),
                index=0,
            )
            estacion_key = opciones_map[estacion_sel_label]
            info_est = CREDENCIALES_ESTACIONES[estacion_key]
            st.caption(f"ℹ️ {info_est['descripcion']}")

        with col_jor:
            jornada = st.selectbox("Jornada *", ["AM", "PM"], index=0)

        st.divider()

        col_u, col_p = st.columns(2)
        with col_u:
            usuario_input = st.text_input(
                "Usuario *",
                placeholder=f"Ej: {info_est['usuario']}",
                help="Usuario asignado a la estación.",
            )
        with col_p:
            password_input = st.text_input(
                "Contraseña *",
                type="password",
                placeholder="••••••••",
                help="Contraseña operativa.",
            )

        st.write("")
        if st.button("🚀 Ingresar a la Estación", type="primary", use_container_width=True):
            valido, msg, data = verificar_credenciales(
                estacion_key=estacion_key,
                usuario_input=usuario_input,
                password_input=password_input,
            )
            if valido and data:
                st.session_state["autenticado"] = True
                st.session_state["estacion_activa"] = estacion_key
                st.session_state["nombre_estacion"] = data["nombre"]
                st.session_state["jornada_activa"] = jornada
                st.session_state["usuario_activo"] = usuario_input.strip()
                st.session_state["rol_activo"] = data.get("rol", "operario")
                st.session_state["sonido_activo"] = True
                st.success(f"Bienvenido. Acceso a {data['nombre']}.")
                st.rerun()
            else:
                st.error(f"❌ {msg}")

        with st.expander("🔑 Credenciales por Defecto (Para pruebas)"):
            st.markdown(
                """
                - **Facturación y Ruta:** `facturacion` / `fac123`
                - **Preparación de Pedidos:** `picking` / `pick123`
                - **Verificación, Empaque y Foto:** `empaque` / `emp123`
                - **Recepción, Devoluciones y Cierre:** `cierre` / `cie123`
                - **Ruta Domiciliarios:** `domi1` / `ruta123`
                - **Supervisión General:** `admin` / `admin123`
                """
            )


def _render_encabezado_estacion():
    """Encabezado sobrio corporativo para usuario autenticado."""
    est_key = normalizar_clave_estacion(st.session_state.get("estacion_activa", "FACTURACION_RUTA"))
    est_nombre = CREDENCIALES_ESTACIONES.get(est_key, {}).get("nombre", st.session_state.get("nombre_estacion", "Estación"))
    jornada = st.session_state.get("jornada_activa", "AM")
    usuario = st.session_state.get("usuario_activo", "Operario")
    rol = st.session_state.get("rol_activo", "operario")

    with st.container(border=True):
        col_logo, col_info, col_logout = st.columns([1, 4, 1.5], vertical_alignment="center")

        with col_logo:
            _render_logo(width=110)

        with col_info:
            st.markdown(f"### NEXTURA CONTROL")
            st.markdown(
                f"<span class='station-badge'>{est_nombre}</span> · "
                f"**Jornada:** `{jornada}` | **Operario:** `{usuario}`",
                unsafe_allow_html=True,
            )

        with col_logout:
            col_snd, col_btn_out = st.columns([1, 1], vertical_alignment="center")
            with col_snd:
                sonido = st.toggle("🔔", value=st.session_state.get("sonido_activo", True), help="Activar beeps sonoros")
                st.session_state["sonido_activo"] = sonido
            with col_btn_out:
                if st.button("🚪 Salir", help="Cerrar sesión operativa", use_container_width=True):
                    cerrar_sesion()
                    st.rerun()

    # Si es Administrador, permitir conmutador rápido de estación sin números
    if rol == "admin":
        with st.expander("Tablero de Control del Supervisor", expanded=True):
            render_tablero_supervisor()
    if False:
        with st.container(border=True):
            col_adm1, col_adm2 = st.columns([3, 2], vertical_alignment="center")
            with col_adm1:
                st.caption("🛡️ **Modo Supervisor:** Puede inspeccionar cualquiera de las estaciones directamente:")
            with col_adm2:
                opciones_admin = {
                    "Facturación y Ruta": "FACTURACION_RUTA",
                    "Preparación de Pedidos": "PREPARACION_PEDIDOS",
                    "Verificación, Empaque y Foto": "VERIFICACION_EMPAQUE",
                    "Recepción, Devoluciones y Cierre": "RECEPCION_CIERRE",
                    "Ruta Domiciliarios": "RUTA_DOMICILIARIOS",
                }
                idx_actual = list(opciones_admin.values()).index(est_key) if est_key in opciones_admin.values() else 0
                cambio_est = st.selectbox(
                    "Conmutar Estación",
                    list(opciones_admin.keys()),
                    index=idx_actual,
                    label_visibility="collapsed",
                )
                nueva_key = opciones_admin[cambio_est]
                if nueva_key != est_key:
                    st.session_state["estacion_activa"] = nueva_key
                    st.session_state["nombre_estacion"] = CREDENCIALES_ESTACIONES[nueva_key]["nombre"]
                    st.rerun()


def main():
    # 1. Asegurar base de datos inicializada y restaurar desde Google Sheets antes de renderizar
    init_db()
    if "sheets_restaurado" not in st.session_state:
        restaurar_desde_sheets_si_vacio()
        st.session_state["sheets_restaurado"] = True

    # 2. Control de Acceso: Si no está autenticado, renderizar pantalla de Login
    if not st.session_state.get("autenticado", False):
        _render_pantalla_login()
        return

    # 3. Encabezado corporativo de sesión
    _render_encabezado_estacion()

    # 4. Enrutamiento exclusivo por Estación (con soporte de claves semánticas e históricas)
    estacion_activa_raw = st.session_state.get("estacion_activa", "FACTURACION_RUTA")
    estacion_activa = normalizar_clave_estacion(estacion_activa_raw)
    usuario_activo = st.session_state.get("usuario_activo", "Operario")
    jornada_activa = st.session_state.get("jornada_activa", "AM")
    sonido_activo = st.session_state.get("sonido_activo", True)

    with st.container(border=True):
        if estacion_activa == "FACTURACION_RUTA":
            render_estacion_1_facturacion(
                usuario=usuario_activo,
                jornada=jornada_activa,
                sonido_activo=sonido_activo,
            )
        elif estacion_activa == "PREPARACION_PEDIDOS":
            render_estacion_2_picking(
                usuario=usuario_activo,
                jornada=jornada_activa,
                sonido_activo=sonido_activo,
            )
        elif estacion_activa == "VERIFICACION_EMPAQUE":
            render_estacion_3_verificacion(
                usuario=usuario_activo,
                jornada=jornada_activa,
                sonido_activo=sonido_activo,
            )
        elif estacion_activa == "RECEPCION_CIERRE":
            render_estacion_4_cierre(
                usuario=usuario_activo,
                jornada=jornada_activa,
                sonido_activo=sonido_activo,
            )
        elif estacion_activa == "RUTA_DOMICILIARIOS":
            render_estacion_ruta(
                usuario=usuario_activo,
                jornada=jornada_activa,
                sonido_activo=sonido_activo,
            )
        elif estacion_activa in ("SUPERVISION_GENERAL", "SUPERVISION") or "Supervisión" in str(estacion_activa):
            render_estacion_supervisor(st.session_state.get("usuario", "admin"), st.session_state.get("jornada", "AM"), st.session_state.get("sonido_activo", True))
        else:
            st.error("Estación operativa no válida.")


if __name__ == "__main__":
    main()


if "CREDENCIALES_ESTACIONES" in globals() and isinstance(CREDENCIALES_ESTACIONES, dict):
    if "SUPERVISION_GENERAL" not in CREDENCIALES_ESTACIONES:
        _sup_base = (
            CREDENCIALES_ESTACIONES.get("SUPERVISION")
            or CREDENCIALES_ESTACIONES.get("ADMIN")
            or {}
        )
        CREDENCIALES_ESTACIONES["SUPERVISION_GENERAL"] = {
            "nombre": _sup_base.get("nombre", "Supervisión General"),
            "icono": _sup_base.get("icono", "📊"),
            "descripcion": _sup_base.get(
                "descripcion",
                "Resumen general de operación, ventas AM/PM, devoluciones e inventario",
            ),
            "usuario": _sup_base.get("usuario", "admin"),
        }
