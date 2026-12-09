"""Exporta la simulación del Equipo Andalucía al formato del CRM funcional (app/demo.json).
Las fechas se guardan en el calendario simulado; el CRM las desplaza a «hoy» al importarlas."""
import json, sys, unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from sim import Sim

MAD = ZoneInfo("Europe/Madrid")
D0 = date(2027, 6, 15)               # «hoy» de la simulación
s = Sim(seed=27, ciclo=8, fin=date(2027, 6, 20)); s.run(); c = s.crm; A = s.A["id"]
slug = lambda t: unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower().replace(" ", "-")
uid = {u["id"]: slug(u["nombre"]) for u in c.t["users"].values() if u["tenant_id"] == A}
loc = lambda dt: dt.astimezone(MAD).strftime("%Y-%m-%dT%H:%M") if dt else None
cat = {p["sku"]: p for p in getattr(s, "catalogo", [])}
ETAPA = {"cualificado": "contactado"}
terr = {t["id"]: t["nombre"] for t in c.t["territories"].values()}
out = {"d0": D0.isoformat(), "clientes": {}, "oportunidades": {}, "actividades": {}, "agenda": {}, "presupuestos": {},
       "catalogo": [{"nombre": p["nombre"], "precio": p["precio"], "coste": p["coste"]} for p in cat.values()]}
for a in c.t["accounts"].values():
    if a["tenant_id"] != A or a.get("suprimido"):
        continue
    cons = [{"nombre": k["nombre"], "email": k.get("email") or "", "tel": k.get("telefono") or "",
             "cumple": (f"{k['cumple']['dia']:02d}/{k['cumple']['mes']:02d}" if isinstance(k.get("cumple"), dict) else "")}
            for k in c.t["contacts"].values() if k["account_id"] == a["id"] and not k.get("suprimido")]
    out["clientes"][f"cli-{a['id']}"] = {"nombre": a["nombre"], "cif": a.get("cif") or "", "provincia": terr.get(a.get("territory_id"), ""),
                                       "ownerId": uid.get(a.get("owner_id")), "contactos": cons, "creado": loc(a.get("creado"))}
for d in c.t["deals"].values():
    if d["tenant_id"] != A or f"cli-{d['account_id']}" not in out["clientes"]:
        continue
    out["oportunidades"][f"opp-{d['id']}"] = {"clienteId": f"cli-{d['account_id']}", "titulo": d.get("producto") or "", "importe": float(d["importe"]),
        "etapa": ETAPA.get(d["stage"], d["stage"]), "ownerId": uid.get(d["owner_id"]),
        "historial": [[ETAPA.get(st, st), loc(ts)] for st, ts in d["historial"]], "cierre": loc(d.get("cierre")), "motivo": d.get("motivo") or "",
        "creado": loc(d.get("creado"))}
ini = datetime.combine(D0 - timedelta(days=35), datetime.min.time(), MAD); fin = datetime.combine(D0, datetime.max.time(), MAD)
for a in c.t["activities"].values():
    if a["tenant_id"] != A or not (ini <= a["ts"] <= fin) or a["user_id"] not in uid:
        continue
    out["actividades"][f"act-{a['id']}"] = {"tipo": a["tipo"], "clienteId": f"cli-{a['account_id']}" if a.get("account_id") else None,
                                          "resumen": a.get("resumen") or "", "ownerId": uid[a["user_id"]], "ts": loc(a["ts"])}
for e in c.t["events"].values():
    if e["tenant_id"] != A or e["user_id"] not in uid or e.get("estado") == "cancelada":
        continue
    dia = e["inicio"].astimezone(MAD).date()
    if not (D0 - timedelta(days=14) <= dia <= D0 + timedelta(days=5)):
        continue
    k = c.t["contacts"].get(e.get("contact_id"))
    link = (e.get("video") or {}).get("unirse") if isinstance(e.get("video"), dict) else None
    out["agenda"][f"ev-{e['id']}"] = {"tipo": {"reunion": "reunion", "visita": "visita", "llamada": "llamada"}.get(e.get("tipo"), "reunion"),
        "titulo": e["titulo"], "inicio": loc(e["inicio"]), "clienteId": f"cli-{k['account_id']}" if k else None,
        "ownerId": uid[e["user_id"]], "hecho": dia < D0, "enlace": link if link and link.startswith("https://") else ""}
EST = {"listo": "listo", "enviado": "enviado", "aceptado": "aceptado", "rechazado": "rechazado", "caducado": "caducado", "pendiente_aprobacion": "pendiente_aprobacion"}
for q in c.t["quotes"].values():
    if q["tenant_id"] != A:
        continue
    d = c.t["deals"][q["deal_id"]]
    ap = next((x for x in c.t["approvals"].values() if x["quote_id"] == q["id"]), None)
    lineas = [{"concepto": cat.get(l.get("sku"), {}).get("nombre", "Producto"), "cant": l["cantidad"], "precio": float(l["precio"]),
               "coste": cat.get(l.get("sku"), {}).get("coste", 0), "dto": round(l.get("dto", 0) * 100), "especial": bool(l.get("especial"))} for l in q["lineas"]]
    out["presupuestos"][f"pre-{q['id']}"] = {"numero": q["numero"], "clienteId": f"cli-{d['account_id']}", "oppId": f"opp-{d['id']}",
        "ownerId": uid.get(q["autor"]), "lineas": lineas, "estado": EST.get(q["estado"], q["estado"]), "creado": loc(q["creado"]),
        "enviado": loc(q.get("enviado")) if isinstance(q.get("enviado"), datetime) else None,
        "aprobadorId": uid.get(ap["aprobador"]) if ap else None, "comentario": (ap or {}).get("comentario") or ""}
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, separators=(",", ":"))
print({k: len(v) for k, v in out.items() if isinstance(v, (dict, list))}, sorted(set(uid.values())))
