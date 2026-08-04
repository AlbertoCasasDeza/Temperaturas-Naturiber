import pandas as pd

from core import (
    build_room_summary,
    build_schedule,
    prepare_postsalting_data,
    processes_from_json,
    processes_to_json,
    salting_days,
)


def test_salting_day_rules():
    assert salting_days("JC", "10,5 a 11,5") == 10
    assert salting_days("JC", "14,5 a 15,5") == 14
    assert salting_days("JB", "10 a 11") == 9
    assert salting_days("JB", "15 a 16") == 14
    assert salting_days("P", "7 a 8") == 6
    assert salting_days("P", "9 a 10") == 8


def _source(rows):
    return pd.DataFrame(rows)


def test_duplicate_lot_in_two_rooms_is_preserved():
    rows = []
    for room, quantity in [("P1", 72), ("P4", 92)]:
        rows.append(
            {
                "Nº Partida": "N1",
                "Número de lote": "N1011",
                "Cantidad": quantity,
                "Id. de contrato": "JBSPR VTI",
                "Fecha de entrada en sal": "2026-06-23",
                "Almacén": room,
                "Rango peso en fresco": "11 a 12",
            }
        )
    postsalting, _ = prepare_postsalting_data(_source(rows))
    assert len(postsalting) == 2
    assert postsalting["Cantidad"].sum() == 164


def test_phase_one_date_rules_use_floor_midpoint():
    source = _source(
        [
            {
                "Nº Partida": "A",
                "Número de lote": "A1",
                "Cantidad": 10,
                "Id. de contrato": "JCIVR",
                "Fecha de entrada en sal": "2026-06-14",
                "Almacén": "P2",
                "Rango peso en fresco": "10,5 a 11,5",
            },
            {
                "Nº Partida": "B",
                "Número de lote": "B1",
                "Cantidad": 10,
                "Id. de contrato": "JCIVR",
                "Fecha de entrada en sal": "2026-06-27",
                "Almacén": "P2",
                "Rango peso en fresco": "10,5 a 11,5",
            },
            {
                "Nº Partida": "C",
                "Número de lote": "C1",
                "Cantidad": 10,
                "Id. de contrato": "JBSPR",
                "Fecha de entrada en sal": "2026-06-21",
                "Almacén": "P1",
                "Rango peso en fresco": "10 a 11",
            },
        ]
    )
    postsalting, _ = prepare_postsalting_data(source)
    summary, _ = build_room_summary(postsalting)
    jc = summary[summary["Almacén"] == "P2"].iloc[0]
    jb = summary[summary["Almacén"] == "P1"].iloc[0]
    assert jc["Inicio llenado"] == pd.Timestamp("2026-07-01")
    assert jc["Fin llenado"] == pd.Timestamp("2026-07-14")
    assert jc["Inicio fase 1"] == pd.Timestamp("2026-07-07")
    assert jb["Inicio fase 1"] == jb["Inicio llenado"]


def test_schedule_phases_are_consecutive_days():
    summary = pd.DataFrame(
        [
            {
                "Almacén": "P1",
                "Familia": "JB",
                "Producto": "Jamón blanco",
                "Cantidad": 100,
                "Registros": 1,
                "Lotes": 1,
                "Partidas": 1,
                "Inicio llenado": pd.Timestamp("2026-07-01"),
                "Fin llenado": pd.Timestamp("2026-07-05"),
                "Días de llenado": 4,
                "Inicio fase 1": pd.Timestamp("2026-07-01"),
            }
        ]
    )
    processes = {
        "JB": [
            {
                "Orden": 1,
                "Nombre de fase": "Fase 1",
                "Duración (días)": 10,
                "T mínima (°C)": 2,
                "T máxima (°C)": 4,
                "Humedad (%)": 80,
                "Observaciones": "",
            },
            {
                "Orden": 2,
                "Nombre de fase": "Fase 2",
                "Duración (días)": 5,
                "T mínima (°C)": 3,
                "T máxima (°C)": 5,
                "Humedad (%)": 78,
                "Observaciones": "",
            },
        ],
        "JC": [],
        "P": [],
    }
    schedule, warnings = build_schedule(summary, processes)
    assert warnings == []
    assert schedule.iloc[0]["Inicio"] == pd.Timestamp("2026-07-01")
    assert schedule.iloc[0]["Fin"] == pd.Timestamp("2026-07-10")
    assert schedule.iloc[1]["Inicio"] == pd.Timestamp("2026-07-11")
    assert schedule.iloc[1]["Fin"] == pd.Timestamp("2026-07-15")


def test_process_configuration_roundtrip():
    processes = {
        "JB": [
            {
                "Orden": 1,
                "Nombre de fase": "Fase 1",
                "Duración (días)": 10,
                "T mínima (°C)": 2,
                "T máxima (°C)": 4,
                "Humedad (%)": 80,
                "Observaciones": "Prueba",
            }
        ],
        "JC": [],
        "P": [],
    }
    restored = processes_from_json(processes_to_json(processes))
    assert restored == processes
