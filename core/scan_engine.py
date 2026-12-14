from __future__ import annotations

import base64
import io
import json
import os
import re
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

    @staticmethod
    def extraer_factura_con_gemini(imagen_bytes: bytes) -> Dict[str, Any]:
        """
        Extrae datos de una foto de factura usando Gemini Vision (REST API).
        Retorna dict con `activo`, `legible`, `nro_factura`, `cliente`, `direccion`, `telefono`, `valor`.
        Si no hay API key o falla la red, retorna `activo=False` para fallback seguro.
        """
        res: Dict[str, Any] = {
            "activo": False,
            "legible": False,
            "nro_factura": "",
            "cliente": "",
            "direccion": "",
            "telefono": "",
            "valor": 0.0,
            "motivo": "",
        }
        if not imagen_bytes:
            res["motivo"] = "imagen_vacia"
            return res

        api_key = ""
        try:
            api_key = str(
                st.secrets.get("GEMINI_API_KEY")
                or st.secrets.get("gemini_api_key")
                or st.secrets.get("GOOGLE_API_KEY")
                or ""
            ).strip()
        except Exception:
            api_key = ""
        if not api_key:
            api_key = str(
                os.environ.get("GEMINI_API_KEY")
                or os.environ.get("GOOGLE_API_KEY")
                or ""
            ).strip()

        if not api_key:
            res["motivo"] = "sin_api_key"
            return res

        try:
            import requests
            from PIL import Image, ImageOps

            img = Image.open(io.BytesIO(imagen_bytes))
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((1600, 1600))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85, optimize=True)
            img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

            prompt = (
                "Analiza esta foto de una factura o tirilla de entrega en Colombia. "
                "Extrae exactamente los siguientes campos en JSON válido:\n"
                '- "nro_factura": número o código de factura (ej. "FE 28054", "FAC-1050"), o "" si no es visible.\n'
                '- "cliente": nombre o razón social del cliente/droguería, o "" si no es visible.\n'
                '- "direccion": dirección o barrio de entrega, o "" si no es visible.\n'
                '- "telefono": número de teléfono o celular (solo dígitos), o "" si no es visible.\n'
                '- "valor": valor total a pagar como número (sin puntos ni signos $, ej. 145000), o 0 si no es visible.\n'
                '- "legible": true si la imagen permite leer datos de la factura, false si está borrosa o ilegible.'
            )

            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
            payload = {
                "contents": [
                    {
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": "image/jpeg", "data": img_b64}},
                        ]
                    }
                ],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            }
            resp = requests.post(url, json=payload, timeout=15)
            if resp.status_code != 200:
                res["motivo"] = f"http_{resp.status_code}"
                return res

            data = resp.json()
            text_out = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            ).strip()
            if not text_out:
                res["motivo"] = "respuesta_vacia"
                return res

            # Limpiar posibles bloques markdown ```json
            text_out = re.sub(r"^```(?:json)?\s*|\s*```$", "", text_out, flags=re.IGNORECASE | re.DOTALL).strip()
            parsed = json.loads(text_out)

            res["activo"] = True
            res["legible"] = bool(parsed.get("legible", True))
            res["nro_factura"] = str(parsed.get("nro_factura") or "").strip().upper()
            res["cliente"] = " ".join(str(parsed.get("cliente") or "").split()).strip()
            res["direccion"] = " ".join(str(parsed.get("direccion") or "").split()).strip()
            res["telefono"] = re.sub(r"\D+", "", str(parsed.get("telefono") or ""))[:12]
            try:
                val_raw = str(parsed.get("valor") or 0).replace("$", "").replace(",", "").strip()
                res["valor"] = max(0.0, float(val_raw or 0))
            except Exception:
                res["valor"] = 0.0
            return res
        except Exception as exc:
            res["motivo"] = f"error:{exc}"
            return res
