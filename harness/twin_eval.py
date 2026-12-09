import sys, json
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
from sim import Sim, MAD, timedelta
seed = int(sys.argv[1]); nivel = sys.argv[2]
s = Sim(seed=seed, ciclo=99)
orig = s.apply_capability_setup
def setup():
    orig(); s.crm.set_twin_sensitivity(s.dir, nivel)
s.apply_capability_setup = setup
r = s.run(); c = s.crm; lat = []
for rep in s.reps:
    for ind, (a, b) in rep.dev.items():
        desde = max(a, rep.u["alta"].astimezone(MAD).date() + timedelta(days=30))
        hits = sorted(x["creado"].astimezone(MAD).date() for x in c.t["twin_alerts"].values()
                      if x["user_id"] == rep.u["id"] and x["indicador"] == ind and a <= x["creado"].astimezone(MAD).date() <= b)
        lat.append([rep.u["nombre"], ind, (hits[0] - desde).days if hits else None])
m = r["metricas"]
print(json.dumps({"seed": seed, "tot": m["twin_alertas"], "ok": m["twin_alertas_correctas"], "lat": lat,
                  "inc": [i["id"] for i in r["incidencias"] if i["severidad"] != "baja"]}))
