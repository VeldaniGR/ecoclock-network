"""Eco'clock Balance - nucleo de calculo (sin argparse, sin print, sin BD).

Muestra dos cosas que NO se restan entre si:
  - huella (IA de desarrollo + hosting prorrateado)
  - actividad (tareas completadas con datos medibles)
y un ratio de eficiencia (actividad por recurso).
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

DEFAULT_FACTORS_PATH = Path(__file__).with_name("balance_factors.json")


def load_factors(path: Optional[str | Path] = None) -> dict[str, Any]:
    p = Path(path) if path else DEFAULT_FACTORS_PATH
    with p.open(encoding="utf-8") as f:
        data = json.load(f)
    for key in ("version", "negative"):
        if key not in data:
            raise ValueError(f"factors: falta la clave obligatoria '{key}'")
    return copy.deepcopy(data)


def hosting_prorrateado(host: dict[str, Any], ahora: Optional[datetime] = None) -> dict[str, float]:
    ahora = ahora or datetime.now(timezone.utc)
    inicio = datetime.fromisoformat(host["inicio_operacion"])
    horas = max((ahora - inicio).total_seconds() / 3600.0, 0.0)
    kwh_it = host["potencia_media_w"] * horas / 1000.0
    kwh = kwh_it * (host["pue"] if host.get("aplicar_pue") else 1.0)
    return {
        "horas": horas,
        "energia_kwh": kwh,
        "agua_litros": kwh_it * host["wue_l_kwh"],  # WUE sobre energia IT
        "co2_kg": kwh * host["cue_kg_kwh"],
    }


def calculate_negative(factors: dict[str, Any], consultas: int,
                       ahora: Optional[datetime] = None) -> dict[str, Any]:
    ia = factors["negative"]["ia"]
    h = hosting_prorrateado(factors["negative"]["hosting"], ahora)

    ia_agua = consultas * ia["agua_ml_por_consulta"] / 1000.0
    ia_kwh = consultas * ia["energia_wh_por_consulta"] / 1000.0
    ia_co2 = consultas * ia["co2_g_por_consulta"] / 1000.0

    return {
        "agua_litros": ia_agua + h["agua_litros"],
        "energia_kwh": ia_kwh + h["energia_kwh"],
        "co2_kg": ia_co2 + h["co2_kg"],
        "desglose": {
            "ia": {"consultas": consultas, "agua_litros": ia_agua,
                   "energia_kwh": ia_kwh, "co2_kg": ia_co2},
            "hosting": {"horas": h["horas"], "agua_litros": h["agua_litros"],
                        "energia_kwh": h["energia_kwh"], "co2_kg": h["co2_kg"]},
        },
    }


def _ratio(num: float, den: float) -> Optional[float]:
    return round(num / den, 1) if den and den > 0 else None


def compute_public_balance(factors: dict[str, Any], consultas: int,
                           stats: dict[str, Any],
                           ahora: Optional[datetime] = None) -> dict[str, Any]:
    """stats: {"por_tema": {tema: n}, "usuarios": int, "unidades_unicas": {...}}"""
    ahora = ahora or datetime.now(timezone.utc)
    neg = calculate_negative(factors, consultas, ahora)

    por_tema = {k: int(v) for k, v in stats.get("por_tema", {}).items()}
    total = sum(por_tema.values())
    if total != stats.get("total", total):
        raise ValueError("stats inconsistentes: total != suma por_tema")

    act = factors.get("actividad", {})
    reales = stats.get("reales") or {"total": 0, "por_tema": {}}
    n_reales = int(reales.get("total", 0))
    r = lambda x, n=3: round(x, n)
    out = {
        "actualizado": ahora.isoformat(),
        "factors_version": factors["version"],
        "huella": {
            "agua_litros": r(neg["agua_litros"]),
            "energia_kwh": r(neg["energia_kwh"]),
            "co2_kg": r(neg["co2_kg"]),
            "desglose": {
                k: {kk: r(vv, 4) for kk, vv in v.items()}
                for k, v in neg["desglose"].items()
            },
        },
        "actividad": {
            "etiqueta": act.get("etiqueta", "tareas completadas"),
            "tareas_completadas": total,
            "por_tema": por_tema,
            "usuarios": int(stats.get("usuarios", 0)),
            "unidades_unicas": stats.get("unidades_unicas", {}),
            "resultados_reales": {
                "tareas": n_reales,
                "por_tema": {k: int(v) for k, v in reales.get("por_tema", {}).items()},
            },
            "fase": act.get("fase", "beta"),
            "criterio": "verificada cuando 3-5 usuarios distintos obtienen el mismo resultado",
        },
    }
    if act.get("mostrar_eficiencia", False):
        out["eficiencia"] = {
            "tareas_por_litro": _ratio(n_reales, neg["agua_litros"]),
            "tareas_por_kwh": _ratio(n_reales, neg["energia_kwh"]),
            "nota": "Mide actividad por recurso consumido, no impacto ambiental.",
        }
    return out
