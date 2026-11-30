from __future__ import annotations

import time
from datetime import datetime
from typing import Optional, Dict, Any
import streamlit as st
import streamlit.components.v1 as components
from core.database import get_connection


class ScanEngine:
    """Motor central de escaneo y auditoría Scan-First para Nextura Control."""

    DEBOUNCE_SECONDS = 1.8

    @staticmethod
    def play_feedback_sound(status: str, enabled: bool = True) -> None:
        """Emite retroalimentación sonora vía Web Audio API sin dependencias externas."""
        if not enabled:
            return

        if status == "OK":
            js_code = """
            <script>
            (function() {
                try {
                    const ctx = new (window.AudioContext || window.webkitAudioContext)();
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = 'sine';
                    osc.frequency.setValueAtTime(880, ctx.currentTime);
                    osc.frequency.setValueAtTime(1174.66, ctx.currentTime + 0.08);
                    gain.gain.setValueAtTime(0.25, ctx.currentTime);
                    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.22);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start();
                    osc.stop(ctx.currentTime + 0.22);
                } catch(e) {}
            })();
            </script>
            """
        else:
            js_code = """
            <script>
            (function() {
                try {
                    const ctx = new (window.AudioContext || window.webkitAudioContext)();
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = 'sawtooth';
                    osc.frequency.setValueAtTime(220, ctx.currentTime);
                    osc.frequency.setValueAtTime(165, ctx.currentTime + 0.15);
                    gain.gain.setValueAtTime(0.3, ctx.currentTime);
                    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start();
                    osc.stop(ctx.currentTime + 0.35);
                } catch(e) {}
            })();
            </script>
            """
        components.html(js_code, height=0, width=0)

    @staticmethod
    def classify_and_lookup(raw_code: str) -> Dict[str, Any]:
        """
        Identifica el tipo de código escaneado (Ubicación, Factura/Pedido, Lote, Producto).
        """
        code = str(raw_code).strip().upper()
        if not code:
            return {"tipo": "VACIO", "encontrado": False, "data": None, "codigo_limpio": ""}

        conn = get_connection()
        cursor = conn.cursor()

        try:
            # 1. Ubicación (Prefijo LOC-)
            if code.startswith("LOC-"):
                cursor.execute("SELECT * FROM ubicaciones WHERE codigo_qr = ?", (code,))
                row = cursor.fetchone()
                return {
                    "tipo": "UBICACION",
                    "encontrado": row is not None,
                    "data": dict(row) if row else None,
                    "codigo_limpio": code,
                }

            # 2. Factura o Pedido (Prefijo FAC- o PED-)
            if code.startswith("FAC-") or code.startswith("PED-"):
                cursor.execute("SELECT * FROM pedidos WHERE numero_factura = ?", (code,))
                row = cursor.fetchone()
                return {
                    "tipo": "PEDIDO",
                    "encontrado": row is not None,
                    "data": dict(row) if row else None,
                    "codigo_limpio": code,
                }

            # 3. Lote (Prefijo LOT-)
            if code.startswith("LOT-"):
                cursor.execute(
                    """SELECT i.*, p.nombre as producto_nombre
                       FROM inventario i
                       LEFT JOIN productos p ON i.sku = p.sku
                       WHERE i.lote = ?""",
                    (code,),
                )
                rows = [dict(r) for r in cursor.fetchall()]
                return {
                    "tipo": "LOTE",
                    "encontrado": len(rows) > 0,
                    "data": rows,
                    "codigo_limpio": code,
                }

            # 4. Producto (por SKU o Código de Barras EAN)
            cursor.execute(
                "SELECT * FROM productos WHERE codigo_barras = ? OR sku = ?",
                (code, code),
            )
            prod = cursor.fetchone()
            if prod:
                cursor.execute(
                    """SELECT ubicacion_qr, lote, fecha_vencimiento, cantidad, cantidad_reservada
                       FROM inventario
                       WHERE sku = ? AND cantidad > 0
                       ORDER BY fecha_vencimiento ASC""",
                    (prod["sku"],),
                )
                stock = [dict(r) for r in cursor.fetchall()]
                prod_dict = dict(prod)
                prod_dict["stock"] = stock
                return {
                    "tipo": "PRODUCTO",
                    "encontrado": True,
                    "data": prod_dict,
                    "codigo_limpio": code,
                }

            return {
                "tipo": "DESCONOCIDO",
                "encontrado": False,
                "data": None,
                "codigo_limpio": code,
            }

        finally:
            conn.close()

    @staticmethod
    def log_event(
        usuario: str,
        contexto: str,
        codigo: str,
        tipo_codigo: str,
        resultado: str,
        mensaje: str,
    ) -> None:
        """Registra auditoría inmutable de cualquier evento de escaneo."""
        try:
            conn = get_connection()
            cursor = conn.cursor()
            ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            cursor.execute(
                """INSERT INTO log_escaneos
                   (fecha_hora, usuario, contexto, codigo_leido, tipo_codigo, resultado, mensaje)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (ahora, usuario, contexto, codigo, tipo_codigo, resultado, mensaje),
            )
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"[ScanEngine Log Error] {e}")
