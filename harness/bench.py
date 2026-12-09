"""Compara las capacidades del modelo con las funciones de los otros CRM."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from crm.model import CAPABILITIES

def compare():
    b = json.loads((Path(__file__).parent / "benchmark.json").read_text())
    rows, faltan = [], []
    for f in b["funciones"]:
        ok = f["id"] in CAPABILITIES or b["equivalencias"].get(f["id"]) in CAPABILITIES
        rows.append((f["nombre"], len(f["tienen"]), ok))
        if not ok:
            faltan.append((len(f["tienen"]), f["nombre"], f["id"]))
    cobertura = sum(1 for r in rows if r[2]) / len(rows)
    dif = [d for d in b["diferenciales_propios"] if d in CAPABILITIES]
    return {"cobertura": round(cobertura * 100), "faltan": sorted(faltan, reverse=True), "diferenciales": dif, "filas": rows}

if __name__ == "__main__":
    r = compare()
    print(f"Cobertura de funciones de mercado: {r['cobertura']}%")
    print("Diferenciales propios:", ", ".join(r["diferenciales"]))
    print("Faltan (nº de CRM que lo tienen):")
    for n, nombre, _ in r["faltan"]:
        print(f"  {n}/7  {nombre}")
