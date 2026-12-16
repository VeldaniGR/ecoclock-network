#!/usr/bin/env python3
"""Prueba de extremo a extremo, EN LOCAL, de las tareas NDVI por chip con usuarios de prueba.

Crea usuarios de prueba, pide tareas por la API, calcula con client/worker.py (el mismo
código que usa la CLI), envía los resultados y comprueba en la base de datos que el
consenso funciona. Escenarios (cada uno consume una tarea abierta de chip NDVI):

  ok       3 usuarios honestos -> la tarea queda 'verified', créditos 'consolidated'.
  outlier  el 3.º usuario envía un NDVI alterado (+0,05) -> la tarea sigue 'open';
           un 4.º usuario honesto la verifica; el alterado queda con agrees=False y su
           crédito sigue 'provisional'.
  badhash  un usuario envía un input_hash falso -> el servidor responde 422.

Requisitos: API local arrancada con el verification.py/validate_output.py nuevos (reinicia
uvicorn), migraciones aplicadas, tareas de chip NDVI en la base (seed_chip_tasks.py).

Uso (desde server/, con el venv activo):
  python ../scripts/e2e_chip_ndvi.py --base-url http://localhost:8000
  python ../scripts/e2e_chip_ndvi.py --base-url http://localhost:8000 --scenario outlier

SEGURIDAD: crea usuarios y envía resultados. Se niega a ejecutarse contra un servidor que
no sea localhost salvo con --allow-remote. (La CLI usa por defecto https://api.ecoclock.org.)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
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


def run_user(base: str, user: dict, tamper=None):
    """next -> compute (client.worker) -> [alterar] -> submit. Devuelve (task, output, resp)."""
    r = requests.get(url(base, "/tasks/next"), headers=hdr(user), timeout=TIMEOUT,
                     params={"types": "biodiversity,ndvi"})  # compuerta: los clientes nuevos piden ndvi
    r.raise_for_status()
    task = r.json()
    t0 = time.time()
    out = _worker().compute(task)
    secs = round(time.time() - t0, 3)
    if tamper:
        out = tamper(dict(out))
    resp = requests.post(url(base, "/tasks/submit"), headers=hdr(user), timeout=TIMEOUT, json={
        "task_id": task["id"], "output": out, "compute_time_sec": secs,
        "client": "cli", "client_mode": "manual"})
    return task, out, resp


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
                         "ndvi": json.loads(r.output).get("ndvi")} for r in res],
            "credits": {c.user_id: c.state for c in cr},
        }


def fetch_state(task_id: int) -> dict:
    return LOOP.run_until_complete(_fetch_state(task_id))


# ---------------------------------------------------------------- escenarios
def _check_worker_output(out: dict):
    if out.get("method") != "ecoclock-ndvi-chip/1":
        raise AssertionError(
            f"client.worker devolvió method={out.get('method')!r}: falta la rama de chips en "
            "worker.compute (o la tarea no es de chip)")


def scenario_ok(base, tag, fetch=fetch_state):
    users = [make_user(base, f"{tag}_ok_{i}") for i in (1, 2, 3)]
    task_id = None
    for u in users:
        task, out, resp = run_user(base, u)
        _check_worker_output(out)
        assert resp.status_code == 201, f"submit {resp.status_code}: {resp.text[:200]}"
        task_id = task_id or task["id"]
        assert task["id"] == task_id, "los 3 usuarios deberían confirmar la MISMA tarea"
    st = fetch(task_id)
    assert st["status"] == "verified", f"estado {st['status']!r}, se esperaba 'verified'"
    assert len(st["results"]) == 3 and all(r["is_real"] and r["agrees"] for r in st["results"]), st
    assert set(st["credits"].values()) == {"consolidated"}, st["credits"]
    return f"tarea {task_id}: verified, 3 resultados reales (ndvi {st['results'][0]['ndvi']}), " \
           "créditos consolidated"


def scenario_outlier(base, tag, fetch=fetch_state):
    users = [make_user(base, f"{tag}_out_{i}") for i in (1, 2, 3, 4)]
    bad = users[2]
    shift = lambda o: {**o, "ndvi": round(o["ndvi"] + (0.05 if o["ndvi"] < 0.9 else -0.05), 4)}
    task_id = None
    for u in users[:3]:
        task, out, resp = run_user(base, u, tamper=shift if u is bad else None)
        _check_worker_output(out)
        assert resp.status_code == 201, f"submit {resp.status_code}: {resp.text[:200]}"
        task_id = task_id or task["id"]
    st = fetch(task_id)
    assert st["status"] == "open", f"con 2 de 3 de acuerdo debía seguir 'open', es {st['status']!r}"
    task, out, resp = run_user(base, users[3])
    assert task["id"] == task_id and resp.status_code == 201, (task["id"], resp.status_code)
    st = fetch(task_id)
    assert st["status"] == "verified", f"estado {st['status']!r} tras el 4.º usuario"
    agrees = [r["agrees"] for r in st["results"]]
    assert agrees == [True, True, False, True], agrees
    states = sorted(st["credits"].values())
    assert states == ["consolidated"] * 3 + ["provisional"], states
    return f"tarea {task_id}: open con 3 resultados, verified con 4; el alterado agrees=False y " \
           "crédito provisional"


def scenario_badhash(base, tag, fetch=fetch_state):
    u = make_user(base, f"{tag}_bad_1")
    task, out, resp = run_user(base, u, tamper=lambda o: {**o, "input_hash": "0" * 64})
    _check_worker_output(out)
    assert resp.status_code == 422, f"submit {resp.status_code}, se esperaba 422: {resp.text[:200]}"
    assert "input_hash" in resp.text, resp.text[:200]
    st = fetch(task["id"])
    assert st["results"] == [], "no debería haberse guardado ningún resultado"
    return f"tarea {task['id']}: 422 ({resp.json().get('detail')}), nada guardado"


def scenario_gate(base, tag, fetch=fetch_state):
    """Un cliente viejo (sin ?types=) y uno que pide solo biodiversity no reciben chips NDVI."""
    u = make_user(base, f"{tag}_gate_1")
    for params in (None, {"types": "biodiversity"}):
        r = requests.get(url(base, "/tasks/next"), headers=hdr(u), timeout=TIMEOUT, params=params)
        if r.status_code == 200:
            t = r.json()["payload"]
            assert t.get("type") != "ndvi", f"{params}: recibió una tarea ndvi {r.json()['id']}"
        else:
            assert r.status_code == 404, f"{params}: {r.status_code} {r.text[:200]}"
    return "sin ?types= (y con types=biodiversity) no se ofrece ningún chip NDVI"


SCENARIOS = {"ok": scenario_ok, "outlier": scenario_outlier, "badhash": scenario_badhash,
             "gate": scenario_gate}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--scenario", default="all", choices=["all", *SCENARIOS])
    ap.add_argument("--allow-remote", action="store_true",
                    help="permitir un servidor que no sea localhost (no recomendado)")
    args = ap.parse_args(argv)

    host = urlparse(args.base_url).hostname
    if host not in LOCAL_HOSTS and not args.allow_remote:
        print(f"Me niego: {args.base_url} no es local. Crearía usuarios y resultados de prueba "
              "en un servidor real. Usa --allow-remote solo si es lo que quieres.")
        return 2

    tag = f"e2e{int(time.time()) % 100000}"
    names = list(SCENARIOS) if args.scenario == "all" else [args.scenario]
    bad = 0
    for name in names:
        try:
            print(f"[PASS] {name}: {SCENARIOS[name](args.base_url, tag)}")
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"[FAIL] {name}: {type(e).__name__}: {e}")
    print(f"\nFallos: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
