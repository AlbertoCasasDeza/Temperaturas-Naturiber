from __future__ import annotations

import calendar
import base64
import json
import math
import re
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import pandas as pd


REQUIRED_COLUMNS = [
    "Nº Partida",
    "Número de lote",
    "Cantidad",
    "Id. de contrato",
    "Fecha de entrada en sal",
    "Almacén",
    "Rango peso en fresco",
]

PROCESS_COLUMNS = [
    "Orden",
    "Nombre de fase",
    "Duración (días)",
    "T mínima (°C)",
    "T máxima (°C)",
    "Humedad (%)",
    "Observaciones",
]

FAMILY_NAMES = {
    "JB": "Jamón blanco",
    "JC": "Jamón ibérico",
    "P": "Paleta",
}


def empty_processes() -> dict[str, list[dict[str, Any]]]:
    return {family: [] for family in FAMILY_NAMES}


def read_source_excel(file: Any) -> pd.DataFrame:
    """Read the first sheet from the Naturiber inventory export."""
    df = pd.read_excel(file, sheet_name=0)
    df.columns = [str(column).strip() for column in df.columns]
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ValueError("Faltan columnas obligatorias: " + ", ".join(missing))
    return df


def classify_family(contract: Any) -> str | None:
    value = str(contract).strip().upper()
    if value.startswith("JB"):
        return "JB"
    if value.startswith("JC"):
        return "JC"
    if value.startswith("P"):
        return "P"
    return None


def parse_lower_weight(weight_range: Any) -> float | None:
    if pd.isna(weight_range):
        return None
    match = re.search(r"\d+(?:[\.,]\d+)?", str(weight_range))
    if not match:
        return None
    return float(match.group(0).replace(",", "."))


def salting_days(family: str | None, weight_range: Any) -> int | None:
    lower = parse_lower_weight(weight_range)
    if family is None or lower is None:
        return None
    if family == "JC":
        return math.floor(lower)
    if family in {"JB", "P"}:
        return math.floor(lower) - 1
    return None


def prepare_postsalting_data(source: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Filter postsalting rooms and derive each row's postsalting entry date."""
    df = source.copy()
    warehouse = df["Almacén"].astype("string").str.strip().str.upper()
    postsalting_mask = warehouse.str.startswith("P", na=False) & ~warehouse.str.startswith(
        "PR", na=False
    )
    df = df.loc[postsalting_mask].copy()
    df["Almacén"] = warehouse.loc[postsalting_mask]
    df["Familia"] = df["Id. de contrato"].map(classify_family)
    df["Producto calculado"] = df["Familia"].map(FAMILY_NAMES)
    df["Días de salazón"] = [
        salting_days(family, weight)
        for family, weight in zip(df["Familia"], df["Rango peso en fresco"])
    ]
    df["Días PR"] = df["Familia"].map({"JB": 7, "JC": 7, "P": 0})
    df["Fecha de entrada en sal"] = pd.to_datetime(
        df["Fecha de entrada en sal"], errors="coerce", dayfirst=True, format="mixed"
    ).dt.normalize()
    total_days = pd.to_numeric(df["Días de salazón"], errors="coerce") + pd.to_numeric(
        df["Días PR"], errors="coerce"
    )
    df["Fecha entrada postsalado"] = (
        df["Fecha de entrada en sal"] + pd.to_timedelta(total_days, unit="D")
    ).dt.normalize()
    df["Cantidad"] = pd.to_numeric(df["Cantidad"], errors="coerce")

    warnings: list[str] = []
    unmapped = df[df["Familia"].isna()]
    if not unmapped.empty:
        warnings.append(
            f"Hay {len(unmapped)} filas cuyo contrato no empieza por JB, JC o P."
        )
    invalid_date = df[df["Fecha entrada postsalado"].isna()]
    if not invalid_date.empty:
        warnings.append(
            f"Hay {len(invalid_date)} filas sin fecha válida o sin rango de peso reconocido."
        )

    return df, warnings


def build_room_summary(postsalting: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    valid = postsalting.dropna(
        subset=["Familia", "Fecha entrada postsalado", "Almacén"]
    ).copy()
    warnings: list[str] = []

    family_counts = valid.groupby("Almacén")["Familia"].nunique()
    mixed_rooms = family_counts[family_counts > 1].index.tolist()
    if mixed_rooms:
        warnings.append(
            "Cámaras con más de una familia de producto: " + ", ".join(mixed_rooms)
        )

    summary = (
        valid.groupby(["Almacén", "Familia"], as_index=False)
        .agg(
            Cantidad=("Cantidad", "sum"),
            Registros=("Número de lote", "size"),
            Lotes=("Número de lote", "nunique"),
            Partidas=("Nº Partida", "nunique"),
            **{
                "Inicio llenado": ("Fecha entrada postsalado", "min"),
                "Fin llenado": ("Fecha entrada postsalado", "max"),
            },
        )
        .copy()
    )
    summary["Producto"] = summary["Familia"].map(FAMILY_NAMES)
    midpoint_days = (
        (summary["Fin llenado"] - summary["Inicio llenado"]).dt.days // 2
    )
    summary["Inicio fase 1"] = summary["Inicio llenado"]
    midpoint_mask = summary["Familia"].isin(["JC", "P"])
    summary.loc[midpoint_mask, "Inicio fase 1"] = (
        summary.loc[midpoint_mask, "Inicio llenado"]
        + pd.to_timedelta(midpoint_days.loc[midpoint_mask], unit="D")
    )
    summary["Días de llenado"] = (
        summary["Fin llenado"] - summary["Inicio llenado"]
    ).dt.days
    summary = summary[
        [
            "Almacén",
            "Familia",
            "Producto",
            "Cantidad",
            "Registros",
            "Lotes",
            "Partidas",
            "Inicio llenado",
            "Fin llenado",
            "Días de llenado",
            "Inicio fase 1",
        ]
    ]
    summary = summary.sort_values(
        "Almacén", key=lambda values: values.map(_warehouse_sort_key)
    ).reset_index(drop=True)
    return summary, warnings


def _warehouse_sort_key(value: Any) -> int:
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else 999999


def normalize_process_table(table: pd.DataFrame) -> pd.DataFrame:
    df = table.copy()
    for column in PROCESS_COLUMNS:
        if column not in df.columns:
            df[column] = None
    df = df[PROCESS_COLUMNS].dropna(how="all")
    if df.empty:
        return df
    df["Orden"] = pd.to_numeric(df["Orden"], errors="coerce")
    df["Duración (días)"] = pd.to_numeric(df["Duración (días)"], errors="coerce")
    for column in ["T mínima (°C)", "T máxima (°C)", "Humedad (%)"]:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    df["Nombre de fase"] = df["Nombre de fase"].fillna("").astype(str).str.strip()
    df["Observaciones"] = df["Observaciones"].fillna("").astype(str).str.strip()
    return df.sort_values("Orden", na_position="last").reset_index(drop=True)


def validate_process_table(table: pd.DataFrame) -> list[str]:
    df = normalize_process_table(table)
    errors: list[str] = []
    if df.empty:
        return errors
    if df["Orden"].isna().any() or (df["Orden"] <= 0).any():
        errors.append("Todas las fases deben tener un orden entero positivo.")
    elif (df["Orden"] % 1 != 0).any() or df["Orden"].duplicated().any():
        errors.append("El orden debe ser entero y no puede repetirse.")
    if (df["Nombre de fase"] == "").any():
        errors.append("Todas las fases deben tener nombre.")
    duration = df["Duración (días)"]
    if duration.isna().any() or (duration <= 0).any() or (duration % 1 != 0).any():
        errors.append("La duración debe ser un número entero de días mayor que cero.")
    comparable = df[["T mínima (°C)", "T máxima (°C)"]].dropna()
    if (comparable["T mínima (°C)"] > comparable["T máxima (°C)"]).any():
        errors.append("La temperatura mínima no puede superar a la máxima.")
    humidity = df["Humedad (%)"].dropna()
    if ((humidity < 0) | (humidity > 100)).any():
        errors.append("La humedad debe estar entre 0 y 100 %.")
    return errors


def processes_to_json(processes: dict[str, list[dict[str, Any]]]) -> bytes:
    payload = {
        "version": 1,
        "secadero": "Naturiber",
        "procesos": processes,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def processes_from_json(content: bytes | str) -> dict[str, list[dict[str, Any]]]:
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig")
    payload = json.loads(content)
    raw = payload.get("procesos", payload)
    result = empty_processes()
    for family in result:
        table = pd.DataFrame(raw.get(family, []))
        normalized = normalize_process_table(table)
        errors = validate_process_table(normalized)
        if errors:
            raise ValueError(f"Proceso {family}: " + " ".join(errors))
        result[family] = normalized.where(pd.notna(normalized), None).to_dict("records")
    return result


def load_processes_file(path: str) -> dict[str, list[dict[str, Any]]]:
    try:
        with open(path, "rb") as file:
            return processes_from_json(file.read())
    except FileNotFoundError:
        return empty_processes()


def save_processes_to_github(
    processes: dict[str, list[dict[str, Any]]],
    token: str,
    repository: str,
    branch: str = "main",
    config_path: str = "procesos_naturiber.json",
) -> str:
    """Persist process configuration in the app repository using GitHub Contents API."""
    if not token:
        raise ValueError("No se ha configurado GITHUB_TOKEN.")
    if "/" not in repository:
        raise ValueError("GITHUB_REPO debe tener el formato propietario/repositorio.")

    api_url = f"https://api.github.com/repos/{repository}/contents/{config_path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    sha = None
    get_request = Request(
        f"{api_url}?{urlencode({'ref': branch})}", headers=headers, method="GET"
    )
    try:
        with urlopen(get_request, timeout=20) as response:
            sha = json.loads(response.read().decode("utf-8")).get("sha")
    except HTTPError as exc:
        if exc.code != 404:
            raise RuntimeError(_github_error_message(exc)) from exc

    payload = {
        "message": "Actualizar procesos de Naturiber desde la app",
        "content": base64.b64encode(processes_to_json(processes)).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha

    put_request = Request(
        api_url,
        headers={**headers, "Content-Type": "application/json"},
        data=json.dumps(payload).encode("utf-8"),
        method="PUT",
    )
    try:
        with urlopen(put_request, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(_github_error_message(exc)) from exc
    return result.get("commit", {}).get("html_url", "")


def _github_error_message(error: HTTPError) -> str:
    try:
        body = error.read().decode("utf-8")
        detail = json.loads(body).get("message", body)
    except (ValueError, UnicodeDecodeError):
        detail = str(error.reason)
    return f"GitHub respondió {error.code}: {detail}"


def build_schedule(
    room_summary: pd.DataFrame,
    processes: dict[str, list[dict[str, Any]]],
) -> tuple[pd.DataFrame, list[str]]:
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for _, room in room_summary.iterrows():
        family = room["Familia"]
        phases = normalize_process_table(pd.DataFrame(processes.get(family, [])))
        errors = validate_process_table(phases)
        if errors:
            warnings.append(f"{room['Almacén']}: " + " ".join(errors))
            continue
        if phases.empty:
            warnings.append(
                f"{room['Almacén']}: todavía no hay fases configuradas para {FAMILY_NAMES[family]}."
            )
            continue
        current_start = pd.Timestamp(room["Inicio fase 1"]).normalize()
        for phase in phases.itertuples(index=False, name=None):
            values = dict(zip(PROCESS_COLUMNS, phase))
            duration = int(values["Duración (días)"])
            end_date = current_start + pd.Timedelta(days=duration - 1)
            rows.append(
                {
                    "Cámara": room["Almacén"],
                    "Familia": family,
                    "Producto": FAMILY_NAMES[family],
                    "Orden": int(values["Orden"]),
                    "Fase": values["Nombre de fase"],
                    "Inicio": current_start,
                    "Fin": end_date,
                    "Duración (días)": duration,
                    "T mínima (°C)": values["T mínima (°C)"],
                    "T máxima (°C)": values["T máxima (°C)"],
                    "Humedad (%)": values["Humedad (%)"],
                    "Cantidad": room["Cantidad"],
                    "Observaciones": values["Observaciones"],
                }
            )
            current_start += pd.Timedelta(days=duration)
    schedule = pd.DataFrame(rows)
    if not schedule.empty:
        schedule = schedule.sort_values(["Inicio", "Cámara", "Orden"]).reset_index(
            drop=True
        )
    return schedule, warnings


def format_setpoints(row: pd.Series | dict[str, Any]) -> str:
    def value(key: str, suffix: str) -> str:
        raw = row[key]
        if pd.isna(raw):
            return "sin definir"
        return f"{raw:g}{suffix}"

    return (
        f"Temperatura: {value('T mínima (°C)', ' °C')} – "
        f"{value('T máxima (°C)', ' °C')} | "
        f"Humedad: {value('Humedad (%)', ' %')}"
    )


def build_outlook_csv(schedule: pd.DataFrame) -> bytes:
    rows = []
    for _, event in schedule.iterrows():
        description = (
            f"Producto: {event['Producto']}\n"
            f"Fase: {event['Fase']}\n"
            f"{format_setpoints(event)}\n"
            f"Duración: {int(event['Duración (días)'])} días\n"
            f"Observaciones: {event['Observaciones'] or '-'}"
        )
        rows.append(
            {
                "Subject": f"{event['Cámara']} · Cambio a {event['Fase']}",
                "Start Date": pd.Timestamp(event["Inicio"]).strftime("%m/%d/%Y"),
                "Start Time": "",
                "End Date": pd.Timestamp(event["Inicio"]).strftime("%m/%d/%Y"),
                "End Time": "",
                "All day event": "True",
                "Description": description,
                "Location": f"Cámara {event['Cámara']} · Naturiber",
                "Private": "False",
            }
        )
    return pd.DataFrame(rows).to_csv(index=False).encode("utf-8-sig")


def _ics_escape(value: Any) -> str:
    text = str(value or "")
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def build_ics(schedule: pd.DataFrame, reminder_days: int = 0) -> bytes:
    now = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Naturiber//Planificador de Consignas//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Consignas Naturiber",
    ]
    for _, event in schedule.iterrows():
        start = pd.Timestamp(event["Inicio"]).date()
        next_day = start + timedelta(days=1)
        description = (
            f"Producto: {event['Producto']}\n"
            f"Fase: {event['Fase']}\n"
            f"{format_setpoints(event)}\n"
            f"Duración: {int(event['Duración (días)'])} días\n"
            f"Observaciones: {event['Observaciones'] or '-'}"
        )
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uuid4()}@naturiber",
                f"DTSTAMP:{now}",
                f"DTSTART;VALUE=DATE:{start:%Y%m%d}",
                f"DTEND;VALUE=DATE:{next_day:%Y%m%d}",
                f"SUMMARY:{_ics_escape(event['Cámara'] + ' · Cambio a ' + str(event['Fase']))}",
                f"DESCRIPTION:{_ics_escape(description)}",
                f"LOCATION:{_ics_escape('Cámara ' + str(event['Cámara']) + ' · Naturiber')}",
                "TRANSP:TRANSPARENT",
                "BEGIN:VALARM",
                f"TRIGGER:-P{int(reminder_days)}D",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{_ics_escape('Cambio de consignas · ' + str(event['Cámara']))}",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def build_excel_calendar(
    room_summary: pd.DataFrame,
    postsalting: pd.DataFrame,
    schedule: pd.DataFrame,
    processes: dict[str, list[dict[str, Any]]],
) -> bytes:
    output = BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter", datetime_format="dd/mm/yyyy") as writer:
        workbook = writer.book
        header = workbook.add_format(
            {
                "bold": True,
                "font_color": "#FFFFFF",
                "bg_color": "#1F4E78",
                "border": 0,
                "align": "center",
                "valign": "vcenter",
            }
        )
        date_format = workbook.add_format({"num_format": "dd/mm/yyyy"})
        integer_format = workbook.add_format({"num_format": "#,##0"})

        schedule.to_excel(writer, sheet_name="Eventos", index=False)
        _format_table_sheet(writer, "Eventos", schedule, header, date_format, integer_format)

        room_summary.to_excel(writer, sheet_name="Resumen cámaras", index=False)
        _format_table_sheet(
            writer, "Resumen cámaras", room_summary, header, date_format, integer_format
        )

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
        detail = postsalting[detail_columns].copy()
        detail.to_excel(writer, sheet_name="Detalle lotes", index=False)
        _format_table_sheet(writer, "Detalle lotes", detail, header, date_format, integer_format)

        process_rows = []
        for family, phases in processes.items():
            for phase in phases:
                process_rows.append(
                    {"Familia": family, "Producto": FAMILY_NAMES[family], **phase}
                )
        process_df = pd.DataFrame(process_rows)
        process_df.to_excel(writer, sheet_name="Procesos", index=False)
        _format_table_sheet(writer, "Procesos", process_df, header, date_format, integer_format)

        if not schedule.empty:
            _write_monthly_calendars(writer, schedule, workbook)
    return output.getvalue()


def _format_table_sheet(writer, sheet_name, df, header, date_format, integer_format):
    worksheet = writer.sheets[sheet_name]
    worksheet.hide_gridlines(2)
    worksheet.freeze_panes(1, 0)
    worksheet.set_row(0, 24, header)
    if df.empty:
        worksheet.set_column(0, max(len(df.columns) - 1, 0), 18)
        return
    rows, columns = df.shape
    worksheet.autofilter(0, 0, rows, columns - 1)
    for index, column in enumerate(df.columns):
        width = min(max(len(str(column)) + 2, 12), 32)
        sample = df[column].astype(str).head(300)
        if not sample.empty:
            width = min(max(width, int(sample.str.len().quantile(0.90)) + 2), 42)
        cell_format = None
        if "Fecha" in str(column) or column in {"Inicio", "Fin"}:
            cell_format = date_format
            width = max(width, 13)
        elif pd.api.types.is_numeric_dtype(df[column]):
            cell_format = integer_format
        worksheet.set_column(index, index, width, cell_format)


def _write_monthly_calendars(writer, schedule: pd.DataFrame, workbook):
    events = schedule.copy()
    events["Inicio"] = pd.to_datetime(events["Inicio"]).dt.normalize()
    first_month = events["Inicio"].min().to_period("M")
    last_month = events["Inicio"].max().to_period("M")
    months = pd.period_range(first_month, last_month, freq="M")

    title = workbook.add_format(
        {
            "bold": True,
            "font_size": 16,
            "font_color": "#FFFFFF",
            "bg_color": "#17365D",
            "align": "center",
            "valign": "vcenter",
        }
    )
    weekday = workbook.add_format(
        {
            "bold": True,
            "font_color": "#FFFFFF",
            "bg_color": "#5B9BD5",
            "align": "center",
            "border": 1,
            "border_color": "#D9E2F3",
        }
    )
    day_cell = workbook.add_format(
        {
            "text_wrap": True,
            "valign": "top",
            "border": 1,
            "border_color": "#D9E2F3",
            "bg_color": "#FFFFFF",
        }
    )
    empty_cell = workbook.add_format(
        {"border": 1, "border_color": "#E7E6E6", "bg_color": "#F2F2F2"}
    )
    month_names = [
        "",
        "Enero",
        "Febrero",
        "Marzo",
        "Abril",
        "Mayo",
        "Junio",
        "Julio",
        "Agosto",
        "Septiembre",
        "Octubre",
        "Noviembre",
        "Diciembre",
    ]

    for period in months:
        sheet_name = f"Cal {period.year}-{period.month:02d}"
        worksheet = workbook.add_worksheet(sheet_name)
        writer.sheets[sheet_name] = worksheet
        worksheet.hide_gridlines(2)
        worksheet.set_landscape()
        worksheet.fit_to_pages(1, 1)
        worksheet.merge_range(
            0, 0, 0, 6, f"{month_names[period.month]} {period.year}", title
        )
        worksheet.set_row(0, 28)
        for column, name in enumerate(
            ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
        ):
            worksheet.write(1, column, name, weekday)
            worksheet.set_column(column, column, 24)

        month_calendar = calendar.Calendar(firstweekday=0).monthdatescalendar(
            period.year, period.month
        )
        for week_index, week in enumerate(month_calendar, start=2):
            worksheet.set_row(week_index, 95)
            for day_index, current_day in enumerate(week):
                if current_day.month != period.month:
                    worksheet.write_blank(week_index, day_index, None, empty_cell)
                    continue
                matches = events[events["Inicio"].dt.date == current_day]
                text = str(current_day.day)
                for _, event in matches.iterrows():
                    text += (
                        f"\n{event['Cámara']} · {event['Fase']}"
                        f"\nT: {_short_value(event['T mínima (°C)'])}–{_short_value(event['T máxima (°C)'])} °C"
                        f" · HR: {_short_value(event['Humedad (%)'])} %"
                    )
                worksheet.write(week_index, day_index, text, day_cell)


def _short_value(value: Any) -> str:
    if pd.isna(value):
        return "—"
    return f"{value:g}"
