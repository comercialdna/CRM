"""Ejecuta un ciclo del arnés: python3 run.py <ciclo> [semilla]"""
import json, sys
from pathlib import Path
from sim import Sim

ciclo = int(sys.argv[1]) if len(sys.argv) > 1 else 1
seed = int(sys.argv[2]) if len(sys.argv) > 2 else 7 + ciclo
res = Sim(seed=seed, ciclo=ciclo).run()
out = Path(__file__).parent.parent / "ciclos" / f"ciclo-{ciclo}"
out.mkdir(parents=True, exist_ok=True)
(out / "resultados.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str))
print(f"CICLO {ciclo} · modelo v{res['version_modelo']} · semilla {seed}")
print("Resumen:", dict(res["resumen"]))
for i in res["incidencias"]:
    print(f"[{i['severidad']:7}] {i['id']:32} x{i['ocurrencias']:<5} {i['canal']:6} {i['titulo']}")
    if i["ejemplo"]:
        print(f"{'':10}ej: {str(i['ejemplo'])[:140]}")
    if i["detalle"]:
        print(f"{'':10}{i['detalle'][:160]}")
print("Métricas:", json.dumps(res["metricas"], ensure_ascii=False))
print("Latencia p95 (ms):", res["latencia_p95_ms"])
