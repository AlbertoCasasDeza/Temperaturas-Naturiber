from __future__ import annotations

from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from core import (
    FAMILY_NAMES,
    PROCESS_COLUMNS,
    build_excel_calendar,
    build_ics,
    build_outlook_csv,
    build_room_summary,
    build_schedule,
    empty_processes,
    load_processes_file,
    normalize_process_table,
    prepare_postsalting_data,
    processes_from_json,
    processes_to_json,
    read_source_excel,
    save_processes_to_github,
    validate_process_table,
)


st.set_page_config(
    page_title="Planificador de Consignas · Naturiber",
    page_icon="🌡️",
    layout="wide",
)

st.title("🌡️ Planificador de Consignas · Naturiber")
st.caption(
    "Cálculo de llenados de postsalado, planificación de fases y generación de avisos."
)

CONFIG_PATH = Path(__file__).with_name("procesos_naturiber.json")

if "processes" not in st.session_state:
    st.session_state.processes = load_processes_file(str(CONFIG_PATH))

try:
    github_token = str(st.secrets.get("GITHUB_TOKEN", ""))
    github_repository = str(
        st.secrets.get("GITHUB_REPO", "AlbertoCasasDeza/Temperaturas-Naturiber")
    )
    github_branch = str(st.secrets.get("GITHUB_BRANCH", "main"))
except Exception:
    github_token = ""
    github_repository = "AlbertoCasasDeza/Temperaturas-Naturiber"
    github_branch = "main"

automatic_persistence = bool(github_token)

with st.sidebar:
    st.header("Datos de Naturiber")
    source_file = st.file_uploader(
        "Excel de situación de cámaras",
        type=["xlsx", "xls"],
        help="Se utiliza la primera hoja del archivo.",
    )
    st.divider()
    st.subheader("Procesos guardados")
    if automatic_persistence:
        st.success("Guardado automático activado")
        st.caption("Los procesos se cargan y se guardan en el repositorio.")
    else:
        st.warning("Guardado permanente pendiente de configurar")
        st.caption(
            "La configuración inicial se carga automáticamente, pero los cambios de esta sesión todavía no se escriben en GitHub."
        )

    with st.expander("Copia de seguridad", expanded=False):
        config_file = st.file_uploader(
            "Importar copia de procesos",
            type=["json"],
            key="config_upload",
        )
        if config_file is not None and st.button(
            "Aplicar copia", use_container_width=True
        ):
            try:
                st.session_state.processes = processes_from_json(config_file.getvalue())
                for configured_family in FAMILY_NAMES:
                    st.session_state.pop(f"process_editor_{configured_family}", None)
                st.success("Configuración aplicada.")
                st.rerun()
            except Exception as exc:
                st.error(f"No se pudo cargar la configuración: {exc}")
        st.download_button(
            "Descargar copia",
            data=processes_to_json(st.session_state.processes),
            file_name="procesos_naturiber.json",
            mime="application/json",
            use_container_width=True,
        )


source = None
postsalting = None
room_summary = None
data_warnings: list[str] = []

if source_file is not None:
    try:
        source = read_source_excel(source_file)
        postsalting, warnings_1 = prepare_postsalting_data(source)
        room_summary, warnings_2 = build_room_summary(postsalting)
        data_warnings = warnings_1 + warnings_2
    except Exception as exc:
        st.error(f"No se ha podido procesar el Excel: {exc}")

tab_data, tab_processes, tab_calendar, tab_export = st.tabs(
    ["1 · Datos", "2 · Procesos", "3 · Calendario", "4 · Exportar"]
)

with tab_data:
    if room_summary is None:
        st.info("Carga el Excel de Naturiber desde la barra lateral.")
    else:
        for warning in data_warnings:
            st.warning(warning)
        col1, col2, col3, col4 = st.columns(4)
        col1.metric("Cámaras", room_summary["Almacén"].nunique())
        col2.metric("Registros en postsalado", f"{len(postsalting):,}".replace(",", "."))
        col3.metric("Lotes diferentes", f"{postsalting['Número de lote'].nunique():,}".replace(",", "."))
        col4.metric("Cantidad", f"{postsalting['Cantidad'].sum():,.0f}".replace(",", "."))

        st.subheader("Resumen de llenado por cámara")
        visible_summary = room_summary.copy()
        for column in ["Inicio llenado", "Fin llenado", "Inicio fase 1"]:
            visible_summary[column] = pd.to_datetime(visible_summary[column]).dt.date
        st.dataframe(
            visible_summary,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Cantidad": st.column_config.NumberColumn(format="%d"),
                "Días de llenado": st.column_config.NumberColumn(format="%d"),
            },
        )

        st.subheader("Detalle de lotes calculado")
        selected_rooms = st.multiselect(
            "Filtrar cámaras",
            options=room_summary["Almacén"].tolist(),
            default=[],
            placeholder="Todas las cámaras",
        )
        detail = postsalting.copy()
        if selected_rooms:
            detail = detail[detail["Almacén"].isin(selected_rooms)]
        detail_columns = [
            "Nº Partida",
            "Número de lote",
            "Cantidad",
            "Id. de contrato",
            "Producto calculado",
            "Rango peso en fresco",
            "Fecha de entrada en sal",
            "Días de salazón",
            "Días PR",
            "Fecha entrada postsalado",
            "Almacén",
        ]
        detail_view = detail[detail_columns].copy()
        for column in ["Fecha de entrada en sal", "Fecha entrada postsalado"]:
            detail_view[column] = pd.to_datetime(detail_view[column]).dt.date
        st.dataframe(detail_view, use_container_width=True, hide_index=True)

with tab_processes:
    st.subheader("Configuración de procesos")
    st.write(
        "Añade o elimina filas con los controles de la tabla. El campo Orden determina la secuencia."
    )
    family = st.selectbox(
        "Tipo de producto",
        options=list(FAMILY_NAMES),
        format_func=lambda value: f"{value} · {FAMILY_NAMES[value]}",
    )
    current = pd.DataFrame(st.session_state.processes.get(family, []))
    for column in PROCESS_COLUMNS:
        if column not in current.columns:
            current[column] = None
    current = current[PROCESS_COLUMNS]
    edited = st.data_editor(
        current,
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        key=f"process_editor_{family}",
        column_config={
            "Orden": st.column_config.NumberColumn(min_value=1, step=1, required=True),
            "Nombre de fase": st.column_config.TextColumn(required=True),
            "Duración (días)": st.column_config.NumberColumn(
                min_value=1, step=1, required=True
            ),
            "T mínima (°C)": st.column_config.NumberColumn(step=0.1, format="%.1f"),
            "T máxima (°C)": st.column_config.NumberColumn(step=0.1, format="%.1f"),
            "Humedad (%)": st.column_config.NumberColumn(
                min_value=0, max_value=100, step=0.1, format="%.1f"
            ),
            "Observaciones": st.column_config.TextColumn(),
        },
    )
    errors = validate_process_table(edited)
    if errors:
        for error in errors:
            st.error(error)
    total_days = pd.to_numeric(edited.get("Duración (días)"), errors="coerce").sum()
    st.metric("Duración total configurada", f"{int(total_days or 0)} días")
    save_col, clear_col = st.columns(2)
    if save_col.button("Guardar proceso", type="primary", use_container_width=True):
        if errors:
            st.error("Corrige los errores antes de guardar.")
        else:
            normalized = normalize_process_table(edited)
            updated_processes = {
                key: list(value) for key, value in st.session_state.processes.items()
            }
            updated_processes[family] = normalized.where(
                pd.notna(normalized), None
            ).to_dict("records")
            if automatic_persistence:
                try:
                    with st.spinner("Guardando configuración..."):
                        save_processes_to_github(
                            updated_processes,
                            token=github_token,
                            repository=github_repository,
                            branch=github_branch,
                        )
                    st.session_state.processes = updated_processes
                    st.success(
                        f"Proceso de {FAMILY_NAMES[family]} guardado permanentemente."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"No se pudo guardar permanentemente: {exc}")
            else:
                st.session_state.processes = updated_processes
                st.warning(
                    "Proceso guardado durante esta sesión. Configura GITHUB_TOKEN para conservarlo tras reiniciar la app."
                )
    if clear_col.button("Vaciar proceso", use_container_width=True):
        st.session_state.processes[family] = []
        st.session_state.pop(f"process_editor_{family}", None)
        st.rerun()

schedule = pd.DataFrame()
schedule_warnings: list[str] = []
if room_summary is not None:
    schedule, schedule_warnings = build_schedule(room_summary, st.session_state.processes)

with tab_calendar:
    if room_summary is None:
        st.info("Carga primero el Excel de Naturiber.")
    elif schedule.empty:
        st.info("Añade y guarda al menos una fase para generar el calendario.")
        for warning in schedule_warnings:
            st.warning(warning)
    else:
        for warning in schedule_warnings:
            st.warning(warning)
        st.subheader("Calendario visual de fases")
        filter_col1, filter_col2 = st.columns(2)
        rooms = filter_col1.multiselect(
            "Cámaras",
            options=sorted(schedule["Cámara"].unique(), key=lambda x: int(x[1:])),
            default=[],
            placeholder="Todas",
        )
        products = filter_col2.multiselect(
            "Productos",
            options=schedule["Producto"].unique().tolist(),
            default=[],
            placeholder="Todos",
        )
        filtered = schedule.copy()
        if rooms:
            filtered = filtered[filtered["Cámara"].isin(rooms)]
        if products:
            filtered = filtered[filtered["Producto"].isin(products)]

        chart_data = filtered.copy()
        chart_data["Fin visual"] = pd.to_datetime(chart_data["Fin"]) + pd.Timedelta(days=1)
        chart_data["Consignas"] = chart_data.apply(
            lambda row: (
                f"{row['T mínima (°C)']}–{row['T máxima (°C)']} °C · "
                f"HR {row['Humedad (%)']} %"
            ),
            axis=1,
        )
        figure = px.timeline(
            chart_data,
            x_start="Inicio",
            x_end="Fin visual",
            y="Cámara",
            color="Fase",
            hover_data=["Producto", "Consignas", "Duración (días)"],
        )
        figure.update_yaxes(autorange="reversed", categoryorder="category ascending")
        figure.update_layout(
            height=max(450, 38 * filtered["Cámara"].nunique() + 180),
            xaxis_title="Fecha",
            yaxis_title="Cámara",
            legend_title="Fase",
        )
        st.plotly_chart(figure, use_container_width=True)

        st.subheader("Cambios de consigna")
        events = filtered.copy()
        events["Fecha del cambio"] = pd.to_datetime(events["Inicio"]).dt.date
        st.dataframe(
            events[
                [
                    "Fecha del cambio",
                    "Cámara",
                    "Producto",
                    "Fase",
                    "T mínima (°C)",
                    "T máxima (°C)",
                    "Humedad (%)",
                    "Duración (días)",
                    "Observaciones",
                ]
            ],
            use_container_width=True,
            hide_index=True,
        )

with tab_export:
    if room_summary is None:
        st.info("Carga primero el Excel de Naturiber.")
    elif schedule.empty:
        st.info("Configura las fases necesarias antes de exportar.")
    else:
        st.subheader("Descargas")
        reminder_days = st.number_input(
            "Aviso previo para Outlook (días)",
            min_value=0,
            max_value=30,
            value=0,
            step=1,
            help="0 genera el aviso el mismo día del cambio.",
        )
        excel_bytes = build_excel_calendar(
            room_summary, postsalting, schedule, st.session_state.processes
        )
        col1, col2, col3 = st.columns(3)
        col1.download_button(
            "Descargar Excel calendario",
            data=excel_bytes,
            file_name="calendario_consignas_naturiber.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
        col2.download_button(
            "Descargar calendario Outlook (.ics)",
            data=build_ics(schedule, int(reminder_days)),
            file_name="alertas_consignas_naturiber.ics",
            mime="text/calendar",
            use_container_width=True,
        )
        col3.download_button(
            "Descargar CSV Outlook",
            data=build_outlook_csv(schedule),
            file_name="alertas_consignas_naturiber.csv",
            mime="text/csv",
            use_container_width=True,
        )
        st.caption(
            "Para Outlook se recomienda el archivo .ics. El Excel incluye tablas de control y hojas mensuales en formato calendario."
        )
