"""Compara la sensibilidad del Twin (conservadora vs equilibrada) en varios años simulados."""
import statistics, sys
from sim import Sim, MAD, date, timedelta

def run(seed, nivel):
    s = Sim(seed=seed, ciclo=99)
    orig = s.apply_capability_setup
    def setup():
        orig()
        s.crm.set_twin_sensitivity(s.dir, nivel)
    s.apply_capability_setup = setup
    r = s.run()
    c, lat = s.crm, []
    for rep in s.reps:
        for ind, (a, b) in rep.dev.items():
            desde = max(a, rep.u["alta"].astimezone(MAD).date() + timedelta(days=30))
            hits = sorted(x["creado"].astimezone(MAD).date() for x in c.t["twin_alerts"].values()
                          if x["user_id"] == rep.u["id"] and x["indicador"] == ind and a <= x["creado"].astimezone(MAD).date() <= b)
            lat.append((hits[0] - desde).days if hits else None)
    m = r["metricas"]
    return m["twin_alertas"], m["twin_alertas_correctas"], lat

for nivel in ("conservadora", "equilibrada"):
    tot = ok = 0; lats = []; miss = 0
    for seed in range(12, 19):
        t, k, lat = run(seed, nivel)
        tot += t; ok += k; lats += [x for x in lat if x is not None]; miss += sum(1 for x in lat if x is None)
    print(f"{nivel:13} precisión {ok}/{tot} = {ok/tot:.0%} · injustas {tot-ok} · días medios hasta detectar {statistics.mean(lats):.0f} (máx {max(lats)}) · no detectadas {miss}")
