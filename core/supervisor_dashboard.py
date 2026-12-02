import sqlite3
from datetime import date
from pathlib import Path
import pandas as pd
import streamlit as st
from core import sheets_sync


def _cargar_inventario_df():
    dfs = []
    try:
        sh, err = sheets_sync.get_spreadsheet_client()
        if sh and not err:
            ws = sh.worksheet("Inventario_Actual")
            vals = ws.get_all_values()
            if len(vals) > 1:
                df = pd.DataFrame(vals[1:], columns=vals[0])
                if not df.empty:
                    dfs.append(df)
    except Exception:
        pass

    for db_path in sorted(Path(".").rglob("*.db")):
        if "backups" in str(db_path):
            continue
        try:
            conn = sqlite3.connect(db_path)
            cur = conn.cursor()
            tables = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables:
                if "inventario" in t.lower() or "stock" in t.lower():
                    df_t = pd.read_sql_query(f"SELECT * FROM {t}", conn)
                    if not df_t.empty:
                        dfs.append(df_t)
            conn.close()
        except Exception:
            pass

    if not dfs:
        return pd.DataFrame(columns=["Ubicacion", "SKU", "Producto", "Cantidad", "Valor_Venta"])
    return pd.concat(dfs, ignore_index=True)


def _cargar_movimientos_df():
    dfs = []
    try:
        sh, err = sheets_sync.get_spreadsheet_client()
        if sh and not err:
            ws = sh.worksheet("Movimientos")
            vals = ws.get_all_values()
            if len(vals) > 1:
                df = pd.DataFrame(vals[1:], columns=vals[0])
                if not df.empty:
                    dfs.append(df)
    except Exception:
        pass

    db_main = Path("data/nextura_control.db")
    if db_main.exists():
        try:
            conn = sqlite3.connect(db_main)
            cur = conn.cursor()
            for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if t not in ("usuarios", "sqlite_sequence"):
                    df_t = pd.read_sql_query(f"SELECT * FROM {t}", conn)
                    if not df_t.empty:
                        df_t["_origen_tabla"] = t
                        dfs.append(df_t)
            conn.close()
        except Exception:
            pass

    if not dfs:
        return pd.DataFrame()
    return pd.concat(dfs, ignore_index=True)


def _num(series):
    if series is None:
        return pd.Series(dtype=float)
    cleaned = (
        series.astype(str)
        .str.replace("$", "", regex=False)
        .str.replace(",", "", regex=False)
        .str.strip()
    )
    return pd.to_numeric(cleaned, errors="coerce").fillna(0.0)


def render_tablero_supervisor():
    st.markdown("## Tablero de Control — Supervisor General")
    st.caption("Vista ejecutiva de estaciones, venta diaria por jornada (AM / PM) y valor de venta en inventario (Bodega vs. Estantería).")

    df_inv = _cargar_inventario_df()
    df_mov = _cargar_movimientos_df()

    # Cálculo de valor de venta en inventario: Bodega vs Estantería
    valor_bodega = 0.0
    valor_estanteria = 0.0
    und_bodega = 0.0
    und_estanteria = 0.0

    if not df_inv.empty:
        col_ubic = next((c for c in df_inv.columns if "ubic" in c.lower() or "bodega" in c.lower() or "zona" in c.lower() or "area" in c.lower()), None)
        col_cant = next((c for c in df_inv.columns if "cant" in c.lower() or "stock" in c.lower() or "und" in c.lower() or "exist" in c.lower()), None)
        col_val = next((c for c in df_inv.columns if "venta" in c.lower() or "precio" in c.lower() or "valor" in c.lower() or "total" in c.lower()), None)

        cant_s = _num(df_inv[col_cant]) if col_cant else pd.Series(1.0, index=df_inv.index)
        if col_val:
            val_s = _num(df_inv[col_val])
            # Si la columna parece precio unitario y hay cantidad, multiplica solo cuando no parece ya total
            if "unit" in col_val.lower() or "precio" in col_val.lower():
                monto_s = cant_s * val_s
            else:
                monto_s = val_s
        else:
            monto_s = cant_s

        ubic_s = df_inv[col_ubic].astype(str).str.lower() if col_ubic else pd.Series("bodega", index=df_inv.index)
        mask_est = ubic_s.str.contains("estant|principal|exhib|vitrin|mostrad", regex=True)

        valor_estanteria = float(monto_s[mask_est].sum())
        valor_bodega = float(monto_s[~mask_est].sum())
        und_estanteria = float(cant_s[mask_est].sum())
        und_bodega = float(cant_s[~mask_est].sum())

    # Cálculo de venta diaria por jornada (AM vs PM)
    venta_am = 0.0
    venta_pm = 0.0
    hoy_str = date.today().isoformat()

    if not df_mov.empty:
        col_jornada = next((c for c in df_mov.columns if "jornada" in c.lower() or "turno" in c.lower()), None)
        col_monto = next((c for c in df_mov.columns if "total" in c.lower() or "venta" in c.lower() or "valor" in c.lower() or "monto" in c.lower() or "subtotal" in c.lower()), None)
        col_fecha = next((c for c in df_mov.columns if "fecha" in c.lower()), None)

        df_dia = df_mov.copy()
        if col_fecha:
            m_hoy = df_dia[col_fecha].astype(str).str.startswith(hoy_str)
            if m_hoy.any():
                df_dia = df_dia[m_hoy]

        monto_dia = _num(df_dia[col_monto]) if col_monto else pd.Series(0.0, index=df_dia.index)
        if col_jornada:
            j_s = df_dia[col_jornada].astype(str).str.upper()
            venta_am = float(monto_dia[j_s.str.contains("AM")].sum())
            venta_pm = float(monto_dia[j_s.str.contains("PM")].sum())

    venta_total_dia = venta_am + venta_pm
    valor_inv_total = valor_bodega + valor_estanteria

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Venta Hoy — Jornada AM", f"${venta_am:,.0f}")
    k2.metric("Venta Hoy — Jornada PM", f"${venta_pm:,.0f}")
    k3.metric("Valor Venta Inv. Bodega", f"${valor_bodega:,.0f}", f"{und_bodega:,.0f} und")
    k4.metric("Valor Venta Inv. Estantería", f"${valor_estanteria:,.0f}", f"{und_estanteria:,.0f} und")

    st.markdown("---")
    col_izq, col_der = st.columns([1, 1])

    with col_izq:
        st.markdown("### Venta Diaria por Jornada")
        df_jornadas = pd.DataFrame({
            "Jornada": ["Jornada AM", "Jornada PM", "Total Día"],
            "Venta ($)": [venta_am, venta_pm, venta_total_dia],
        })
        st.dataframe(df_jornadas, use_container_width=True, hide_index=True)

        st.markdown("### Valor de Venta en Inventario")
        df_inv_res = pd.DataFrame({
            "Zona": ["Bodega", "Estantería / Principal", "Total Inventario"],
            "Unidades": [und_bodega, und_estanteria, und_bodega + und_estanteria],
            "Valor Venta ($)": [valor_bodega, valor_estanteria, valor_inv_total],
        })
        st.dataframe(df_inv_res, use_container_width=True, hide_index=True)

    with col_der:
        st.markdown("### Resumen por Estación Operativa")
        estaciones_resumen = [
            {"Estación": "Facturación y Ruta", "Estado": "Operativa", "Detalle": "Emisión de facturas y asignación de despachos/domiciliarios"},
            {"Estación": "Preparación de Pedidos", "Estado": "Operativa", "Detalle": "Alistamiento y picking de órdenes"},
            {"Estación": "Verificación, Empaque y Foto", "Estado": "Operativa", "Detalle": "Control de calidad, empaque y soporte fotográfico"},
            {"Estación": "Recepción, Devoluciones y Cierre", "Estado": "Operativa", "Detalle": "Gestión de devoluciones, novedades y cierre de turno"},
            {"Estación": "Ruta Domiciliarios", "Estado": "Operativa", "Detalle": "Seguimiento de entregas y novedades en ruta"},
        ]
        st.dataframe(pd.DataFrame(estaciones_resumen), use_container_width=True, hide_index=True)
