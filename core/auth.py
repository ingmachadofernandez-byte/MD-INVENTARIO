from __future__ import annotations

from typing import Dict, Any, Optional, Tuple
import streamlit as st

# ==============================================================================
# DICCIONARIO CENTRAL DE CREDENCIALES POR ESTACIÓN OPERATIVA
# Nombres en español sin números, exactamente según directriz técnica:
# - Facturación y Ruta
# - Preparación de Pedidos
# - Verificación, Empaque y Foto
# - Recepción, Devoluciones y Cierre
# - Ruta Domiciliarios
# ==============================================================================
CREDENCIALES_ESTACIONES: Dict[str, Dict[str, Any]] = {
    "FACTURACION_RUTA": {
        "usuario": "facturacion",
        "password": "fac123",
        "nombre": "Facturación y Ruta",
        "icono": "🧾",
        "rol": "facturador",
        "descripcion": "Registro y selección de facturas, reserva de stock, despachos y domiciliarios.",
    },
    "PREPARACION_PEDIDOS": {
        "usuario": "picking",
        "password": "pick123",
        "nombre": "Preparación de Pedidos",
        "icono": "📦",
        "rol": "picker",
        "descripcion": "Alistamiento por FEFO (vencimiento próximo) y confirmación de lote/código.",
    },
    "VERIFICACION_EMPAQUE": {
        "usuario": "empaque",
        "password": "emp123",
        "nombre": "Verificación, Empaque y Foto",
        "icono": "📸",
        "rol": "verificador",
        "descripcion": "Cotejo físico, captura de foto de evidencia, descuento definitivo y soporte de despacho.",
    },
    "RECEPCION_CIERRE": {
        "usuario": "cierre",
        "password": "cie123",
        "nombre": "Recepción, Devoluciones y Cierre",
        "icono": "⚖️",
        "rol": "auditor",
        "descripcion": "Ingreso de compras, bandeja de revisión de devoluciones, liquidación y reporte diario.",
    },
    "RUTA_DOMICILIARIOS": {
        "usuario": "domi1",
        "password": "ruta123",
        "nombre": "Ruta Domiciliarios",
        "icono": "🛵",
        "rol": "domiciliario",
        "descripcion": "Vista móvil ágil para marcar entregas/devoluciones y cuadre de ruta.",
    },
    "ADMIN": {
        "usuario": "admin",
        "password": "admin123",
        "nombre": "Supervisión General / Admin",
        "icono": "🛡️",
        "rol": "admin",
        "descripcion": "Acceso maestro a todas las estaciones de la línea operativa.",
    },
}

# Alias de compatibilidad hacia claves históricas
CREDENCIALES_ESTACIONES["ESTACION_1"] = CREDENCIALES_ESTACIONES["FACTURACION_RUTA"]
CREDENCIALES_ESTACIONES["ESTACION_2"] = CREDENCIALES_ESTACIONES["PREPARACION_PEDIDOS"]
CREDENCIALES_ESTACIONES["ESTACION_3"] = CREDENCIALES_ESTACIONES["VERIFICACION_EMPAQUE"]
CREDENCIALES_ESTACIONES["ESTACION_4"] = CREDENCIALES_ESTACIONES["RECEPCION_CIERRE"]
CREDENCIALES_ESTACIONES["RUTA"] = CREDENCIALES_ESTACIONES["RUTA_DOMICILIARIOS"]



USUARIOS_DOMICILIARIOS = {
    "fernando": {
        "password": "ruta123",
        "domiciliario": "Fernando",
        "nombre": "Ruta · Fernando",
    },
    "jannier": {
        "password": "ruta123",
        "domiciliario": "Jannier",
        "nombre": "Ruta · Jannier",
    },
    "domiciliario3": {
        "password": "ruta123",
        "domiciliario": "Domiciliario 3",
        "nombre": "Ruta · Domiciliario 3",
    },
    "domiciliario 3": {
        "password": "ruta123",
        "domiciliario": "Domiciliario 3",
        "nombre": "Ruta · Domiciliario 3",
    },
}

DOMICILIARIO_POR_USUARIO = {
    "fernando": "Fernando",
    "jannier": "Jannier",
    "domiciliario3": "Domiciliario 3",
    "domiciliario 3": "Domiciliario 3",
}

def normalizar_clave_estacion(clave: str) -> str:
    """Traduce claves históricas (ESTACION_1, etc.) a las claves semánticas."""
    mapeo = {
        "ESTACION_1": "FACTURACION_RUTA",
        "ESTACION_2": "PREPARACION_PEDIDOS",
        "ESTACION_3": "VERIFICACION_EMPAQUE",
        "ESTACION_4": "RECEPCION_CIERRE",
        "RUTA": "RUTA_DOMICILIARIOS",
    }
    return mapeo.get(clave, clave)


def verificar_credenciales(
    estacion_key: str,
    usuario_input: str,
    password_input: str,
) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """Valida el usuario y contraseña contra la estación elegida (o credencial Admin)."""
    user_clean = (usuario_input or "").strip()
    pass_clean = (password_input or "").strip()

    if not user_clean or not pass_clean:
        return False, "Por favor ingrese usuario y contraseña.", None

    # Verificación de credencial Admin global
    admin_info = CREDENCIALES_ESTACIONES.get("ADMIN")
    if (
        admin_info
        and user_clean.lower() == admin_info["usuario"].lower()
        and pass_clean == admin_info["password"]
    ):
        return True, "Acceso concedido como Administrador.", admin_info

    # Verificación de credencial específica de la estación seleccionada
    _norm_domi = normalizar_clave_estacion(estacion_key) if estacion_key else ""
    _domi_cfg = USUARIOS_DOMICILIARIOS.get(user_clean.lower()) if _norm_domi in ("RUTA_DOMICILIARIOS", "RUTA") else None
    if _domi_cfg and password_input == _domi_cfg["password"]:
        _base_domi = CREDENCIALES_ESTACIONES.get(_norm_domi) or target_estacion or {}
        _data_domi = dict(_base_domi)
        _data_domi["nombre"] = _domi_cfg["nombre"]
        _data_domi["domiciliario_asignado"] = _domi_cfg["domiciliario"]
        return True, "Acceso concedido.", _data_domi
    target_estacion = CREDENCIALES_ESTACIONES.get(estacion_key)
    if not target_estacion:
        norm_key = normalizar_clave_estacion(estacion_key)
        target_estacion = CREDENCIALES_ESTACIONES.get(norm_key)

    if not target_estacion:
        return False, "Estación no reconocida.", None

    if (
        user_clean.lower() == target_estacion["usuario"].lower()
        and pass_clean == target_estacion["password"]
    ):
        return True, "Acceso concedido.", target_estacion

    return False, "Usuario o contraseña incorrectos para la estación seleccionada.", None


def cerrar_sesion() -> None:
    """Limpia las variables de sesión y regresa a la pantalla de login."""
    keys_to_clear = [
        "autenticado",
        "estacion_activa",
        "jornada_activa",
        "usuario_activo",
        "rol_activo",
        "nombre_estacion",
        "admin_switcher",
    ]
    for k in keys_to_clear:
        if k in st.session_state:
            del st.session_state[k]
