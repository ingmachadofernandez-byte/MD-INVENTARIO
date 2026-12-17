import sqlite3
from datetime import date
from pathlib import Path
import altair as alt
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


def _normalizar_estado_pedido(val) -> str:
    est = " ".join(str(val or "").strip().upper().split())
    if not est or est in ("NAN", "NONE", "NULL", "NAT"):
        return "SIN_ESTADO"
    reemplazos = {
        "ENTREGADA": "ENTREGADO",
        "DEVUELTA": "DEVUELTO",
        "FACTURADA": "FACTURADO",
        "EN RUTA": "EN_RUTA",
    }
    return reemplazos.get(est, est)


def cargar_pedidos_unificados_supervisor() -> pd.DataFrame:
    """
    Combina `pedidos` de SQLite local y la hoja `Facturas` de Google Sheets
    sin duplicar por `numero_factura`, normalizando estados, fechas, montos y jornada.
    """
    cols_std = [
        "numero_factura", "cliente", "domiciliario", "estado", "metodo_pago",
        "valor_total", "valor_abonado", "saldo_pendiente",
        "total_unidades", "fecha_creacion", "fecha_despacho",
        "fecha_entrega", "jornada",
    ]
    df_sql = pd.DataFrame()
    db_main = Path("data/nextura_control.db")
    if db_main.exists():
        try:
            conn = sqlite3.connect(db_main)
            df_sql = pd.read_sql_query("SELECT * FROM pedidos", conn)
            conn.close()
        except Exception:
            df_sql = pd.DataFrame()

    df_sh_norm = pd.DataFrame()
    try:
        sh, err = sheets_sync.get_spreadsheet_client()
        if sh and not err:
            recs = sh.worksheet("Facturas").get_all_records()
            if recs:
                df_sh = pd.DataFrame(recs)
                col_fac = next((c for c in df_sh.columns if str(c).strip().lower() in ("factura", "numero_factura")), None)
                col_cli = next((c for c in df_sh.columns if str(c).strip().lower() == "cliente"), None)
                col_dom = next((c for c in df_sh.columns if str(c).strip().lower() == "domiciliario"), None)
                col_est = next((c for c in df_sh.columns if str(c).strip().lower() in ("estado", "estado_pedido")), None)
                col_mp = next((c for c in df_sh.columns if str(c).strip().lower() in ("medio pago", "metodo_pago", "medio_pago")), None)
                col_val = next((c for c in df_sh.columns if str(c).strip().lower() in ("valor", "valor_total", "total")), None)
                col_und = next((c for c in df_sh.columns if str(c).strip().lower() in ("unidades", "total_unidades")), None)
                col_fec = next((c for c in df_sh.columns if str(c).strip().lower() in ("fecha", "fecha_creacion")), None)
                col_ent = next((c for c in df_sh.columns if str(c).strip().lower() in ("fecha entrega", "fecha_entrega")), None)
                col_jor = next((c for c in df_sh.columns if str(c).strip().lower() == "jornada"), None)
                col_abo = next((c for c in df_sh.columns if str(c).strip().lower() in ("valor abonado", "valor_abonado")), None)
                col_sal = next((c for c in df_sh.columns if str(c).strip().lower() in ("saldo pendiente", "saldo_pendiente")), None)

                df_sh_norm = pd.DataFrame({
                    "numero_factura": df_sh[col_fac] if col_fac else "",
                    "cliente": df_sh[col_cli] if col_cli else "",
                    "domiciliario": df_sh[col_dom] if col_dom else "",
                    "estado": df_sh[col_est] if col_est else "FACTURADO",
                    "metodo_pago": df_sh[col_mp] if col_mp else "EFECTIVO",
                    "valor_total": _num(df_sh[col_val]) if col_val else 0.0,
                    "valor_abonado": _num(df_sh[col_abo]) if col_abo else 0.0,
                    "saldo_pendiente": _num(df_sh[col_sal]) if col_sal else 0.0,
                    "total_unidades": pd.to_numeric(df_sh[col_und], errors="coerce").fillna(0).astype(int) if col_und else 0,
                    "fecha_creacion": df_sh[col_fec] if col_fec else "",
                    "fecha_despacho": "",
                    "fecha_entrega": df_sh[col_ent] if col_ent else "",
                    "jornada": df_sh[col_jor] if col_jor else "AM",
                })
    except Exception:
        df_sh_norm = pd.DataFrame()

    frames = []
    for df_part in (df_sql, df_sh_norm):
        if df_part is not None and not df_part.empty:
            tmp = df_part.copy()
            for c in cols_std:
                if c not in tmp.columns:
                    tmp[c] = "" if c not in ("valor_total", "valor_abonado", "saldo_pendiente", "total_unidades") else 0
            tmp["numero_factura"] = tmp["numero_factura"].astype(str).str.strip().str.upper()
            tmp = tmp[tmp["numero_factura"] != ""]
            tmp["estado"] = tmp["estado"].apply(_normalizar_estado_pedido)
            tmp["valor_total"] = _num(tmp["valor_total"])
            tmp["valor_abonado"] = _num(tmp["valor_abonado"])
            tmp["saldo_pendiente"] = _num(tmp["saldo_pendiente"])
            tmp["jornada"] = tmp["jornada"].apply(_normalizar_jornada_limpia)
            frames.append(tmp[cols_std])

    if not frames:
        return pd.DataFrame(columns=cols_std)

    df_all = pd.concat(frames, ignore_index=True)
    # SQLite va primero; drop_duplicates conserva la versión local más reciente y agrega las de Sheets faltantes
    df_all = df_all.drop_duplicates(subset=["numero_factura"], keep="first").reset_index(drop=True)
    return df_all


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

    df_ped_unif = cargar_pedidos_unificados_supervisor()
    if not df_ped_unif.empty:
        df_ped_unif = df_ped_unif.copy()
        df_ped_unif["_origen_tabla"] = "pedidos"
        dfs.append(df_ped_unif)

    db_main = Path("data/nextura_control.db")
    if db_main.exists():
        try:
            conn = sqlite3.connect(db_main)
            cur = conn.cursor()
            for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if t not in ("usuarios", "sqlite_sequence", "pedidos"):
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


def _normalizar_ubicacion_oficial(val) -> str:
    if val is None:
        return "Sin ubicación"
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "nat"):
        return "Sin ubicación"
    up = " ".join(s.upper().replace("_", " ").replace("-", " ").split())
    mapa = {
        "EST 1": "EST-1",
        "EST1": "EST-1",
        "ESTANTERIA 1": "EST-1",
        "EST 2": "EST 2",
        "EST2": "EST 2",
        "EST-2": "EST 2",
        "ESTANTERIA 2": "EST 2",
        "EST 3": "EST-3",
        "EST3": "EST-3",
        "EST 3 ": "EST-3",
        "ESTANTERIA 3": "EST-3",
        "EST 4": "EST 4",
        "EST4": "EST 4",
        "EST-4": "EST 4",
        "ESTANTERIA 4": "EST 4",
        "BOD 1": "BOD 1",
        "BOD1": "BOD 1",
        "BOD-1": "BOD 1",
        "BODEGA 1": "BOD 1",
        "BOD 2": "BOD 2",
        "BOD2": "BOD 2",
        "BOD-2": "BOD 2",
        "BODEGA 2": "BOD 2",
        "CASA DULFAI": "CASA DULFAI",
        "CASADULFAI": "CASA DULFAI",
        "CASA-DULFAI": "CASA DULFAI",
    }
    return mapa.get(up, s)


def _normalizar_ubicacion_autorizada(val):
    UBICACIONES_AUTORIZADAS = ["EST-1", "EST 2", "EST-3", "EST 4", "BOD 1", "BOD 2", "CASA DULFAI"]
    if val is None:
        return None
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "null", "nat"):
        return None
    up = " ".join(s.upper().replace("_", " ").replace("-", " ").split())
    mapa = {
        "EST 1": "EST-1",
        "EST1": "EST-1",
        "ESTANTERIA 1": "EST-1",
        "EST 2": "EST 2",
        "EST2": "EST 2",
        "EST-2": "EST 2",
        "ESTANTERIA 2": "EST 2",
        "EST 3": "EST-3",
        "EST3": "EST-3",
        "ESTANTERIA 3": "EST-3",
        "EST 4": "EST 4",
        "EST4": "EST 4",
        "EST-4": "EST 4",
        "ESTANTERIA 4": "EST 4",
        "BOD 1": "BOD 1",
        "BOD1": "BOD 1",
        "BOD-1": "BOD 1",
        "BODEGA 1": "BOD 1",
        "BOD 2": "BOD 2",
        "BOD2": "BOD 2",
        "BOD-2": "BOD 2",
        "BODEGA 2": "BOD 2",
        "CASA DULFAI": "CASA DULFAI",
        "CASADULFAI": "CASA DULFAI",
        "CASA-DULFAI": "CASA DULFAI",
    }
    canon = mapa.get(up, s.upper() if s.upper() in UBICACIONES_AUTORIZADAS else None)
    return canon if canon in UBICACIONES_AUTORIZADAS else None


def _normalizar_jornada_limpia(val) -> str:
    if val is None:
        return "Sin jornada"
    s = str(val).strip().upper()
    if not s or s in ("NAN", "NONE", "NULL", "NAT"):
        return "Sin jornada"
    if "AM" in s:
        return "AM"
    if "PM" in s:
        return "PM"
    return s


def _tabla_ejecutiva_html(df: pd.DataFrame, cols: list[str], fmt_map: dict[str, str], total_row=None) -> str:
    ths = "".join(
        f"<th style='padding:8px 10px;text-align:{'left' if i == 0 else 'right'};font-weight:600;font-size:0.78rem;letter-spacing:0.02em;'>{c}</th>"
        for i, c in enumerate(cols)
    )
    trs = []
    for r_idx, (_, row) in enumerate(df.iterrows()):
        bg = "#FFFFFF" if r_idx % 2 == 0 else "#F8FAFC"
        tds = []
        for c_idx, c in enumerate(cols):
            val = row[c]
            mode = fmt_map.get(c, "text")
            if mode == "money":
                txt = f"${float(pd.to_numeric(val, errors='coerce') or 0.0):,.0f}"
                align = "right"
            elif mode == "int":
                txt = f"{int(round(float(pd.to_numeric(val, errors='coerce') or 0.0))):,}"
                align = "right"
            else:
                txt = str(val)
                align = "left" if c_idx == 0 else "right"
            tds.append(
                f"<td style='padding:7px 10px;text-align:{align};font-size:0.82rem;color:#0B1C2D;border-bottom:1px solid #E2E8F0;'>{txt}</td>"
            )
        trs.append(f"<tr style='background:{bg};'>{''.join(tds)}</tr>")

    if total_row is not None:
        t_tds = []
        for c_idx, c in enumerate(cols):
            val = total_row.get(c, "")
            mode = fmt_map.get(c, "text")
            if mode == "money":
                txt = f"${float(pd.to_numeric(val, errors='coerce') or 0.0):,.0f}"
                align = "right"
            elif mode == "int":
                txt = f"{int(round(float(pd.to_numeric(val, errors='coerce') or 0.0))):,}"
                align = "right"
            else:
                txt = str(val)
                align = "left" if c_idx == 0 else "right"
            t_tds.append(
                f"<td style='padding:8px 10px;text-align:{align};font-size:0.82rem;font-weight:700;color:#09293E;background:#EEF2F6;border-top:1.5px solid #CBD5E1;'>{txt}</td>"
            )
        trs.append(f"<tr>{''.join(t_tds)}</tr>")

    return (
        "<div style='border:1px solid #E2E8F0;border-radius:10px;overflow-x:auto;margin-top:8px;margin-bottom:8px;background:#FFFFFF;'>"
        "<table style='width:100%;border-collapse:collapse;font-family:inherit;white-space:nowrap;'>"
        f"<thead><tr style='background:#09293E;color:#FFFFFF;'>{ths}</tr></thead>"
        f"<tbody>{''.join(trs)}</tbody>"
        "</table></div>"
    )


def render_tablero_supervisor():
    UBICACIONES_AUTORIZADAS = ["EST-1", "EST 2", "EST-3", "EST 4", "BOD 1", "BOD 2", "CASA DULFAI"]
    ESTANTERIAS_AUTORIZADAS = {"EST-1", "EST 2", "EST-3", "EST 4"}

    st.markdown(
        """
        <style>
        .nx-sup-kpi {
            background: #F8FAFC;
            border: 1px solid #E2E8F0;
            border-top: 3px solid #09293E;
            border-radius: 8px;
            padding: 10px 12px;
        }
        .nx-sup-kpi.blue {
            border-top-color: #1F6AFF;
        }
        .nx-sup-kpi.mint {
            border-top-color: #2FD1A2;
        }
        .nx-sup-lbl {
            font-size: 0.76rem;
            color: #475569;
            font-weight: 600;
        }
        .nx-sup-val {
            font-size: 1.42rem;
            font-weight: 700;
            color: #0B1C2D;
            line-height: 1.15;
            margin-top: 2px;
        }
        .nx-sup-sub {
            font-size: 0.73rem;
            color: #64748B;
            margin-top: 3px;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    st.markdown("## Resumen Gerencial de Operación y Control")
    st.caption("Consolidado ejecutivo: ubicaciones autorizadas, comportamiento por jornada (AM / PM) y control.")

    df_inv = _cargar_inventario_df()
    df_mov = _cargar_movimientos_df()

    col_ubic_inv = (
        next((c for c in df_inv.columns if any(k in c.lower() for k in ("ubic", "bodega", "zona", "area", "estacion"))), None)
        if not df_inv.empty
        else None
    )

    df_inv_auth = pd.DataFrame()
    if not df_inv.empty and col_ubic_inv:
        tmp_inv = df_inv.copy()
        tmp_inv["_ubic_aut"] = tmp_inv[col_ubic_inv].apply(_normalizar_ubicacion_autorizada)
        df_inv_auth = tmp_inv[tmp_inv["_ubic_aut"].notna()].copy()

    # Filtros compactos: solo ubicaciones autorizadas
    f1, f2, f3 = st.columns([1.1, 1.5, 1.2])
    with f1:
        jornada_sel = st.selectbox("Jornada", ["Todas", "AM", "PM"], index=0, key="sup_ger_jornada_v3")

    opciones_filtro_ubic = ["Todas"] + UBICACIONES_AUTORIZADAS
    with f2:
        ubic_sel = st.selectbox("Ubicación / Estación", opciones_filtro_ubic, index=0, key="sup_ger_ubic_v3")
    with f3:
        domis_opts_tab = ["Todos"] + sheets_sync.obtener_domiciliarios_activos_sheets()
        domi_sel_tab = st.selectbox("Domiciliario", domis_opts_tab, index=0, key="sup_ger_domi_v3")

    df_inv_f = df_inv_auth.copy()
    if not df_inv_f.empty and ubic_sel != "Todas":
        df_inv_f = df_inv_f[df_inv_f["_ubic_aut"] == ubic_sel]

    df_mov_f = df_mov.copy()
    col_jornada = (
        next((c for c in df_mov_f.columns if "jornada" in c.lower() or "turno" in c.lower()), None)
        if not df_mov_f.empty
        else None
    )
    if not df_mov_f.empty:
        if col_jornada:
            df_mov_f["_jornada_norm"] = df_mov_f[col_jornada].apply(_normalizar_jornada_limpia)
        else:
            df_mov_f["_jornada_norm"] = "Sin jornada"
        if jornada_sel != "Todas":
            df_mov_f = df_mov_f[df_mov_f["_jornada_norm"] == jornada_sel]

    # Cálculo de inventario solo sobre ubicaciones autorizadas
    valor_estanteria = 0.0
    valor_bodega_ext = 0.0
    und_estanteria = 0.0
    und_bodega_ext = 0.0
    df_inv_resumen = pd.DataFrame()

    if not df_inv_f.empty:
        col_cant = next((c for c in df_inv_f.columns if any(k in c.lower() for k in ("cant", "stock", "und", "exist"))), None)
        col_val = next((c for c in df_inv_f.columns if any(k in c.lower() for k in ("venta", "precio", "valor", "total"))), None)

        cant_s = _num(df_inv_f[col_cant]) if col_cant else pd.Series(1.0, index=df_inv_f.index)
        if col_val:
            val_s = _num(df_inv_f[col_val])
            if "unit" in col_val.lower() or "precio" in col_val.lower():
                monto_s = cant_s * val_s
            else:
                monto_s = val_s
        else:
            monto_s = cant_s

        mask_est = df_inv_f["_ubic_aut"].isin(ESTANTERIAS_AUTORIZADAS)
        valor_estanteria = float(monto_s[mask_est].sum())
        valor_bodega_ext = float(monto_s[~mask_est].sum())
        und_estanteria = float(cant_s[mask_est].sum())
        und_bodega_ext = float(cant_s[~mask_est].sum())

        temp_df = pd.DataFrame({
            "Ubicacion": df_inv_f["_ubic_aut"],
            "Unidades": cant_s,
            "Valor": monto_s,
        })
        df_inv_resumen = temp_df.groupby("Ubicacion", as_index=False)[["Unidades", "Valor"]].sum()

    valor_total_inv = valor_estanteria + valor_bodega_ext
    und_total_inv = und_estanteria + und_bodega_ext
    part_estanteria = (valor_estanteria / valor_total_inv * 100.0) if valor_total_inv > 0 else 0.0
    part_bodega = (valor_bodega_ext / valor_total_inv * 100.0) if valor_total_inv > 0 else 0.0

    # Cálculo de movimientos / jornadas
    total_mov_monto = 0.0
    total_mov_ops = len(df_mov_f) if not df_mov_f.empty else 0
    df_jornada_res = pd.DataFrame({
        "Jornada": ["AM", "PM"],
        "Operaciones": [0, 0],
        "Monto": [0.0, 0.0],
    })
    sin_jornada_ops = 0

    if not df_mov_f.empty:
        col_monto_mov = next(
            (c for c in df_mov_f.columns if any(k in c.lower() for k in ("total", "monto", "venta", "valor", "subtotal", "importe"))),
            None,
        )
        monto_mov_s = _num(df_mov_f[col_monto_mov]) if col_monto_mov else pd.Series(0.0, index=df_mov_f.index)
        total_mov_monto = float(monto_mov_s.sum())

        j_temp = pd.DataFrame({
            "Jornada": df_mov_f["_jornada_norm"],
            "Monto": monto_mov_s,
            "Operaciones": 1,
        })
        sin_jornada_ops = int(j_temp[j_temp["Jornada"] == "Sin jornada"]["Operaciones"].sum())
        j_grp = j_temp[j_temp["Jornada"].isin(["AM", "PM"])].groupby("Jornada", as_index=False).agg(
            Operaciones=("Operaciones", "sum"),
            Monto=("Monto", "sum"),
        )
        for _, r in j_grp.iterrows():
            df_jornada_res.loc[df_jornada_res["Jornada"] == r["Jornada"], "Operaciones"] = int(r["Operaciones"])
            df_jornada_res.loc[df_jornada_res["Jornada"] == r["Jornada"], "Monto"] = float(r["Monto"])

    # Tabla y gráfico estrictamente con ubicaciones autorizadas
    ubic_base = pd.DataFrame({
        "Ubicacion": UBICACIONES_AUTORIZADAS,
        "Unidades": [0.0] * len(UBICACIONES_AUTORIZADAS),
        "Valor": [0.0] * len(UBICACIONES_AUTORIZADAS),
    })
    if not df_inv_resumen.empty:
        mapa_u = dict(zip(df_inv_resumen["Ubicacion"], df_inv_resumen["Unidades"]))
        mapa_v = dict(zip(df_inv_resumen["Ubicacion"], df_inv_resumen["Valor"]))
        for idx_u, row_u in ubic_base.iterrows():
            u_nom = row_u["Ubicacion"]
            ubic_base.at[idx_u, "Unidades"] = float(mapa_u.get(u_nom, 0.0))
            ubic_base.at[idx_u, "Valor"] = float(mapa_v.get(u_nom, 0.0))

    if ubic_sel != "Todas":
        ubic_mostrar = ubic_base[ubic_base["Ubicacion"] == ubic_sel].copy()
    else:
        ubic_mostrar = ubic_base.copy()

    with f3:
        st.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        st.download_button(
            label="Exportar Resumen CSV",
            data=ubic_mostrar.to_csv(index=False).encode("utf-8"),
            file_name="resumen_gerencial_nextura.csv",
            mime="text/csv",
            key="sup_ger_export_csv_v3",
            use_container_width=True,
        )

    # 4 KPIs ejecutivos
    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.markdown(
            f'<div class="nx-sup-kpi"><div class="nx-sup-lbl">Valor en Inventario</div>'
            f'<div class="nx-sup-val">${valor_total_inv:,.0f}</div>'
            f'<div class="nx-sup-sub">{und_total_inv:,.0f} und en ubic. autorizadas</div></div>',
            unsafe_allow_html=True,
        )
    with k2:
        st.markdown(
            f'<div class="nx-sup-kpi blue"><div class="nx-sup-lbl">Estantería vs. Bodega/Ext.</div>'
            f'<div class="nx-sup-val">${valor_estanteria:,.0f}</div>'
            f'<div class="nx-sup-sub">BOD 1/2 · Casa Dulfai: ${valor_bodega_ext:,.0f}</div></div>',
            unsafe_allow_html=True,
        )
    with k3:
        nota_mov = f"{total_mov_ops} registros" + (f" ({sin_jornada_ops} sin jornada)" if sin_jornada_ops > 0 else "")
        st.markdown(
            f'<div class="nx-sup-kpi mint"><div class="nx-sup-lbl">Volumen Movimientos</div>'
            f'<div class="nx-sup-val">${total_mov_monto:,.0f}</div>'
            f'<div class="nx-sup-sub">{nota_mov}</div></div>',
            unsafe_allow_html=True,
        )
    with k4:
        st.markdown(
            f'<div class="nx-sup-kpi"><div class="nx-sup-lbl">Participación Estantería</div>'
            f'<div class="nx-sup-val">{part_estanteria:.1f}%</div>'
            f'<div class="nx-sup-sub">Bodega / Externo: {part_bodega:.1f}%</div></div>',
            unsafe_allow_html=True,
        )

    st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)

    # Dos columnas analíticas con gráficos horizontales y tablas ejecutivas estilizadas
    g1, g2 = st.columns(2)

    with g1:
        st.markdown("#### Comportamiento por Jornada (AM / PM)")
        max_j = max(float(df_jornada_res["Operaciones"].max()), float(df_jornada_res["Monto"].max()), 1.0)
        chart_j = (
            alt.Chart(df_jornada_res)
            .mark_bar(cornerRadiusEnd=4, color="#1F6AFF", height=22)
            .encode(
                y=alt.Y("Jornada:N", sort=None, title=None, axis=alt.Axis(labelAngle=0)),
                x=alt.X("Operaciones:Q", title="Operaciones", scale=alt.Scale(domain=[0, max_j * 1.15])),
                tooltip=["Jornada:N", "Operaciones:Q", alt.Tooltip("Monto:Q", format=",.0f")],
            )
            .properties(height=115)
            .configure_view(strokeWidth=0)
        )
        st.altair_chart(chart_j, use_container_width=True)

        total_j_row = {
            "Jornada": "Total AM / PM",
            "Operaciones": int(df_jornada_res["Operaciones"].sum()),
            "Monto": float(df_jornada_res["Monto"].sum()),
        }
        st.markdown(
            _tabla_ejecutiva_html(
                df_jornada_res,
                ["Jornada", "Operaciones", "Monto"],
                {"Jornada": "text", "Operaciones": "int", "Monto": "money"},
                total_row=total_j_row,
            ),
            unsafe_allow_html=True,
        )

    with g2:
        st.markdown("#### Distribución por Ubicación Autorizada")
        ubic_plot = ubic_mostrar.sort_values("Unidades", ascending=False)
        max_u = max(float(ubic_plot["Unidades"].max()), 1.0)
        chart_u = (
            alt.Chart(ubic_plot)
            .mark_bar(cornerRadiusEnd=4, color="#09293E", height=16)
            .encode(
                y=alt.Y("Ubicacion:N", sort="-x", title=None, axis=alt.Axis(labelAngle=0)),
                x=alt.X("Unidades:Q", title="Unidades", scale=alt.Scale(domain=[0, max_u * 1.15])),
                tooltip=["Ubicacion:N", "Unidades:Q", alt.Tooltip("Valor:Q", format=",.0f")],
            )
            .properties(height=180)
            .configure_view(strokeWidth=0)
        )
        st.altair_chart(chart_u, use_container_width=True)

        ubic_tbl_df = ubic_plot.rename(columns={"Ubicacion": "Ubicación"})
        total_u_row = {
            "Ubicación": "Total Autorizadas",
            "Unidades": float(ubic_tbl_df["Unidades"].sum()),
            "Valor": float(ubic_tbl_df["Valor"].sum()),
        }
        st.markdown(
            _tabla_ejecutiva_html(
                ubic_tbl_df,
                ["Ubicación", "Unidades", "Valor"],
                {"Ubicación": "text", "Unidades": "int", "Valor": "money"},
                total_row=total_u_row,
            ),
            unsafe_allow_html=True,
        )

    if "_render_analitica_financiera_supervisor" in globals():
        _render_analitica_financiera_supervisor(df_mov_f, jornada_sel)

    _render_estados_operativos_supervisor(jornada_sel)
    _render_analitica_domiciliarios_supervisor(jornada_sel, domi_filtro=domi_sel_tab)
    _render_seguimiento_vivo_domiciliarios_supervisor(jornada_sel, domi_filtro=domi_sel_tab)

    tab_est, tab_mov, tab_alertas = st.tabs(["Estaciones Operativas", "Detalle de Movimientos", "Control y Excepciones"])

    with tab_est:
        estaciones_df = pd.DataFrame([
            {"Ubicación / Módulo": "EST-1 · EST 2 · EST-3 · EST 4", "Tipo": "Estantería Autorizada", "Estado": "Operativa"},
            {"Ubicación / Módulo": "BOD 1 · BOD 2", "Tipo": "Bodega Autorizada", "Estado": "Operativa"},
            {"Ubicación / Módulo": "CASA DULFAI", "Tipo": "Ubicación Autorizada", "Estado": "Operativa"},
            {"Ubicación / Módulo": "Facturación y Ruta", "Tipo": "Operación", "Estado": "Operativa"},
        ])
        st.markdown(
            _tabla_ejecutiva_html(
                estaciones_df,
                ["Ubicación / Módulo", "Tipo", "Estado"],
                {"Ubicación / Módulo": "text", "Tipo": "text", "Estado": "text"},
            ),
            unsafe_allow_html=True,
        )

    with tab_mov:
        if not df_mov_f.empty:
            st.dataframe(df_mov_f.tail(15), use_container_width=True, hide_index=True)
        else:
            st.caption("Sin movimientos registrados en el filtro actual.")

    with tab_alertas:
        alertas = []
        if sin_jornada_ops > 0:
            alertas.append(f"Hay {sin_jornada_ops} registros de movimiento sin jornada (AM/PM) asignada.")
        if not ubic_mostrar.empty:
            sin_stock = ubic_mostrar[ubic_mostrar["Unidades"] <= 0]["Ubicacion"].tolist()
            if sin_stock:
                alertas.append(f"Ubicaciones autorizadas en 0 unidades en el filtro actual: {', '.join(sin_stock)}.")
        if not alertas:
            st.success("Operación estable: sin novedades críticas en el filtro seleccionado.")
        else:
            for a in alertas:
                st.warning(a)


def _fmt_duracion_prom(segundos: float) -> str:
    if segundos <= 0:
        return "—"
    total_s = int(round(segundos))
    horas, resto = divmod(total_s, 3600)
    minutos, segs = divmod(resto, 60)
    if horas > 0:
        return f"{horas}h {minutos:02d}m"
    if minutos > 0:
        return f"{minutos}m {segs:02d}s"
    return f"{segs}s"


def _normalizar_domi_sup(val, usuarios_map: dict | None = None) -> str:
    clean = " ".join(str(val or "").strip().upper().split())
    if not clean:
        return "Sin asignar"
    mapa = {
        "DOMICILIARIO 1": "Fernando",
        "DOMICILIARIO1": "Fernando",
        "DOMI 1": "Fernando",
        "DOMI_FERNANDO": "Fernando",
        "FERNANDO": "Fernando",
        "DOMICILIARIO 2": "Jonnier",
        "DOMICILIARIO2": "Jonnier",
        "DOMI 2": "Jonnier",
        "DOMI_JONNIER": "Jonnier",
        "JANNIER": "Jonnier",
        "JONNIER": "Jonnier",
        "DOMICILIARIO 3": "Domicilio 3",
        "DOMICILIARIO3": "Domicilio 3",
        "DOMI 3": "Domicilio 3",
        "DOMI_3": "Domicilio 3",
        "DOMICILIO 3": "Domicilio 3",
        "DAVID": "Domicilio 3",
    }
    if usuarios_map:
        mapa.update(usuarios_map)
    if clean in mapa:
        return mapa[clean]
    return " ".join(str(val or "").strip().split())


def _construir_mapa_domis_usuarios() -> dict:
    """Construye mapa UPPER(usuario/nombre) -> nombre_completo para domiciliarios en Usuarios."""
    mapa = {}
    try:
        for u in sheets_sync.leer_usuarios_sheets():
            if str(u.get("estacion", "")).strip().lower() == "domiciliario":
                nom = str(u.get("nombre_completo") or u.get("usuario") or "").strip()
                usr = str(u.get("usuario") or "").strip()
                if nom:
                    mapa[" ".join(nom.upper().split())] = nom
                    if usr:
                        mapa[" ".join(usr.upper().split())] = nom
    except Exception:
        pass
    return mapa


def _render_estados_operativos_supervisor(jornada_sel: str = "Todas") -> None:
    """Resumen de Pedidos por Estado Operativo usando SQLite + respaldo Google Sheets Facturas."""
    st.markdown("#### Pedidos por Estado Operativo")
    df_ped = cargar_pedidos_unificados_supervisor()
    if not df_ped.empty and jornada_sel in ("AM", "PM"):
        df_ped = df_ped[df_ped["jornada"] == jornada_sel]

    estados_base = ["FACTURADO", "EN_RUTA", "ENTREGADO", "DEVUELTO"]
    if df_ped.empty:
        df_est = pd.DataFrame({
            "Estado": estados_base,
            "Pedidos": [0, 0, 0, 0],
            "Monto": [0.0, 0.0, 0.0, 0.0],
        })
    else:
        grp = (
            df_ped.groupby("estado", as_index=False)
            .agg(Pedidos=("numero_factura", "count"), Monto=("valor_total", "sum"))
            .rename(columns={"estado": "Estado"})
        )
        filas_est = []
        vistos = set()
        for eb in estados_base:
            sub = grp[grp["Estado"] == eb]
            filas_est.append({
                "Estado": eb,
                "Pedidos": int(sub["Pedidos"].sum()) if not sub.empty else 0,
                "Monto": float(sub["Monto"].sum()) if not sub.empty else 0.0,
            })
            vistos.add(eb)
        for _, r in grp.iterrows():
            if r["Estado"] not in vistos:
                filas_est.append({
                    "Estado": r["Estado"],
                    "Pedidos": int(r["Pedidos"]),
                    "Monto": float(r["Monto"]),
                })
        df_est = pd.DataFrame(filas_est)

    total_est_row = {
        "Estado": "Total Pedidos",
        "Pedidos": int(df_est["Pedidos"].sum()),
        "Monto": float(df_est["Monto"].sum()),
    }
    st.markdown(
        _tabla_ejecutiva_html(
            df_est,
            ["Estado", "Pedidos", "Monto"],
            {"Estado": "text", "Pedidos": "int", "Monto": "money"},
            total_row=total_est_row,
        ),
        unsafe_allow_html=True,
    )


def _render_analitica_domiciliarios_supervisor(
    jornada_sel: str = "Todas",
    domi_filtro: str = "Todos",
    mostrar_tarjetas: bool = False,
) -> None:
    """Analítica ejecutiva por domiciliario real (Fernando, Jonnier, Domicilio 3, etc.) y consolidado general."""
    st.markdown("#### Desempeño y Recaudo por Domiciliario")
    usuarios_map = _construir_mapa_domis_usuarios()
    perfiles_base = sheets_sync.obtener_domiciliarios_activos_sheets()

    df_ped = cargar_pedidos_unificados_supervisor()

    if not df_ped.empty and jornada_sel in ("AM", "PM") and "jornada" in df_ped.columns:
        df_ped = df_ped[df_ped["jornada"].apply(_normalizar_jornada_limpia) == jornada_sel]

    # Mapear responsable real desde Bitacora_Movimientos para entregas/novedades
    resp_por_fac = {}
    try:
        for b in sheets_sync.leer_bitacora_movimientos_sheets():
            acc = str(b.get("accion") or "").strip().upper()
            if acc in ("ENTREGA_PEDIDO", "DEVOLUCION_NOVEDAD_RUTA", "CARGA_BOLSA_RUTA", "NOVEDAD_RUTA"):
                fac_b = str(b.get("factura") or "").strip().upper()
                resp_raw = str(b.get("nombre_responsable") or b.get("usuario") or "").strip()
                if fac_b and resp_raw:
                    norm_b = _normalizar_domi_sup(resp_raw, usuarios_map)
                    if norm_b != "Sin asignar":
                        resp_por_fac[fac_b] = norm_b
    except Exception:
        pass

    if not df_ped.empty:
        df_ped = df_ped.copy()
        domi_col = df_ped.get("domiciliario", pd.Series("", index=df_ped.index)).apply(
            lambda v: _normalizar_domi_sup(v, usuarios_map)
        )
        fac_col = df_ped.get("numero_factura", pd.Series("", index=df_ped.index)).astype(str).str.strip().str.upper()
        df_ped["_domi_std"] = [
            resp_por_fac.get(f, d) if resp_por_fac.get(f) else d
            for f, d in zip(fac_col, domi_col)
        ]
        df_ped["_estado_up"] = df_ped.get("estado", pd.Series("", index=df_ped.index)).apply(_normalizar_estado_pedido)
        df_ped["_mp_up"] = df_ped.get("metodo_pago", pd.Series("", index=df_ped.index)).astype(str).str.strip().str.upper()
        df_ped["_val"] = pd.to_numeric(df_ped.get("valor_total", 0.0), errors="coerce").fillna(0.0)
        df_ped["_abono"] = pd.to_numeric(df_ped.get("valor_abonado", 0.0), errors="coerce").fillna(0.0)
        df_ped["_saldo"] = pd.to_numeric(df_ped.get("saldo_pendiente", 0.0), errors="coerce").fillna(0.0)

        col_ini = "fecha_despacho" if "fecha_despacho" in df_ped.columns else "fecha_creacion"
        dt_ini = pd.to_datetime(df_ped.get(col_ini, ""), errors="coerce")
        dt_fin = pd.to_datetime(df_ped.get("fecha_entrega", ""), errors="coerce")
        df_ped["_dur_seg"] = (dt_fin - dt_ini).dt.total_seconds()
    else:
        df_ped = pd.DataFrame(columns=["_domi_std", "_estado_up", "_mp_up", "_val", "_abono", "_saldo", "_dur_seg"])

    # Cargar Compras Externas / Gastos desde Sheets (con respaldo SQLite)
    df_gastos = pd.DataFrame()
    try:
        recs_g = sheets_sync.leer_gastos_domicilios_sheets()
        if recs_g:
            df_gastos = pd.DataFrame(recs_g)
    except Exception:
        df_gastos = pd.DataFrame()

    if df_gastos.empty:
        db_main = Path("data/nextura_control.db")
        if db_main.exists():
            try:
                conn_g = sqlite3.connect(db_main)
                df_gastos = pd.read_sql_query("SELECT * FROM gastos_domicilios", conn_g)
                conn_g.close()
            except Exception:
                df_gastos = pd.DataFrame()

    if not df_gastos.empty:
        df_gastos = df_gastos.copy()
        if jornada_sel in ("AM", "PM") and "jornada" in df_gastos.columns:
            df_gastos = df_gastos[df_gastos["jornada"].apply(_normalizar_jornada_limpia) == jornada_sel]
        col_resp_g = "nombre_responsable" if "nombre_responsable" in df_gastos.columns else "domiciliario"
        df_gastos["_domi_g"] = df_gastos.get(col_resp_g, pd.Series("", index=df_gastos.index)).apply(
            lambda v: _normalizar_domi_sup(v, usuarios_map)
        )
        df_gastos["_val_g"] = pd.to_numeric(df_gastos.get("valor", 0.0), errors="coerce").fillna(0.0)
        df_gastos["_mp_g"] = df_gastos.get("medio_pago", pd.Series("EFECTIVO", index=df_gastos.index)).astype(str).str.strip().str.upper()

    perfiles = list(perfiles_base)
    if not df_ped.empty:
        for d_extra in df_ped["_domi_std"].dropna().unique().tolist():
            if str(d_extra).strip().lower() in ("carlos", "carlos (domiciliario)", "domi_carlos") and d_extra not in perfiles_base:
                continue
            if d_extra not in perfiles and (d_extra != "Sin asignar" or len(df_ped[df_ped["_domi_std"] == "Sin asignar"]) > 0):
                perfiles.append(d_extra)

    if domi_filtro and domi_filtro != "Todos":
        perfiles_vis = [p for p in perfiles if p == domi_filtro]
        if not perfiles_vis:
            perfiles_vis = [domi_filtro]
    else:
        perfiles_vis = perfiles

    filas = []
    durs_global = []
    for perfil in perfiles_vis:
        sub = df_ped[df_ped["_domi_std"] == perfil]
        bolsas = int(len(sub))
        ent_df = sub[sub["_estado_up"] == "ENTREGADO"]
        dev_df = sub[sub["_estado_up"] == "DEVUELTO"]
        entregadas = int(len(ent_df))
        devoluciones = int(len(dev_df))

        durs_valid = sub[sub["_estado_up"].isin(["ENTREGADO", "DEVUELTO"])]["_dur_seg"].dropna()
        durs_valid = durs_valid[durs_valid >= 0]
        t_prom = _fmt_duracion_prom(float(durs_valid.mean())) if not durs_valid.empty else "—"
        if not durs_valid.empty:
            durs_global.extend(durs_valid.tolist())

        efectivo = 0.0
        nequi_tr = 0.0
        ya_pag = 0.0
        dataf = 0.0
        saldo_pend = 0.0
        if not ent_df.empty:
            for _, er in ent_df.iterrows():
                mp_up = str(er.get("_mp_up") or "").upper()
                val_tot = float(er.get("_val") or 0.0)
                ab_val = float(er.get("_abono") or 0.0)
                sal_val = float(er.get("_saldo") or 0.0)
                if "ABONO" in mp_up:
                    rec_m = ab_val if ab_val > 0 else max(0.0, val_tot - sal_val)
                    saldo_pend += sal_val
                    if "NEQUI" in mp_up or "TRANSF" in mp_up:
                        nequi_tr += rec_m
                    elif "DATAFONO" in mp_up or "DATÁFONO" in mp_up:
                        dataf += rec_m
                    else:
                        efectivo += rec_m
                elif "EFECTIVO" in mp_up:
                    efectivo += val_tot
                elif any(k in mp_up for k in ("NEQUI", "TRANSFER", "DAVIPLATA", "BANCOLOMBIA")):
                    nequi_tr += val_tot
                elif "YA PAGADO" in mp_up or "ANTICIPADO" in mp_up:
                    ya_pag += val_tot
                elif "DATAFONO" in mp_up or "DATÁFONO" in mp_up:
                    dataf += val_tot
                else:
                    efectivo += val_tot

        gastos_tot = 0.0
        gastos_efec = 0.0
        if not df_gastos.empty:
            g_sub = df_gastos[df_gastos["_domi_g"] == perfil]
            if not g_sub.empty:
                gastos_tot = float(g_sub["_val_g"].sum())
                gastos_efec = float(g_sub[g_sub["_mp_g"].str.contains("EFECTIVO", na=False)]["_val_g"].sum())

        efec_neto = efectivo - gastos_efec
        tot_rec = efectivo + nequi_tr + ya_pag + dataf

        filas.append({
            "Domiciliario": perfil,
            "Bolsas": bolsas,
            "Entregadas": entregadas,
            "Devoluciones": devoluciones,
            "Efectivo": efectivo,
            "Nequi / Transf.": nequi_tr,
            "Datáfono": dataf,
            "Ya Pagado": ya_pag,
            "Saldo Pendiente": saldo_pend,
            "Compras Externas": gastos_tot,
            "Efectivo Neto": efec_neto,
            "Total Recaudado": tot_rec,
        })

    df_domis_res = pd.DataFrame(filas)
    total_row_domi = {
        "Domiciliario": "Consolidado General",
        "Bolsas": int(df_domis_res["Bolsas"].sum()) if not df_domis_res.empty else 0,
        "Entregadas": int(df_domis_res["Entregadas"].sum()) if not df_domis_res.empty else 0,
        "Devoluciones": int(df_domis_res["Devoluciones"].sum()) if not df_domis_res.empty else 0,
        "Efectivo": float(df_domis_res["Efectivo"].sum()) if not df_domis_res.empty else 0.0,
        "Nequi / Transf.": float(df_domis_res["Nequi / Transf."].sum()) if not df_domis_res.empty else 0.0,
        "Datáfono": float(df_domis_res["Datáfono"].sum()) if not df_domis_res.empty else 0.0,
        "Ya Pagado": float(df_domis_res["Ya Pagado"].sum()) if not df_domis_res.empty else 0.0,
        "Saldo Pendiente": float(df_domis_res["Saldo Pendiente"].sum()) if not df_domis_res.empty else 0.0,
        "Compras Externas": float(df_domis_res["Compras Externas"].sum()) if not df_domis_res.empty else 0.0,
        "Efectivo Neto": float(df_domis_res["Efectivo Neto"].sum()) if not df_domis_res.empty else 0.0,
        "Total Recaudado": float(df_domis_res["Total Recaudado"].sum()) if not df_domis_res.empty else 0.0,
    }

    cols_domi = [
        "Domiciliario", "Bolsas", "Entregadas", "Devoluciones",
        "Efectivo", "Nequi / Transf.", "Datáfono", "Ya Pagado",
        "Saldo Pendiente", "Compras Externas", "Efectivo Neto", "Total Recaudado",
    ]
    fmt_domi = {
        "Domiciliario": "text",
        "Bolsas": "int",
        "Entregadas": "int",
        "Devoluciones": "int",
        "Efectivo": "money",
        "Nequi / Transf.": "money",
        "Datáfono": "money",
        "Ya Pagado": "money",
        "Saldo Pendiente": "money",
        "Compras Externas": "money",
        "Efectivo Neto": "money",
        "Total Recaudado": "money",
    }
    st.markdown(
        _tabla_ejecutiva_html(df_domis_res, cols_domi, fmt_domi, total_row=total_row_domi),
        unsafe_allow_html=True,
    )


def _render_carga_pool_facturas_supervisor() -> None:
    """Permite al supervisor cargar facturas desde Excel o individualmente al pool general (POR_TOMAR)."""
    import re
    from datetime import datetime

    st.markdown("#### Carga General de Facturas al Pool (Sin pre-asignar domiciliario)")
    st.caption("Carga facturas del turno desde Excel o de forma individual en estado POR_TOMAR / DISPONIBLE / FACTURADO para que cada domiciliario tome las físicas que va a entregar.")

    usuario_sup = str(st.session_state.get("usuario_actual") or st.session_state.get("usuario_activo") or "admin_norma").strip()
    resp_sup = str(st.session_state.get("nombre_responsable") or usuario_sup).strip()

    c_p1, c_p2 = st.columns(2)
    with c_p1:
        jor_pool = st.selectbox("Jornada del pool", ["AM", "PM"], index=0, key="sup_pool_jornada")
    with c_p2:
        est_pool = st.selectbox("Estado inicial", ["POR_TOMAR", "DISPONIBLE", "FACTURADO"], index=0, key="sup_pool_estado")

    tab_xl, tab_ind = st.tabs(["Pegar desde Excel (Múltiples)", "Carga Rápida Individual"])

    def _guardar_en_pool(items: list[tuple[str, float]]) -> int:
        ahora_p = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db_main = Path("data/nextura_control.db")
        conn_p = sqlite3.connect(db_main)
        cargadas = 0
        try:
            for fac_p, val_p in items:
                fac_clean = str(fac_p or "").strip().upper()
                if not fac_clean:
                    continue
                ex = conn_p.execute("SELECT estado FROM pedidos WHERE numero_factura = ?", (fac_clean,)).fetchone()
                if ex:
                    if str(ex[0] or "").upper() not in ("ENTREGADO", "EN_RUTA"):
                        if val_p > 0:
                            conn_p.execute(
                                "UPDATE pedidos SET estado = ?, jornada = ?, valor_total = ?, domiciliario = '' WHERE numero_factura = ?",
                                (est_pool, jor_pool, float(val_p), fac_clean),
                            )
                        else:
                            conn_p.execute(
                                "UPDATE pedidos SET estado = ?, jornada = ?, domiciliario = '' WHERE numero_factura = ?",
                                (est_pool, jor_pool, fac_clean),
                            )
                else:
                    conn_p.execute(
                        """INSERT INTO pedidos (
                            numero_factura, cliente, direccion, telefono, estado, oleada,
                            domiciliario, jornada, fecha_creacion, usuario_creacion,
                            total_unidades, valor_total, metodo_pago
                        ) VALUES (?, 'Por asignar', '', '', ?, ?, '', ?, ?, ?, 1, ?, 'Efectivo')""",
                        (fac_clean, est_pool, jor_pool, jor_pool, ahora_p, usuario_sup, float(val_p)),
                    )
                try:
                    sheets_sync.sincronizar_factura_a_sheets(
                        numero_factura=fac_clean,
                        cliente="Por asignar",
                        despacho=jor_pool,
                        domiciliario="",
                        total_unidades=1,
                        valor_total=float(val_p),
                        metodo_pago="Efectivo",
                        estado=est_pool,
                        usuario=usuario_sup,
                        jornada=jor_pool,
                        responsable=resp_sup,
                    )
                    sheets_sync.registrar_bitacora_movimiento(
                        factura=fac_clean,
                        estacion="supervisor",
                        accion="CARGA_POOL_SUPERVISOR",
                        detalle=f"Jornada {jor_pool} | Estado {est_pool} | Valor ${val_p:,.0f}",
                        usuario=usuario_sup,
                        nombre_responsable=resp_sup,
                    )
                except Exception:
                    pass
                cargadas += 1
            conn_p.commit()
        finally:
            conn_p.close()
        try:
            st.cache_data.clear()
        except Exception:
            pass
        return cargadas

    with tab_xl:
        txt_xl = st.text_area(
            "Pega facturas desde Excel (N.° de Factura o Factura + Valor)",
            placeholder="FE 28054\t145000\nFE 28055\t89000\nFE 28056",
            height=110,
            key="sup_pool_excel_txt",
        )
        if st.button("Cargar Lista al Pool", key="sup_btn_pool_xl", type="primary", use_container_width=True):
            lineas = [ln.strip() for ln in (txt_xl or "").splitlines() if ln.strip()]
            items_xl = []
            for ln in lineas:
                partes = re.split(r"[\t,;]+|\s{2,}", ln)
                if len(partes) == 1 and " " in ln:
                    tokens = ln.rsplit(" ", 1)
                    num_cand = re.sub(r"[^\d.]", "", tokens[1])
                    if num_cand and len(num_cand) >= 3:
                        partes = tokens
                fac_x = str(partes[0]).strip().upper()
                val_x = 0.0
                if len(partes) > 1:
                    vc = re.sub(r"[^\d.]", "", str(partes[1]).replace(",", ""))
                    try:
                        val_x = float(vc) if vc else 0.0
                    except Exception:
                        val_x = 0.0
                if fac_x:
                    items_xl.append((fac_x, val_x))
            if not items_xl:
                st.warning("Pega al menos un N.° de Factura.")
            else:
                n_ok = _guardar_en_pool(items_xl)
                st.success(f"{n_ok} factura(s) cargada(s) al pool en estado {est_pool} ({jor_pool}).")
                st.rerun()

    with tab_ind:
        ci1, ci2, ci3 = st.columns([1.5, 1, 1], vertical_alignment="bottom")
        with ci1:
            fac_ind = st.text_input("N.° de Factura *", placeholder="Ej: FE 28054", key="sup_pool_ind_fac")
        with ci2:
            val_ind = st.number_input("Valor ($) opcional", min_value=0.0, step=1000.0, format="%.0f", key="sup_pool_ind_val")
        with ci3:
            if st.button("Agregar Factura", key="sup_btn_pool_ind", type="primary", use_container_width=True):
                if not fac_ind.strip():
                    st.warning("Ingresa el N.° de Factura.")
                else:
                    _guardar_en_pool([(fac_ind.strip().upper(), float(val_ind))])
                    st.success(f"Factura {fac_ind.strip().upper()} agregada al pool ({est_pool}).")
                    st.rerun()


def _render_seguimiento_vivo_domiciliarios_supervisor(
    jornada_sel: str = "Todas",
    domi_filtro: str = "Todos",
) -> None:
    """Seguimiento en vivo de qué lleva cada domiciliario y qué facturas siguen por tomar."""
    st.markdown("#### Seguimiento en Vivo: Qué Lleva Cada Domiciliario y Pool Pendiente")

    usuarios_map = _construir_mapa_domis_usuarios()
    perfiles_domi = sheets_sync.obtener_domiciliarios_activos_sheets()
    df_ped = cargar_pedidos_unificados_supervisor()

    if not df_ped.empty and jornada_sel in ("AM", "PM") and "jornada" in df_ped.columns:
        df_ped = df_ped[df_ped["jornada"].apply(_normalizar_jornada_limpia) == jornada_sel]

    # Cruzar con Bitacora_Movimientos (estacion="domiciliario")
    bitacora = []
    resp_por_fac = {}
    try:
        bitacora = sheets_sync.leer_bitacora_movimientos_sheets()
        for b in bitacora:
            est_b = str(b.get("estacion") or "").strip().lower()
            acc_b = str(b.get("accion") or "").strip().upper()
            if est_b == "domiciliario" or acc_b in ("CARGA_EXCEL_RUTA", "CARGA_BOLSA_RUTA", "ENTREGA_PEDIDO", "DEVOLUCION_NOVEDAD_RUTA", "NOVEDAD_RUTA"):
                fac_b = str(b.get("factura") or "").strip().upper()
                resp_raw = str(b.get("nombre_responsable") or b.get("usuario") or "").strip()
                if fac_b and resp_raw:
                    norm_b = _normalizar_domi_sup(resp_raw, usuarios_map)
                    if norm_b != "Sin asignar":
                        resp_por_fac[fac_b] = norm_b
    except Exception:
        bitacora = []

    if not df_ped.empty:
        df_ped = df_ped.copy()
        domi_col = df_ped.get("domiciliario", pd.Series("", index=df_ped.index)).apply(
            lambda v: _normalizar_domi_sup(v, usuarios_map)
        )
        fac_col = df_ped.get("numero_factura", pd.Series("", index=df_ped.index)).astype(str).str.strip().str.upper()
        df_ped["_domi_vivo"] = [
            resp_por_fac.get(f, d) if resp_por_fac.get(f) else d
            for f, d in zip(fac_col, domi_col)
        ]
        df_ped["_estado_up"] = df_ped.get("estado", pd.Series("", index=df_ped.index)).apply(_normalizar_estado_pedido)
        df_ped["_val"] = pd.to_numeric(df_ped.get("valor_total", 0.0), errors="coerce").fillna(0.0)
        df_ped["_abono"] = pd.to_numeric(df_ped.get("valor_abonado", 0.0), errors="coerce").fillna(0.0)
        df_ped["_saldo"] = pd.to_numeric(df_ped.get("saldo_pendiente", 0.0), errors="coerce").fillna(0.0)
    else:
        df_ped = pd.DataFrame(columns=["numero_factura", "cliente", "_domi_vivo", "_estado_up", "metodo_pago", "_val", "_abono", "_saldo", "jornada"])

    # 1. Facturas pendientes por tomar / sin asignar
    mask_pool = (df_ped["_domi_vivo"] == "Sin asignar") | (df_ped["_estado_up"].isin(["POR_TOMAR", "DISPONIBLE", "FACTURADO"]) & (df_ped["_domi_vivo"] == "Sin asignar"))
    df_pool = df_ped[mask_pool].copy()
    with st.expander(f"Facturas en Pool sin tomar ({len(df_pool)} · ${float(df_pool['_val'].sum()) if not df_pool.empty else 0:,.0f})", expanded=False):
        if df_pool.empty:
            st.caption("Todas las facturas cargadas ya han sido tomadas por los domiciliarios.")
        else:
            st.dataframe(
                df_pool[["numero_factura", "_estado_up", "_val", "jornada"]].rename(
                    columns={"numero_factura": "Factura", "_estado_up": "Estado", "_val": "Valor", "jornada": "Jornada"}
                ),
                use_container_width=True,
                hide_index=True,
                height=min(240, 42 + 35 * len(df_pool)),
            )

    # 2. Qué lleva cada domiciliario
    perfiles_vis = [p for p in perfiles_domi if domi_filtro == "Todos" or p == domi_filtro]
    for perfil in perfiles_vis:
        sub = df_ped[df_ped["_domi_vivo"] == perfil]
        n_tot = len(sub)
        n_ruta = int((sub["_estado_up"] == "EN_RUTA").sum()) if not sub.empty else 0
        n_ent = int((sub["_estado_up"] == "ENTREGADO").sum()) if not sub.empty else 0
        n_dev = int((sub["_estado_up"] == "DEVUELTO").sum()) if not sub.empty else 0
        sal_tot = float(sub["_saldo"].sum()) if not sub.empty else 0.0

        with st.expander(
            f"{perfil} · Lleva {n_tot} facturas (En ruta: {n_ruta} | Entregadas: {n_ent} | Devueltas: {n_dev} | Saldo Abonos: ${sal_tot:,.0f})",
            expanded=(domi_filtro != "Todos"),
        ):
            if sub.empty:
                st.caption(f"{perfil} aún no ha tomado facturas en el filtro actual.")
            else:
                cols_s = ["numero_factura", "_estado_up", "_val", "metodo_pago", "_abono", "_saldo", "jornada"]
                st.dataframe(
                    sub[cols_s].rename(columns={
                        "numero_factura": "Factura",
                        "_estado_up": "Estado",
                        "_val": "Valor Total",
                        "metodo_pago": "Medio Pago",
                        "_abono": "Abonado",
                        "_saldo": "Saldo Pend.",
                        "jornada": "Jornada",
                    }),
                    use_container_width=True,
                    hide_index=True,
                    height=min(240, 42 + 35 * len(sub)),
                )
