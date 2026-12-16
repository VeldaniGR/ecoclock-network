"""Validación de resultados enviados por el cliente (capa 1).

Rechaza outputs mal formados o fuera de rangos plausibles.
No sustituye el consenso entre peers (capa 2).
"""
from __future__ import annotations

import json
from typing import Any


class OutputValidationError(ValueError):
    """Output inválido respecto al contrato de la tarea."""


def _as_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise OutputValidationError(f"payload no es JSON: {e}") from e
    if not isinstance(raw, dict):
        raise OutputValidationError("se esperaba un objeto JSON")
    return raw


def _require(out: dict[str, Any], *keys: str) -> None:
    missing = [k for k in keys if k not in out]
    if missing:
        raise OutputValidationError(f"faltan campos: {', '.join(missing)}")


def validate_output(task_payload: Any, output: Any) -> dict[str, Any]:
    """Valida output contra el tipo de la tarea. Devuelve output normalizado (dict)."""
    payload = _as_dict(task_payload) if task_payload is not None else {}
    out = _as_dict(output)
    task_type = (payload.get("type") or out.get("type") or "ndvi").lower()

    if task_type == "ndvi":
        return _validate_ndvi(out, payload)
    if task_type == "posidonia":
        return _validate_posidonia(out, payload)
    if task_type == "biodiversity":
        return _validate_biodiversity(out, payload)
    if task_type == "arctic_ice":
        return _validate_arctic_ice(out, payload)
    # Tipos desconocidos: exigir al menos type + version
    _require(out, "type")
    return out


def _check_chip_input(out: dict[str, Any], payload: dict[str, Any]) -> None:
    """Tareas por chip (payload v2): el cálculo debe ser sobre ESTE chip."""
    if not payload.get("chip"):
        return  # tareas antiguas
    _require(out, "input_hash", "method", "n_valid")
    if out["input_hash"] != payload.get("input_hash"):
        raise OutputValidationError("input_hash no coincide con el chip de la tarea")
    n = out["n_valid"]
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 256 * 256:
        raise OutputValidationError("n_valid fuera de rango")


def _validate_ndvi(out: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    _require(out, "type", "ndvi")
    if out.get("type") != "ndvi":
        raise OutputValidationError("type debe ser 'ndvi'")
    v = out.get("ndvi")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise OutputValidationError("ndvi debe ser numérico")
    if not -1.0 <= float(v) <= 1.0:
        raise OutputValidationError("ndvi fuera de rango [-1, 1]")
    _check_chip_input(out, payload or {})
    return out


def _validate_posidonia(out: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    _require(out, "type", "value", "metric")
    if out.get("type") != "posidonia":
        raise OutputValidationError("type debe ser 'posidonia'")
    v = out.get("value")
    if not isinstance(v, (int, float)):
        raise OutputValidationError("value debe ser numérico")
    if float(v) < 0:
        raise OutputValidationError("superficie no puede ser negativa")
    # Tope anti-basura (m²); ajustar cuando haya tiles reales
    if float(v) > 1e9:
        raise OutputValidationError("value irrealmente alto")
    if out.get("metric") not in (None, "surface_m2", payload.get("params", {}).get("metric")):
        # metric surface_m2 esperado en v1
        if out.get("metric") != "surface_m2":
            raise OutputValidationError("metric debe ser surface_m2")
    return out


def _validate_biodiversity(out: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    _require(out, "type", "value", "metric")
    if out.get("type") != "biodiversity":
        raise OutputValidationError("type debe ser 'biodiversity'")
    v = out.get("value")
    if not isinstance(v, (int, float)):
        raise OutputValidationError("value debe ser numérico")
    if float(v) < 0:
        raise OutputValidationError("riqueza no puede ser negativa")
    expected = (payload.get("params") or {}).get("metric") or "species_richness"
    # El tope de 100.000 solo tiene sentido para la riqueza de especies: un recuento de
    # registros de GBIF (occurrences) puede superarlo con taxones comunes.
    cap = 100_000 if out.get("metric") == "species_richness" else 1e9
    if float(v) > cap:
        raise OutputValidationError(f"value irrealmente alto para {out.get('metric')}")
    if out.get("metric") != expected and out.get("metric") != "species_richness":
        raise OutputValidationError(f"metric debe ser {expected}")
    return out


def _validate_arctic_ice(out: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    _require(out, "type", "value", "metric", "ice_area_km2", "ice_extent_km2",
             "grid_sha256", "method")
    if out.get("type") != "arctic_ice":
        raise OutputValidationError("type debe ser 'arctic_ice'")
    if out.get("metric") != "ice_area_km2":
        raise OutputValidationError("metric debe ser ice_area_km2")
    for key in ("value", "ice_area_km2", "ice_extent_km2"):
        v = out.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise OutputValidationError(f"{key} debe ser numérico")
        if float(v) < 0:
            raise OutputValidationError(f"{key} no puede ser negativo")
        if float(v) > 20_000:  # la ventana de una tarea mide como mucho unos miles de km2
            raise OutputValidationError(f"{key} irrealmente alto")
    # El cálculo debe haberse hecho sobre la rejilla de ESTA tarea
    sha = payload.get("grid_sha256")
    if sha and out.get("grid_sha256") != sha:
        raise OutputValidationError("grid_sha256 no coincide con la rejilla de la tarea")
    return out
