#!/usr/bin/env python3
"""Prueba de extremo a extremo, EN LOCAL, de las tareas de hielo marino (arctic_ice).

Igual que e2e_chip_ndvi.py: crea usuarios de prueba, pide tareas por la API, calcula con
client/worker.py (el mismo código que usa la CLI), envía y comprueba en la base de datos.
Diferencia: no necesita Copernicus Marine. El propio script inserta tareas SINTÉTICAS
(rejilla inventada, con su grid_sha256) en la base local, una por escenario.

Escenarios:
  ok         3 usuarios honestos -> 'verified', créditos 'consolidated'.
  tolerance  un usuario envía el área +0,004 km2 (lo que puede diferir otra plataforma por el
             coseno) -> se acepta y las 3 confirmaciones coinciden: 'verified'.
  tampered   un usuario envía el área +5 % -> el servidor lo recalcula y responde 422 (no se
             guarda resultado ni crédito); al reenviar el valor correcto, se acepta y la tarea
             queda 'verified' con 3 resultados.
  badhash    grid_sha256 falso -> 422, nada guardado.
  gate       un cliente sin ?types= (o con types=biodiversity) no recibe tareas del Ártico.

Requisitos: API local arrancada con el código nuevo y ECOCLOCK_REAL_TYPES incluyendo
arctic_ice, p. ej.:
  ECOCLOCK_REAL_TYPES=biodiversity,ndvi,arctic_ice docker compose up -d --build api

Uso (desde server/, con el venv activo, igual que el e2e de NDVI):
  python ../scripts/e2e_arctic_ice.py --base-url http://localhost:8000
  python ../scripts/e2e_arctic_ice.py --base-url http://localhost:8000 --scenario tampered

SEGURIDAD: crea usuarios, tareas y resultados. Se niega a ejecutarse contra una API o una base
de datos que no sean locales salvo con --allow-remote. NUNCA contra producción.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parents[1]
# OJO: no añadir server/app/services al sys.path (su email.py taparía a la stdlib).
for p in (ROOT, ROOT / "server", ROOT / "scripts"):
    sys.path.insert(0, str(p))

PASSWORD = "E2e-test-Passw0rd!"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
TIMEOUT = 120
TYPES = "arctic_ice"   # solo este tipo: así no se cuela ninguna tarea de NDVI o biodiversidad
METHOD = "copernicus_marine_sic"
LOOP = asyncio.new_event_loop()  # un único bucle: el pool de SQLAlchemy no sobrevive a varios


# ---------------------------------------------------------------- API
def url(base: str, path: str) -> str:
    return base.rstrip("/") + path


def hdr(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['token']}"}


def make_user(base: str, username: str) -> dict:
    r = requests.post(url(base, "/auth/register"), timeout=TIMEOUT, json={
        "email": f"{username}@example.com", "username": username, "password": PASSWORD})
    if r.status_code not in (201, 400):  # 400 = ya existe
        r.raise_for_status()
    r = requests.post(url(base, "/auth/login"), timeout=TIMEOUT,
                      json={"username": username, "password": PASSWORD})
    r.raise_for_status()
    return {"username": username, "token": r.json()["access_token"]}


def _worker():
    try:
        from client import worker
    except ImportError:
        import worker
    return worker


def fetch_task(base: str, user: dict, params: dict | None = None) -> dict:
    r = requests.get(url(base, "/tasks/next"), headers=hdr(user), timeout=TIMEOUT,
                     params={"types": TYPES} if params is None else params)
    r.raise_for_status()
    return r.json()


def compute_out(task: dict) -> tuple[dict, float]:
    t0 = time.time()
    out = _worker().compute(task)
    return out, round(time.time() - t0, 3)


def submit(base: str, user: dict, task: dict, out: dict, secs: float):
    return requests.post(url(base, "/tasks/submit"), headers=hdr(user), timeout=TIMEOUT, json={
        "task_id": task["id"], "output": out, "compute_time_sec": secs,
        "client": "cli", "client_mode": "manual"})


def run_user(base: str, user: dict, tamper=None):
    """next -> compute (client.worker) -> [alterar] -> submit. Devuelve (task, output, resp)."""
    task = fetch_task(base, user)
    out, secs = compute_out(task)
    _check_worker_output(out)
    if tamper:
        out = tamper(dict(out))
    return task, out, submit(base, user, task, out, secs)


# ---------------------------------------------------------------- tareas sintéticas
def synthetic_payload(tag: str, i: int) -> dict:
    """Mismo formato que scripts/seed_arctic_ice_tasks.py, con una rejilla inventada."""
    from client import arctic_ice  # mismo hash que usa el cliente
    rng = random.Random(f"{tag}-{i}")
    rows, cols = 24, 36
    sic10 = [[None if rng.random() < 0.12 else rng.choice([0, 0, 40, 150, 400, 800, 950, 1000])
              for _ in range(cols)] for _ in range(rows)]
    day = "2026-12-10"
    return {
        "type": "arctic_ice", "version": 1,
        "unit_id": f"ARC-ICE-E2E{tag}-{i}-{day}", "tile_id": f"ARCTIC_ICE_E2E{tag}_{i}",
        "date": day, "region": "arctic", "aoi_label": "E2E sintética",
        "bbox": {"min_lat": 78.0, "max_lat": 78.4, "min_lon": 15.0, "max_lon": 16.2,
                 "crs": "EPSG:4326"},
        "source": {"name": "e2e_synthetic", "dataset_id": "e2e", "variable": "sic", "units": "%"},
        "grid": {"lat0": 78.0, "lon0": 15.0, "dlat": round(0.4 / (rows - 1), 5),
                 "dlon": round(1.2 / (cols - 1), 5), "rows": rows, "cols": cols, "sic10": sic10},
        "grid_sha256": arctic_ice.grid_hash(sic10),
        "params": {"theme": "arctic_ice_melt", "metric": "ice_area_km2", "method": METHOD,
                   "ice_threshold_pct": 15},
        "description": "Tarea sintética del e2e (no es dato real)",
    }


def _db_host():
    try:
        from app.core.config import settings
        u = getattr(settings, "DATABASE_URL", None) or getattr(settings, "database_url", None)
        return urlparse(str(u)).hostname if u else None
    except Exception:  # noqa: BLE001
        return None


async def _insert_tasks(tag: str, n: int) -> list[int]:
    from sqlalchemy import func, select
    from app.db.database import AsyncSessionLocal
    from app.db.models import Task

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    async with AsyncSessionLocal() as db:
        others = (await db.execute(
            select(func.count(Task.id)).where(Task.task_type == "arctic_ice",
                                              Task.verification_status == "open"))).scalar_one()
        if others:
            print(f"  aviso: ya hay {others} tareas arctic_ice abiertas en esta base; si tienen "
                  "menor id, la API puede ofrecer esas antes que las del e2e (los escenarios "
                  "funcionan igual, pero consumen esas).")
        ids = []
        for i in range(n):
            t = Task(name=f"e2e-arctic-{tag}-{i}", theme="arctic",
                     payload=json.dumps(synthetic_payload(tag, i), separators=(",", ":")),
                     status="pending", created_at=now, required_confirmations=3)
            db.add(t)
            await db.flush()
            if getattr(t, "task_type", None) != "arctic_ice":
                t.task_type = "arctic_ice"   # por si el tipo no se deriva del payload al insertar
            ids.append(t.id)
        await db.commit()
        return ids


def insert_tasks(tag: str, n: int) -> list[int]:
    return LOOP.run_until_complete(_insert_tasks(tag, n))


# ---------------------------------------------------------------- base de datos
async def _fetch_state(task_id: int) -> dict:
    from sqlalchemy import select
    from app.db.database import AsyncSessionLocal
    from app.db.models import Credit, Result, Task

    async with AsyncSessionLocal() as db:
        t = (await db.execute(select(Task).where(Task.id == task_id))).scalar_one()
        res = (await db.execute(
            select(Result).where(Result.task_id == task_id).order_by(Result.id))).scalars().all()
        cr = (await db.execute(select(Credit).where(Credit.task_id == task_id))).scalars().all()
        return {
            "status": t.verification_status,
            "results": [{"user_id": r.user_id, "is_real": r.is_real, "agrees": r.agrees,
                         "area": json.loads(r.output).get("ice_area_km2")} for r in res],
            "credits": {c.user_id: c.state for c in cr},
        }


def fetch_state(task_id: int) -> dict:
    return LOOP.run_until_complete(_fetch_state(task_id))


# ---------------------------------------------------------------- escenarios
def _check_worker_output(out: dict):
    if out.get("method") != METHOD:
        raise AssertionError(
            f"client.worker devolvió method={out.get('method')!r}: falta la rama de arctic_ice "
            "en worker.compute (o el payload no es de hielo)")


def _bump(o: dict, rel: float = 0.0, add: float = 0.0) -> dict:
    """Altera el área (y value) de un output."""
    a = round(o["ice_area_km2"] * (1 + rel) + add, 3)
    return {**o, "ice_area_km2": a, "value": a}


def scenario_ok(base, tag, fetch=fetch_state):
    users = [make_user(base, f"{tag}_ok_{i}") for i in (1, 2, 3)]
    task_id = None
    for u in users:
        task, out, resp = run_user(base, u)
        assert resp.status_code == 201, f"submit {resp.status_code}: {resp.text[:200]}"
        task_id = task_id or task["id"]
        assert task["id"] == task_id, "los 3 usuarios deberían confirmar la MISMA tarea"
    st = fetch(task_id)
    assert st["status"] == "verified", f"estado {st['status']!r}, se esperaba 'verified'"
    assert len(st["results"]) == 3 and all(r["is_real"] and r["agrees"] for r in st["results"]), st
    assert set(st["credits"].values()) == {"consolidated"}, st["credits"]
    return f"tarea {task_id}: verified, 3 resultados reales (área {st['results'][0]['area']} km2), " \
           "créditos consolidated"


def scenario_tolerance(base, tag, fetch=fetch_state):
    users = [make_user(base, f"{tag}_tol_{i}") for i in (1, 2, 3)]
    task_id = None
    for u in users:
        tamper = (lambda o: _bump(o, add=0.004)) if u is users[1] else None
        task, out, resp = run_user(base, u, tamper=tamper)
        assert resp.status_code == 201, f"submit {resp.status_code}: {resp.text[:200]}"
        task_id = task_id or task["id"]
    st = fetch(task_id)
    assert st["status"] == "verified", f"estado {st['status']!r}"
    assert all(r["agrees"] for r in st["results"]), st["results"]
    return f"tarea {task_id}: una diferencia de +0,004 km2 se acepta y coincide (verified)"


def scenario_tampered(base, tag, fetch=fetch_state):
    users = [make_user(base, f"{tag}_tam_{i}") for i in (1, 2, 3)]
    task_id = None
    for u in users[:2]:
        task, out, resp = run_user(base, u)
        assert resp.status_code == 201, f"submit {resp.status_code}: {resp.text[:200]}"
        task_id = task_id or task["id"]
    bad = users[2]
    task = fetch_task(base, bad)
    assert task["id"] == task_id, "el 3.er usuario debería recibir la misma tarea"
    honest, secs = compute_out(task)
    resp = submit(base, bad, task, _bump(honest, rel=0.05), secs)
    assert resp.status_code == 422, f"se esperaba 422, es {resp.status_code}: {resp.text[:200]}"
    assert "recálculo" in str(resp.json().get("detail")), resp.text[:200]
    st = fetch(task_id)
    assert st["status"] == "open" and len(st["results"]) == 2, st
    assert len(st["credits"]) == 2, f"el rechazado no debe cobrar: {st['credits']}"
    resp = submit(base, bad, task, honest, secs)           # reenvío correcto
    assert resp.status_code == 201, f"reenvío {resp.status_code}: {resp.text[:200]}"
    st = fetch(task_id)
    assert st["status"] == "verified" and len(st["results"]) == 3, st
    assert set(st["credits"].values()) == {"consolidated"} and len(st["credits"]) == 3, st["credits"]
    return f"tarea {task_id}: área +5 % -> 422 sin resultado ni crédito; reenviado bien -> verified"


def scenario_badhash(base, tag, fetch=fetch_state):
    u = make_user(base, f"{tag}_bad_1")
    task, out, resp = run_user(base, u, tamper=lambda o: {**o, "grid_sha256": "0" * 64})
    assert resp.status_code == 422, f"submit {resp.status_code}, se esperaba 422: {resp.text[:200]}"
    assert "grid_sha256" in str(resp.json().get("detail")), resp.text[:200]
    st = fetch(task["id"])
    assert st["results"] == [], "no debería haberse guardado ningún resultado"
    return f"tarea {task['id']}: 422 ({resp.json().get('detail')}), nada guardado"


def scenario_gate(base, tag, fetch=fetch_state):
    """Un cliente viejo (sin ?types=) y uno que pide solo biodiversity no reciben hielo."""
    u = make_user(base, f"{tag}_gate_1")
    for params in ({}, {"types": "biodiversity"}):
        r = requests.get(url(base, "/tasks/next"), headers=hdr(u), timeout=TIMEOUT, params=params)
        if r.status_code == 200:
            assert r.json()["payload"].get("type") != "arctic_ice", \
                f"{params}: recibió una tarea arctic_ice {r.json()['id']}"
        else:
            assert r.status_code == 404, f"{params}: {r.status_code} {r.text[:200]}"
    return "sin ?types= (y con types=biodiversity) no se ofrece ninguna tarea arctic_ice"


SCENARIOS = {"ok": scenario_ok, "tolerance": scenario_tolerance, "tampered": scenario_tampered,
             "badhash": scenario_badhash, "gate": scenario_gate}
TASKS_NEEDED = {"ok": 1, "tolerance": 1, "tampered": 1, "badhash": 1, "gate": 0}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--scenario", default="all", choices=["all", "none", *SCENARIOS])
    ap.add_argument("--extra", type=int, default=0,
                    help="deja N tareas sintéticas abiertas al final (para probar un binario "
                         "o la CLI a mano); con --scenario none solo crea estas")
    ap.add_argument("--allow-remote", action="store_true",
                    help="permitir API o base de datos que no sean locales (no recomendado)")
    args = ap.parse_args(argv)

    host = urlparse(args.base_url).hostname
    dbh = _db_host()
    if not args.allow_remote:
        if host not in LOCAL_HOSTS:
            print(f"Me niego: {args.base_url} no es local. Crearía usuarios, tareas y resultados "
                  "de prueba en un servidor real. Usa --allow-remote solo si es lo que quieres.")
            return 2
        if dbh is not None and dbh not in LOCAL_HOSTS:
            print(f"Me niego: la base de datos configurada ({dbh}) no es local.")
            return 2
    print(f"API {host} | base de datos {dbh or 'desconocida'}")

    tag = f"e2e{int(time.time()) % 100000}"
    names = (list(SCENARIOS) if args.scenario == "all"
             else [] if args.scenario == "none" else [args.scenario])
    n = sum(TASKS_NEEDED[s] for s in names)
    if n:
        ids = insert_tasks(tag, n)
        print(f"  {n} tareas sintéticas creadas: ids {ids}")
    bad = 0
    for name in names:
        try:
            print(f"[PASS] {name}: {SCENARIOS[name](args.base_url, tag)}")
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"[FAIL] {name}: {type(e).__name__}: {e}")
    if args.extra:
        ids = insert_tasks(tag + "x", args.extra)
        print(f"\n  {args.extra} tareas sintéticas dejadas abiertas: ids {ids}")
    print(f"\nFallos: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
