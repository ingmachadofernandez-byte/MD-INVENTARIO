from __future__ import annotations

from typing import Dict, Any, Optional, Tuple
import streamlit as st

from core.sheets_sync import (
    leer_usuarios_sheets,
    modulo_esta_habilitado,
)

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
    "SUPERVISION_GENERAL": {
        "usuario": "admin",
        "password": "admin123",
        "nombre": "Supervisión General / Admin",
        "icono": "📊",
        "rol": "admin",
        "descripcion": "Resumen general de operación, ventas AM/PM, devoluciones, usuarios y trazabilidad.",
    },
}

# Alias de compatibilidad hacia claves históricas
CREDENCIALES_ESTACIONES["ESTACION_1"] = CREDENCIALES_ESTACIONES["FACTURACION_RUTA"]
CREDENCIALES_ESTACIONES["ESTACION_2"] = CREDENCIALES_ESTACIONES["PREPARACION_PEDIDOS"]
CREDENCIALES_ESTACIONES["ESTACION_3"] = CREDENCIALES_ESTACIONES["VERIFICACION_EMPAQUE"]
CREDENCIALES_ESTACIONES["ESTACION_4"] = CREDENCIALES_ESTACIONES["RECEPCION_CIERRE"]
CREDENCIALES_ESTACIONES["RUTA"] = CREDENCIALES_ESTACIONES["RUTA_DOMICILIARIOS"]
CREDENCIALES_ESTACIONES["SUPERVISION"] = CREDENCIALES_ESTACIONES["SUPERVISION_GENERAL"]

MODULO_A_ESTACION: Dict[str, str] = {
    "facturacion": "FACTURACION_RUTA",
    "preparacion": "PREPARACION_PEDIDOS",
    "empaque": "VERIFICACION_EMPAQUE",
    "domiciliario": "RUTA_DOMICILIARIOS",
    "cierre": "RECEPCION_CIERRE",
    "supervisor": "SUPERVISION_GENERAL",
}

ESTACION_A_MODULO: Dict[str, str] = {v: k for k, v in MODULO_A_ESTACION.items()}


def modulo_a_estacion_key(modulo_key: str) -> str:
    """Convierte la clave URL de módulo (?modulo=...) en clave interna de estación."""
    return MODULO_A_ESTACION.get((modulo_key or "").strip().lower(), "")


def estacion_a_modulo_key(estacion_key: str) -> str:
    """Convierte clave interna de estación a clave de módulo."""
    norm = normalizar_clave_estacion(estacion_key)
    return ESTACION_A_MODULO.get(norm, "")


def normalizar_clave_estacion(clave: str) -> str:
    """Traduce claves históricas (ESTACION_1, etc.) a las claves semánticas."""
    mapeo = {
        "ESTACION_1": "FACTURACION_RUTA",
        "ESTACION_2": "PREPARACION_PEDIDOS",
        "ESTACION_3": "VERIFICACION_EMPAQUE",
        "ESTACION_4": "RECEPCION_CIERRE",
        "RUTA": "RUTA_DOMICILIARIOS",
        "SUPERVISION": "SUPERVISION_GENERAL",
        "SUPERVISOR": "SUPERVISION_GENERAL",
        "ADMIN": "SUPERVISION_GENERAL",
    }
    return mapeo.get((clave or "").strip().upper(), clave)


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


def verificar_credenciales_modular(
    usuario_input: str,
    password_input: str,
    modulo_url: str = "",
    estacion_fallback: str = "FACTURACION_RUTA",
) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """Valida credenciales contra la pestaña Usuarios de Google Sheets (con soporte de ?modulo=)."""
    user_clean = (usuario_input or "").strip()
    pass_clean = (password_input or "").strip()
    mod_url_clean = (modulo_url or "").strip().lower()

    if not user_clean or not pass_clean:
        return False, "Por favor ingrese usuario y contraseña.", None

    usuarios_sheets = leer_usuarios_sheets()
    if usuarios_sheets:
        usuario_row = None
        for r in usuarios_sheets:
            if r["usuario"].lower() == user_clean.lower() and r["password"] == pass_clean:
                usuario_row = r
                break

        if not usuario_row:
            return False, "Usuario o contraseña incorrectos.", None

        if usuario_row.get("activo", "NO") != "SI":
            return False, "Usuario desactivado. Contacte al supervisor.", None

        est_asignada = (usuario_row.get("estacion") or "").strip().lower()
        if mod_url_clean:
            if est_asignada != mod_url_clean and est_asignada != "supervisor":
                return False, f"El usuario '{usuario_row['usuario']}' no tiene acceso al módulo '{mod_url_clean}'.", None
            modulo_objetivo = mod_url_clean
        else:
            modulo_objetivo = est_asignada

        if not modulo_esta_habilitado(modulo_objetivo):
            return False, "Módulo no habilitado en su plan actual. Contacte a Nextura Control.", None

        est_key = modulo_a_estacion_key(modulo_objetivo)
        if not est_key or est_key not in CREDENCIALES_ESTACIONES:
            return False, f"Estación '{modulo_objetivo}' no reconocida.", None

        base_info = dict(CREDENCIALES_ESTACIONES[est_key])
        base_info["estacion_key"] = est_key
        base_info["modulo_key"] = modulo_objetivo
        base_info["usuario"] = usuario_row["usuario"]
        base_info["nombre_completo"] = usuario_row.get("nombre_completo") or usuario_row["usuario"]
        if est_asignada == "supervisor":
            base_info["rol"] = "admin"
        return True, "Acceso concedido.", base_info

    # Respaldo local si Google Sheets no tiene usuarios o no está conectado
    target_est = modulo_a_estacion_key(mod_url_clean) if mod_url_clean else estacion_fallback
    if mod_url_clean and not modulo_esta_habilitado(mod_url_clean):
        return False, "Módulo no habilitado en su plan actual. Contacte a Nextura Control.", None

    ok, msg, data = verificar_credenciales(
        estacion_key=target_est or "FACTURACION_RUTA",
        usuario_input=user_clean,
        password_input=pass_clean,
    )
    if ok and data:
        out = dict(data)
        out["estacion_key"] = target_est or "FACTURACION_RUTA"
        out["modulo_key"] = estacion_a_modulo_key(out["estacion_key"])
        out["usuario"] = user_clean
        out["nombre_completo"] = user_clean
        return True, msg, out
    return ok, msg, data


def cerrar_sesion() -> None:
    """Limpia las variables de sesión y regresa a la pantalla de login."""
    keys_to_clear = [
        "autenticado",
        "estacion_activa",
        "jornada_activa",
        "usuario_activo",
        "usuario_actual",
        "nombre_responsable",
        "modulo_activo",
        "rol_activo",
        "nombre_estacion",
        "admin_switcher",
    ]
    for k in keys_to_clear:
        if k in st.session_state:
            del st.session_state[k]
