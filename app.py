from __future__ import annotations

from pathlib import Path
import streamlit as st
import streamlit.components.v1 as components

from core.database import init_db
from core.sheets_sync import (
    inicializar_estructura_sheets,
    leer_usuarios_sheets,
    modulo_esta_habilitado,
    restaurar_desde_sheets_si_vacio,
)
from core.auth import (
    CREDENCIALES_ESTACIONES,
    verificar_credenciales_modular,
    cerrar_sesion,
    normalizar_clave_estacion,
    modulo_a_estacion_key,
    estacion_a_modulo_key,
)
from core.supervisor_dashboard import render_tablero_supervisor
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

        /* Fondo corporativo claro y descansado + sin scroll horizontal en móvil */
        html, body, .stApp, [data-testid="stAppViewContainer"], section.main {
            background-color: #F4F7FA !important;
            color: #0F172A !important;
            overflow-x: hidden !important;
            max-width: 100vw !important;
        }
        .stApp, [data-testid="stAppViewContainer"], [data-testid="stHeader"] {
            background-color: #F4F7FA !important;
            color: #0F172A !important;
        }
        header[data-testid="stHeader"] {
            background-color: #F4F7FA !important;
            border-bottom: 1px solid #E2E8F0;
        }

        /* Centrado elegante y respiro visual en escritorio y móvil */
        .block-container {
            max-width: 1080px;
            width: 100% !important;
            padding-top: 1.4rem;
            padding-bottom: 3rem;
            margin: 0 auto;
            box-sizing: border-box;
        }

        @media (max-width: 768px) {
            .block-container {
                padding-top: 0.75rem;
                padding-left: 0.7rem !important;
                padding-right: 0.7rem !important;
            }
            div[data-testid="stVerticalBlockBorderWrapper"] {
                padding: 14px 12px !important;
            }
            div[data-testid="stHorizontalBlock"] {
                gap: 0.65rem !important;
            }
            div[data-testid="stDataFrame"], .stDataFrame {
                max-width: 100% !important;
                overflow-x: auto !important;
            }
        }

        /* Títulos y textos legibles en alto contraste */
        h1, h2, h3, h4, h5, h6, .stMarkdown p, [data-testid="stCaptionContainer"] p {
            color: #0F172A;
        }

        /* Tarjetas limpias para bloques operativos */
        div[data-testid="stVerticalBlockBorderWrapper"] {
            border-radius: 12px;
            border: 1px solid #CBD5E1;
            background: #FFFFFF !important;
            padding: 20px 22px;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
            margin-bottom: 1.1rem;
        }

        /* Métricas limpias, legibles y sin truncamiento */
        div[data-testid="stMetric"] {
            background: #FFFFFF !important;
            border: 1px solid #CBD5E1;
            border-radius: 10px;
            padding: 12px 16px;
        }
        div[data-testid="stMetric"] label,
        div[data-testid="stMetricLabel"] p {
            color: #1E293B !important;
            font-weight: 600;
            font-size: 0.88rem !important;
            white-space: normal !important;
        }
        div[data-testid="stMetricValue"],
        div[data-testid="stMetricValue"] > div {
            color: #0F172A !important;
            font-weight: 700;
            font-size: clamp(1.1rem, 2.2vw, 1.48rem) !important;
            white-space: normal !important;
            overflow: visible !important;
            text-overflow: unset !important;
            word-break: break-word;
            line-height: 1.2;
        }

        /* Botones amplios (>= 48px) y legibles para uso táctil en Android */
        .stButton > button,
        div[data-testid="stFormSubmitButton"] > button,
        div[data-testid="stDownloadButton"] > button,
        div[data-testid="stLinkButton"] > a {
            min-height: 48px !important;
            font-size: 1rem !important;
            border-radius: 10px;
            font-weight: 600;
            padding-top: 0.65rem !important;
            padding-bottom: 0.65rem !important;
        }
        .stButton > button[kind="primary"],
        div[data-testid="stFormSubmitButton"] > button[kind="primary"] {
            background: #1D4ED8 !important;
            color: #FFFFFF !important;
            border: none;
            padding: 0.65rem 1.35rem;
            transition: background-color 0.15s ease, transform 0.12s ease;
        }
        .stButton > button[kind="primary"] p,
        div[data-testid="stFormSubmitButton"] > button[kind="primary"] p {
            color: #FFFFFF !important;
        }
        .stButton > button[kind="secondary"],
        div[data-testid="stDownloadButton"] > button {
            background: #FFFFFF !important;
            color: #0F172A !important;
            border: 1.5px solid #94A3B8 !important;
        }

        .stButton > button[kind="primary"]:hover,
        div[data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
            background: #1F6AFF !important;
            transform: translateY(-1px);
        }

        /* Inputs, TextAreas y Selects uniformes sin fondos negros */
        div[data-baseweb="input"] > div,
        div[data-baseweb="textarea"] > div,
        div[data-baseweb="select"] > div {
            border-radius: 9px !important;
            border: 1.5px solid #94A3B8 !important;
            background-color: #FFFFFF !important;
            color: #0F172A !important;
        }
        div[data-baseweb="input"] input,
        div[data-baseweb="textarea"] textarea,
        div[data-baseweb="select"] span,
        div[data-baseweb="select"] div {
            color: #0F172A !important;
            background-color: #FFFFFF !important;
            -webkit-text-fill-color: #0F172A !important;
            font-size: 1rem !important;
        }
        div[data-baseweb="input"] input::placeholder,
        div[data-baseweb="textarea"] textarea::placeholder {
            color: #64748B !important;
            -webkit-text-fill-color: #64748B !important;
            opacity: 1 !important;
        }
        ul[data-baseweb="menu"],
        div[data-baseweb="popover"] > div {
            background-color: #FFFFFF !important;
            color: #0F172A !important;
            border: 1px solid #CBD5E1 !important;
        }
        ul[data-baseweb="menu"] li {
            color: #0F172A !important;
            font-size: 0.98rem !important;
        }

        /* Expanders y Pestañas claros */
        details[data-testid="stExpander"],
        div[data-testid="stExpander"] {
            background-color: #FFFFFF !important;
            border: 1px solid #CBD5E1 !important;
            border-radius: 10px !important;
        }
        .stTabs [data-baseweb="tab"] {
            background-color: #FFFFFF;
            color: #1E293B;
            font-size: 0.95rem;
            font-weight: 600;
        }
        .stTabs [aria-selected="true"] {
            color: #1D4ED8 !important;
            border-bottom-color: #1D4ED8 !important;
        }

        /* Etiquetas de filtros legibles y amplias */
        div[data-testid="stWidgetLabel"] label p {
            color: #0F172A !important;
            font-weight: 600;
            font-size: 0.95rem !important;
        }

        /* Badge visual para estación activa */
        .station-badge {
            display: inline-block;
            background: rgba(29, 78, 216, 0.09);
            color: #1D4ED8;
            border: 1px solid rgba(29, 78, 216, 0.28);
            border-radius: 6px;
            padding: 3px 11px;
            font-size: 0.86rem;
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


def _obtener_modulo_url() -> str:
    """Lee ?modulo=<clave> desde st.query_params de forma segura."""
    try:
        val = st.query_params.get("modulo", "")
        if isinstance(val, list):
            val = val[0] if val else ""
        return str(val or "").strip().lower()
    except Exception:
        return ""


def _render_pantalla_login():
    """Pantalla de inicio / Login con soporte modular por URL y Google Sheets."""
    modulo_url = _obtener_modulo_url()
    estacion_url_key = modulo_a_estacion_key(modulo_url) if modulo_url else ""

    with st.container(border=True):
        col_l, col_r = st.columns([1, 4], vertical_alignment="center")
        with col_l:
            _render_logo(width=140)
        with col_r:
            st.markdown('<h2 translate="no" class="notranslate" style="margin:0;color:#0F172A;">Bienvenida a Nextura Control</h2>', unsafe_allow_html=True)
            st.caption("Control de entregas, domicilios y cuadre diario de caja · Distribuciones M&D")

    if modulo_url and not estacion_url_key:
        st.error(f"Módulo '{modulo_url}' no reconocido en el sistema.")
        return

    if modulo_url and not modulo_esta_habilitado(modulo_url):
        st.error("Módulo no habilitado en su plan actual. Contacte a Nextura Control.")
        return

    usuarios_sheets = leer_usuarios_sheets()

    with st.container(border=True):
        st.markdown("#### Ingresar a tu Estación")
        if modulo_url:
            st.write("Escribe tu usuario y contraseña para comenzar tu turno.")
        else:
            st.write("Escribe tu usuario, contraseña y elige tu jornada.")

        estaciones_keys = [
            "FACTURACION_RUTA",
            "PREPARACION_PEDIDOS",
            "VERIFICACION_EMPAQUE",
            "RECEPCION_CIERRE",
            "RUTA_DOMICILIARIOS",
            "SUPERVISION_GENERAL",
        ]
        opciones_map = {
            f"{CREDENCIALES_ESTACIONES[k]['icono']} {CREDENCIALES_ESTACIONES[k]['nombre']}": k
            for k in estaciones_keys
        }

        col_est, col_jor = st.columns([3, 1])
        estacion_key = "FACTURACION_RUTA"
        with col_est:
            if estacion_url_key:
                label_unica = f"{CREDENCIALES_ESTACIONES[estacion_url_key]['icono']} {CREDENCIALES_ESTACIONES[estacion_url_key]['nombre']}"
                st.selectbox(
                    "Estación de Trabajo *",
                    [label_unica],
                    index=0,
                    disabled=True,
                )
                estacion_key = estacion_url_key
                info_est = CREDENCIALES_ESTACIONES[estacion_key]
                st.caption(f"ℹ️ {info_est['descripcion']}")
            elif usuarios_sheets:
                st.text_input(
                    "Estación de Trabajo",
                    value="Asignación automática según usuario",
                    disabled=True,
                )
                info_est = {"usuario": "usuario", "descripcion": "El sistema dirigirá automáticamente a su estación asignada."}
            else:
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
            valido, msg, data = verificar_credenciales_modular(
                usuario_input=usuario_input,
                password_input=password_input,
                modulo_url=modulo_url,
                estacion_fallback=estacion_key,
            )
            if valido and data:
                est_asignada_key = data.get("estacion_key", estacion_key)
                st.session_state["autenticado"] = True
                st.session_state["estacion_activa"] = est_asignada_key
                st.session_state["modulo_activo"] = data.get("modulo_key") or estacion_a_modulo_key(est_asignada_key)
                st.session_state["nombre_estacion"] = data["nombre"]
                st.session_state["jornada_activa"] = jornada
                st.session_state["usuario_activo"] = data["usuario"]
                st.session_state["usuario_actual"] = data["usuario"]
                st.session_state["nombre_responsable"] = data.get("nombre_completo") or data["usuario"]
                st.session_state["rol_activo"] = data.get("rol", "operario")
                st.session_state["sonido_activo"] = True
                st.success(f"Bienvenido, {st.session_state['nombre_responsable']}. Acceso a {data['nombre']}.")
                st.rerun()
            else:
                st.error(f"❌ {msg}")

        if not usuarios_sheets:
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
    usuario = st.session_state.get("usuario_actual") or st.session_state.get("usuario_activo", "Operario")
    responsable = st.session_state.get("nombre_responsable") or usuario
    rol = st.session_state.get("rol_activo", "operario")

    with st.container(border=True):
        col_logo, col_info, col_logout = st.columns([1, 4, 1.5], vertical_alignment="center")

        with col_logo:
            _render_logo(width=110)

        with col_info:
            st.markdown('<h3 translate="no" class="notranslate" style="margin:0;">NEXTURA CONTROL</h3>', unsafe_allow_html=True)
            st.markdown(
                f"<span class='station-badge notranslate' translate='no'>{est_nombre}</span> · "
                f"**Jornada:** `{jornada}` | **Responsable:** `{responsable}` (`{usuario}`)",
                unsafe_allow_html=True,
            )

        with col_logout:
            col_snd, col_btn_out = st.columns([1, 1.3], gap="medium", vertical_alignment="center")
            with col_snd:
                st.markdown("<div style='padding: 4px 2px;'>", unsafe_allow_html=True)
                sonido = st.toggle("🔔", value=st.session_state.get("sonido_activo", True), help="Activar beeps sonoros", key="hdr_toggle_sonido")
                st.session_state["sonido_activo"] = sonido
                st.markdown("</div>", unsafe_allow_html=True)
            with col_btn_out:
                if st.button("🚪 Salir", help="Cerrar sesión operativa", use_container_width=True, key="hdr_btn_salir"):
                    st.session_state["confirmar_salir_app"] = True
                    st.rerun()

    if st.session_state.get("confirmar_salir_app"):
        with st.container(border=True):
            st.warning("¿Seguro que deseas cerrar tu sesión operativa?")
            cs1, cs2 = st.columns(2, gap="medium")
            with cs1:
                if st.button("✅ Sí, cerrar sesión", type="primary", use_container_width=True, key="hdr_btn_salir_si"):
                    st.session_state.pop("confirmar_salir_app", None)
                    cerrar_sesion()
                    st.rerun()
            with cs2:
                if st.button("↩️ Cancelar", use_container_width=True, key="hdr_btn_salir_no"):
                    st.session_state.pop("confirmar_salir_app", None)
                    st.rerun()

    # Evitar duplicar el tablero cuando ya se está en SUPERVISION_GENERAL
    if rol == "admin" and est_key != "SUPERVISION_GENERAL":
        with st.expander("Tablero de Control del Supervisor", expanded=False):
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
                    try:
                        st.cache_data.clear()
                    except Exception:
                        pass
                    st.rerun()


def main():
    # 1. Asegurar base de datos inicializada, estructura de Sheets y restaurar desde Google Sheets
    init_db()
    if "sheets_estructura_inicializada" not in st.session_state:
        inicializar_estructura_sheets()
        st.session_state["sheets_estructura_inicializada"] = True
    if "sheets_restaurado" not in st.session_state:
        restaurar_desde_sheets_si_vacio()
        st.session_state["sheets_restaurado"] = True

    # 2. Control de Acceso: Si no está autenticado, renderizar pantalla de Login
    if not st.session_state.get("autenticado", False):
        _render_pantalla_login()
        return

    # 3. Verificar que el módulo activo siga habilitado en Config_Modulos
    estacion_activa_raw = st.session_state.get("estacion_activa", "FACTURACION_RUTA")
    estacion_activa = normalizar_clave_estacion(estacion_activa_raw)
    modulo_clave = st.session_state.get("modulo_activo") or estacion_a_modulo_key(estacion_activa)
    if modulo_clave and not modulo_esta_habilitado(modulo_clave):
        st.error("Módulo no habilitado en su plan actual. Contacte a Nextura Control.")
        if st.button("🚪 Cerrar sesión"):
            cerrar_sesion()
            st.rerun()
        return

    # 4. Encabezado corporativo de sesión
    _render_encabezado_estacion()

    # 5. Enrutamiento exclusivo por Estación (con soporte de claves semánticas e históricas)
    usuario_activo = st.session_state.get("usuario_actual") or st.session_state.get("usuario_activo", "Operario")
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
            render_estacion_supervisor(usuario_activo, jornada_activa, sonido_activo)
        else:
            st.error("Estación operativa no válida.")


if __name__ == "__main__":
    main()
