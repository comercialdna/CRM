"""Prueba de uso en vivo: 6 meses (1/1/2027 – 30/6/2027) a 2 segundos reales por hora simulada.

Agentes: la Directora Regional y 8 comerciales (uno por provincia) con perfil Comercial DNA.
Cada día simulado se escribe el estado del panel en un JSON; cada semana simulada se imprime
una línea «SEMANA» para que el panel en vivo se actualice.

Uso: python3 sim_vivo.py <carpeta_salida> [semilla] [segundos_por_hora]
"""
import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from sim import MAD, Sim, Y, L, laborable  # noqa: E402
from crm import model  # noqa: E402

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("vivo")
SEMILLA = int(sys.argv[2]) if len(sys.argv) > 2 else 27
RITMO = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
FIN = date(Y, 6, 30)
OUT.mkdir(parents=True, exist_ok=True)


class Vivo:
    def __init__(self):
        self.feed = []
        self.dir_log = []
        self.series = []  # ventas por semana
        self.visto = {"deals": set(), "alerts": set(), "approvals": set(), "handover": set(), "leads": set(),
                      "conflicts": set(), "inc": set(), "greet": 0}
        self.t0 = datetime.now()

    def ev(self, s, tipo, texto, quien="", ts=None):
        self.feed.append({"fecha": (ts or s.ahora).astimezone(MAD).strftime("%d/%m %H:%M"), "tipo": tipo, "texto": texto, "quien": quien})
        self.feed = self.feed[-60:]

    # ------------------------------------------------ agente Directora Regional
    def directora(self, s, d):
        c = s.crm
        manana = d + timedelta(days=1)
        while not laborable(manana):
            manana += timedelta(days=1)
        for a in sorted(c.t["twin_alerts"].values(), key=lambda a: a["id"]):
            if a["tenant_id"] != s.A["id"] or a.get("gestionada") or a["estado"] != "abierta":
                continue
            u = c.t["users"][a["user_id"]]
            if not u["activo"]:
                continue
            hora = datetime(manana.year, manana.month, manana.day, 10 + len(self.dir_log) % 6, 0)
            c.create_event(s.dir, f"1:1 coaching con {u['nombre']}: {a['indicador']}", hora, 30, s.ahora,
                           tipo="reunion", invitados=[u["id"]])
            a["gestionada"] = True
            txt = f"Agenda 1:1 de coaching con {u['nombre']} el {manana:%d/%m} ({a['indicador']}). {a['propuesta']}"
            self.dir_log.append({"fecha": d.strftime("%d/%m"), "texto": txt})
            self.ev(s, "coaching", txt, "Directora Regional")
        self.dir_log = self.dir_log[-25:]

    # ------------------------------------------------ cierre de cada día simulado
    def cerrar_dia(self, s, d):
        c = s.crm
        if d == date(Y, 1, 1):
            self.preparar(s)
        self.directora(s, d)
        A = s.A["id"]
        nombre = lambda uid: c.t["users"][uid]["nombre"]
        for dl in c.t["deals"].values():
            if dl["tenant_id"] != A or dl["id"] in self.visto["deals"] or dl["stage"] not in ("ganada", "perdida") or not dl["cierre"]:
                continue
            if dl["cierre"].astimezone(MAD).date() != d:
                continue
            self.visto["deals"].add(dl["id"])
            acc = c.t["accounts"][dl["account_id"]]
            if dl["stage"] == "ganada":
                self.ev(s, "venta", f"Cierra {acc['nombre']} por {dl['importe']:,.0f} €".replace(",", "."), nombre(dl["owner_id"]), dl["cierre"])
        for a in c.t["twin_alerts"].values():
            if a["tenant_id"] == A and a["id"] not in self.visto["alerts"]:
                self.visto["alerts"].add(a["id"])
                self.ev(s, "twin", f"Alerta del Twin: {a['indicador']} (real {a['real']:.2f} vs esperado {a['esperado']:.2f})", nombre(a["user_id"]), a["creado"])
        for ap in c.t["approvals"].values():
            if ap["tenant_id"] == A and ap["id"] not in self.visto["approvals"] and ap["estado"] != "pendiente":
                self.visto["approvals"].add(ap["id"])
                q = c.t["quotes"][ap["quote_id"]]
                txt = f"{'Aprueba' if ap['estado'] == 'aprobada' else 'Rechaza'} el presupuesto {q['numero']} de {nombre(ap['solicitante'])} ({'; '.join(ap['motivos'])})"
                quien = nombre(ap["decidido_por"])
                if ap.get("escalado"):
                    txt += " · escalado por superar el tope de la Directora"
                self.dir_log.append({"fecha": d.strftime("%d/%m"), "texto": f"{quien}: {txt}" if quien != "Directora Regional" else txt})
                self.ev(s, "valoracion", txt, quien, ap.get("decidido"))
        for r in c.t["handover_reports"].values():
            if r["tenant_id"] == A and r["id"] not in self.visto["handover"]:
                self.visto["handover"].add(r["id"])
        nuevos_h = [r for r in c.t["handover_reports"].values() if r["tenant_id"] == A and r["ts"].astimezone(MAD).date() == d]
        if nuevos_h:
            reparto = Counter(nombre(r["para"]) for r in nuevos_h)
            self.ev(s, "traspaso", "Baja de Comercial Huelva: cartera repartida con informe por cliente → " +
                    ", ".join(f"{k} {v}" for k, v in reparto.items()), "Directora Regional")
        n_leads = sum(1 for x in c.t["accounts"].values() if x["tenant_id"] == A and x["origen"] == "web" and x["creado"].astimezone(MAD).date() == d)
        if n_leads:
            self.ev(s, "lead", f"{n_leads} lead{'s' if n_leads > 1 else ''} web asignado{'s' if n_leads > 1 else ''} por provincia", "Web")
        for i in s.inc.values():
            if i["id"] not in self.visto["inc"] and i["severidad"] != "baja":
                self.visto["inc"].add(i["id"])
                self.ev(s, "incidencia", f"Incidencia {i['severidad']}: {i['titulo']}", "Arnés")
        if d.weekday() == 6 or d == FIN:
            ini = d - timedelta(days=6)
            v = sum(x["importe"] for x in c.t["deals"].values() if x["tenant_id"] == A and x["stage"] == "ganada"
                    and ini <= x["cierre"].astimezone(MAD).date() <= d)
            self.series.append({"semana": f"{ini:%d/%m}", "ventas": round(v, 2)})
        self.feed.sort(key=lambda e: (e["fecha"][3:5], e["fecha"][:2], e["fecha"][6:]))
        self.escribir(s, d)
        if d.weekday() == 6 or d == FIN:
            print(f"SEMANA {len(self.series)} {d.isoformat()} {OUT / 'estado.json'}", flush=True)

    def preparar(self, s):
        """Una baja médica de una semana en mayo para Comercial Sevilla (el Twin no debe alertar)."""
        u = s.rep("Sevilla").u
        s.crm.set_absence(u, date(Y, 5, 10), date(Y, 5, 16), "baja médica", now=s.ahora)
        s.rep("Sevilla").vac |= {date(Y, 5, 10) + timedelta(days=k) for k in range(7)}
        self.ev(s, "ausencia", "Baja médica registrada del 10 al 16 de mayo: el Twin no la contará", "Comercial Sevilla")

    # ------------------------------------------------ estado del panel
    def escribir(self, s, d):
        c, A = s.crm, s.A["id"]
        ahora = L(d, 23, 59)
        ini_mes = d.replace(day=1)
        deals = [x for x in c.t["deals"].values() if x["tenant_id"] == A]
        won = [x for x in deals if x["stage"] == "ganada" and x["cierre"] and x["cierre"].astimezone(MAD).date() >= date(Y, 1, 1)]
        abiertas = [x for x in deals if model.STAGE_TYPE[x["stage"]] == "abierta"]
        agentes = []
        for rep in [x for x in s.reps if x.tenant is s.A]:
            u = rep.u
            if not u["activo"] and rep is not s.ann.get("baja_huelva", (None,))[0]:
                continue
            real = c.twin_indicators(u, ahora) if c.dna_of(u["id"]) else {}
            exp = u.get("expectativas", {})
            mis = [x for x in won if x["owner_id"] == u["id"] or x.get("heredado_de") == u["id"] and x["owner_id"] == u["id"]]
            act7 = sum(1 for a in c.act_by_user[u["id"]] if ahora - timedelta(days=7) <= a["ts"] <= ahora)
            alertas = [{"indicador": a["indicador"], "real": round(a["real"], 2), "esperado": round(a["esperado"], 2), "gestionada": bool(a.get("gestionada"))}
                       for a in c.t["twin_alerts"].values() if a["user_id"] == u["id"] and a["estado"] == "abierta"]
            ind = {}
            for k in ("contactos_semana", "visitas_mes", "seguimiento_5d_pct", "proxima_accion_pct"):
                if real.get(k) is not None and k in exp:
                    ind[k] = {"real": round(real[k], 2), "esperado": round(exp[k], 2)}
            agentes.append({
                "nombre": u["nombre"], "provincia": rep.territory["nombre"], "activo": u["activo"],
                "arquetipo": rep.perfil["arquetipo"], "macrodominios": rep.perfil["macrodominios"], "motivacion": rep.perfil["motivacion"],
                "ausente_hoy": d in rep.vac or c.is_absent(u, d), "acciones_7d": act7,
                "ventas": round(sum(x["importe"] for x in won if x["owner_id"] == u["id"]), 2),
                "n_ventas": sum(1 for x in won if x["owner_id"] == u["id"]),
                "pipeline": round(sum(x["importe"] * model.PROB_ETAPA[x["stage"]] for x in abiertas if x["owner_id"] == u["id"]), 2),
                "indicadores": ind, "alertas": alertas,
                "estado_twin": "desviación" if alertas else ("rampa" if (ahora - u["alta"]).days < 30 else "en línea"),
            })
        inc = [{"id": i["id"], "severidad": i["severidad"], "titulo": i["titulo"], "ocurrencias": i["ocurrencias"]}
               for i in s.inc.values() if i["severidad"] != "baja"]
        dias_tot = (FIN - date(Y, 1, 1)).days + 1
        estado = {
            "actualizado_real": datetime.now().isoformat(timespec="seconds"),
            "fecha_sim": d.isoformat(), "dia": (d - date(Y, 1, 1)).days + 1, "dias_total": dias_tot,
            "ritmo_seg_por_hora": RITMO, "minutos_reales": round((datetime.now() - self.t0).total_seconds() / 60, 1),
            "terminado": d == FIN,
            "kpis": {
                "ventas_total": round(sum(x["importe"] for x in won), 2), "n_ventas": len(won),
                "ventas_mes": round(sum(x["importe"] for x in won if x["cierre"].astimezone(MAD).date() >= ini_mes), 2),
                "pipeline_ponderado": round(sum(x["importe"] * model.PROB_ETAPA[x["stage"]] for x in abiertas), 2),
                "clientes": sum(1 for x in c.t["accounts"].values() if x["tenant_id"] == A),
                "leads_web": sum(1 for x in c.t["accounts"].values() if x["tenant_id"] == A and x["origen"] == "web"),
                "mensajes_whatsapp": s.metrics.get("wa_mensajes", 0),
                "citas": sum(1 for e in c.t["events"].values() if e["tenant_id"] == A),
                "llamadas": s.metrics.get("llamadas", 0), "reservas": s.metrics.get("reservas", 0),
                "presupuestos": s.metrics.get("presupuestos", 0), "valoraciones": s.metrics.get("peticiones_valoracion", 0),
                "alertas_twin": s.metrics.get("twin_alertas", 0), "alertas_correctas": s.metrics.get("twin_alertas_correctas", 0),
                "avisos_retenidos_desconexion": len(c.deferred) + sum(1 for m in c.outbox if m.get("retenido_desde")),
                "felicitaciones": sum(1 for m in c.outbox if m["tipo"].startswith("felicitacion_") and m["tenant_id"] == A),
            },
            "agentes": agentes, "directora": list(reversed(self.dir_log[-12:])),
            "feed": list(reversed(self.feed[-40:])), "series": self.series, "incidencias": inc,
        }
        tmp = OUT / "estado.tmp"
        tmp.write_text(json.dumps(estado, ensure_ascii=False, default=str))
        tmp.replace(OUT / "estado.json")


if __name__ == "__main__":
    v = Vivo()
    sim = Sim(seed=SEMILLA, ciclo=8, fin=FIN, ritmo=RITMO, al_cerrar_dia=v.cerrar_dia)
    sim.ahora = L(date(Y, 1, 1), 0)
    print(f"INICIO semilla {SEMILLA}, {RITMO} s por hora, fin {FIN}", flush=True)
    res = sim.run()
    (OUT / "resultado_final.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    print("FIN " + json.dumps(dict(res["resumen"]), ensure_ascii=False), flush=True)
