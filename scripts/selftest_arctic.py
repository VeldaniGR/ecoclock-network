"""Autocomprobacion del Ártico (no es de pytest): python scripts/selftest_arctic.py"""
import copy, os, pathlib, random, sys, types
HERE = pathlib.Path(__file__).resolve()
for base in (HERE.parents[1], HERE.parents[2]):          # raiz del repo (scripts/ o tests/)
    svc = base / "server" / "app" / "services"
    if svc.is_dir():
        sys.path.insert(0, str(svc))
        break
else:
    sys.exit("no encuentro server/app/services: ejecutalo desde el repo")


def _stub(name):
    m = types.ModuleType(name)
    sys.modules[name] = m
    return m


# verification.py importa sqlalchemy y app.db: solo se simulan si no estan disponibles
try:
    import sqlalchemy, sqlalchemy.ext.asyncio  # noqa: F401,E401
except ImportError:
    sa = _stub("sqlalchemy"); sa.select = sa.update = lambda *a, **k: None
    _stub("sqlalchemy.ext"); _stub("sqlalchemy.ext.asyncio").AsyncSession = object
try:
    import app.db.models  # noqa: F401
except Exception:
    _stub("app"); _stub("app.db")
    m = _stub("app.db.models"); m.Credit = m.Result = m.Task = object
os.environ["ECOCLOCK_REAL_TYPES"] = "biodiversity,ndvi,arctic_ice"
import arctic_ice, validate_output as vo, verification as ver

rng = random.Random(1)
rows, cols = 30, 40
sic10 = [[None if rng.random() < 0.15 else rng.choice([0, 30, 100, 400, 900, 1000]) for _ in range(cols)] for _ in range(rows)]
payload = {"type": "arctic_ice", "version": 1, "unit_id": "T", "date": "2026-12-08",
           "grid": {"lat0": 78.15, "lon0": 15.3, "dlat": 0.0167, "dlon": 0.0333, "rows": rows, "cols": cols, "sic10": sic10},
           "grid_sha256": arctic_ice.grid_hash(sic10),
           "source": {"dataset_id": "x"},
           "params": {"metric": "ice_area_km2", "method": "copernicus_marine_sic", "ice_threshold_pct": 15}}
out = arctic_ice.compute(payload)
print("area", out["ice_area_km2"], "extent", out["ice_extent_km2"], "area>extent:", out["ice_area_km2"] > out["ice_extent_km2"])

def raises(fn, frag):
    try: fn()
    except Exception as e:
        assert frag in str(e), (frag, str(e)); return
    raise AssertionError("no fallo: " + frag)
def mut(o, **kw): d = dict(o); d.update(kw); return d

vo.validate_output(payload, out)
# clientes con diferencias de redondeo del coseno: admitidos
vo.validate_output(payload, mut(out, ice_area_km2=out["ice_area_km2"] + 0.004, value=out["value"] + 0.004))
# trampas
raises(lambda: vo.validate_output(payload, mut(out, ice_area_km2=out["ice_area_km2"] * 1.01, value=out["value"] * 1.01)), "recálculo")
raises(lambda: vo.validate_output(payload, mut(out, ice_extent_km2=out["ice_extent_km2"] + 5)), "ice_extent_km2")
raises(lambda: vo.validate_output(payload, mut(out, valid_cells=out["valid_cells"] - 1)), "valid_cells")
raises(lambda: vo.validate_output(payload, mut(out, value=out["value"] + 1)), "value debe ser igual")
raises(lambda: vo.validate_output(payload, mut(out, method="otro")), "method")
raises(lambda: vo.validate_output(payload, mut(out, grid_sha256="0" * 64)), "grid_sha256")
bad_task = copy.deepcopy(payload); bad_task["grid"]["sic10"][0][0] = 123   # tarea con hash roto
raises(lambda: vo.validate_output(bad_task, out), "referencia")

# verificación
assert ver.is_real_output(payload, out)
assert not ver.is_real_output({"type": "arctic_ice"}, out)                 # sin grid_sha256
assert not ver.is_real_output(payload, mut(out, simulated=True))
assert ver.COMPARE["arctic_ice"] == ("value", 1e-6, 0.01)
assert ver.CHIP_ONLY_TYPES == {"ndvi", "posidonia"}
# umbral de consenso: dentro y fuera de tolerancia
field, rel, ab = ver.COMPARE["arctic_ice"]
agree = lambda v, m: abs(v - m) <= max(ab, rel * max(abs(v), abs(m)))
assert agree(1000.004, 1000.0) and not agree(1000.05, 1000.0) and agree(15000.012, 15000.0)
print("OK: pruebas del Ártico")
