"""Pruebas de mutación: se rompe a propósito una pieza del CRM y el arnés debe detectarlo."""
import os
import signal
import sys
from sim import Sim
from crm import model as M
from crm import interpreter as I
from decimal import Decimal

BASE = None


# Límite de tiempo por mutación (segundos). La simulación sin mutar tarda ~50 s;
# si una mutación deja el simulador colgado, eso también es un defecto detectado.
LIMITE_S = int(os.environ.get("MUT_LIMITE_S", "300"))


class _Bloqueo(Exception):
    pass


def _alarma(signum, frame):
    raise _Bloqueo()


def mut(name, patches):
    """Aplica la mutación, ejecuta el simulador y devuelve (nombre, detectada, ids).

    Se cuenta como detectada si aparece una incidencia nueva no baja, si el
    simulador se rompe con una excepción (SIM-EXCEPCION:<tipo>) o si no termina
    dentro de LIMITE_S (SIM-BLOQUEO). Así un defecto que tumba o cuelga el CRM
    queda informado en vez de parar el arnés.
    """
    orig = [(o, a, getattr(o, a)) for o, a, _ in patches]
    for o, a, f in patches:
        setattr(o, a, f)
    previo = signal.signal(signal.SIGALRM, _alarma)
    signal.alarm(LIMITE_S)
    try:
        r = Sim(seed=12, ciclo=99).run()
        ids = sorted({i["id"] for i in r["incidencias"] if i["severidad"] != "baja"} - BASE)
    except _Bloqueo:
        ids = [f"SIM-BLOQUEO (>{LIMITE_S} s)"]
    except Exception as e:  # noqa: BLE001 — cualquier caída del simulador es un defecto detectado
        ids = [f"SIM-EXCEPCION:{type(e).__name__}"]
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previo)
        for o, a, f in orig:
            setattr(o, a, f)
    return name, bool(ids), ids

o_sync, o_q, o_hp, o_add, o_conf = M.CRM.sync_offline, M.CRM.create_quote, M.CRM.hiring_profile, M.CRM.add_candidate, M.CRM.wa_confirm
o_call, o_pba = M.CRM.call, M.CRM._portfolio_by_account
o_imp, o_cr, o_gr = M.CRM.import_data, M.CRM.client_report, M.CRM.run_greetings
o_move = M.CRM.move_deal
def o_pba_bad(s, f, now, terr=None):
    g = o_pba(s, f, now, terr)
    nuevo = {}
    for k, v in g.items():  # separa las oportunidades de su cliente en un grupo aparte
        if v["deals"]:
            nuevo[("x", k)] = {"deals": v["deals"][:1], "tasks": [], "events": [], "account": None}
            v["deals"] = v["deals"][1:]
    g.update(nuevo)
    return g
def sync_bad(self, a, ops, now):
    for op in ops:
        if op["op"] == "etapa": op["version_vista"] = self.t["deals"][op["deal_id"]].get("version", 0)
    return o_sync(self, a, ops, now)
def quote_bad(self, a, d, l, now, iva=0.21):
    q = o_q(self, a, d, l, now, iva); q["total"] = q["base"] * Decimal("1.21"); return q
def add_bad(self, a, p, ref, dna, ok, now, **otros):
    c = o_add(self, a, p, ref, dna, True, now)
    c["dna"]["macrodominios"]["resultados"] += 5 if otros.get("sexo") == "H" else 0
    return c
def hp_bad(self, a, now):
    r = o_hp(self, a, now); r["territorio"] = None; return r
def conf_bad(self, user, now, cmd_id=None, cancelar=False):
    return o_conf(self, user, now, None, cancelar)
casos = [
    ("Sincronización sin control de versiones", [(M.CRM, "sync_offline", sync_bad)]),
    ("IVA sin redondeo a céntimos", [(M.CRM, "create_quote", quote_bad)]),
    ("Sin política de desconexión", [(M.CRM, "working_now", lambda s, u, n: True)]),
    ("Twin sin ausencias", [(M.CRM, "is_absent", lambda s, u, d: False)]),
    ("Sesgo por atributo protegido en candidatos", [(M.CRM, "add_candidate", add_bad)]),
    ("Perfil sin cobertura territorial", [(M.CRM, "hiring_profile", hp_bad)]),
    ("Comercial ve todas las provincias", [(M.CRM, "can_view_account", lambda s, a, acc: a["tenant_id"] == acc["tenant_id"])]),
    ("Fuga entre empresas", [(M.CRM, "can_view_account", lambda s, a, acc: True)]),
    ("Botón de WhatsApp ignorado", [(M.CRM, "wa_confirm", conf_bad)]),
    ("Horas de tarde sin convertir", [(I, "resolve_hour", lambda h, f: h)]),
    ("Reservas sin respetar festivos/ausencias", [(M.CRM, "is_absent", lambda s, u, d: False), (M.CRM, "set_holidays", lambda s, t, d: None)]),
    ("Agenda del equipo sin privacidad", [(M.CRM, "free_busy", lambda s, a, uid, de, ha: [{"inicio": e["inicio"], "fin": e["fin"], "titulo": e["titulo"]} for e in s.t["events"].values() if e["user_id"] == uid and de < e["inicio"] < ha])]),
    ("Grabar sin consentimiento", [(M.CRM, "call", lambda s, a, cid, now, dur, ok, tr=None: o_call(s, a, cid, now, dur, True, tr))]),
    ("Emails tras darse de baja", [(M.CRM, "email_inbound", lambda s, cid, now, tipo="respuesta": None)]),
    ("Asistente IA sin control de permisos", [(M.CRM, "can_view_account", lambda s, a, acc: a["tenant_id"] == acc["tenant_id"])]),
    ("Reparto que parte clientes", [(M.CRM, "_portfolio_by_account", lambda s, f, now, terr=None: o_pba_bad(s, f, now, terr))]),
    ("Presupuestos sin nivel de decisión", [(M.CRM, "_quote_policy", lambda s, a, q, now: None)]),
    ("Supresión RGPD solo en la ficha", [(M.CRM, "rgpd_erase_contact", lambda s, a, cid, now: s.t["contacts"][cid].update(nombre="[suprimido]", telefono=None))]),
    ("Importación abierta a la empresa cliente", [(M.CRM, "import_data", lambda s, a, f, now: o_imp(s, dict(a, rol="implantador_nea"), f, now))]),
    ("Felicitar sin consentimiento", [(M.CRM, "run_greetings", lambda s, t, now: [c.update(acepta_felicitaciones=True) for c in s.t["contacts"].values()] and o_gr(s, t, now))]),
    ("Venta ganada sin importe", [(M.CRM, "move_deal", lambda s, a, did, st, now, importe=None, motivo=None, origen="web":
        o_move(s, a, did, st, now, importe=importe if importe is not None or st != "ganada" or s.t["deals"][did].get("importe") else 0.01, motivo=motivo, origen=origen))]),
    ("Mando aprueba por encima de su tope", [(M.CRM, "_cubre", lambda s, u, dto, imp, mg, cfg: True)]),
    # «Twin sin medir los seguimientos fallados» es equivalente en la semilla 12: su mejora se valida con 8 años simulados (twin_eval)
    ("Twin admite sanciones", [(M.CRM, "decide_twin_alert", lambda s, a, aid, acc, nota, now: s.t["twin_alerts"][aid].setdefault("decisiones", []).append({"accion": acc}) or s.t["twin_alerts"][aid])]),
    ("Informe agregado con nombres", [(M.CRM, "codigo_usuario", lambda s, uid: s.t["users"][uid]["nombre"])]),
    ("Informe de cliente sin control de acceso", [(M.CRM, "client_report", lambda s, a, aid, now: o_cr(s, s.t["users"][s.t["accounts"][aid]["owner_id"]], aid, now))]),
]
if __name__ == "__main__" and len(sys.argv) > 1:  # una sola mutación (para ejecutar en paralelo)
    import json
    i = int(sys.argv[1])
    if i < 0:
        base = sorted({x["id"] for x in Sim(seed=12, ciclo=99).run()["incidencias"] if x["severidad"] != "baja"})
        print(json.dumps({"base": base}))
    else:
        BASE = set(json.loads(open(sys.argv[2]).read())["base"])
        n, p = casos[i]
        name, ok, ids = mut(n, p)
        print(json.dumps({"nombre": name, "detectada": ok, "ids": ids}, ensure_ascii=False))
elif __name__ == "__main__":
    BASE = {i["id"] for i in Sim(seed=12, ciclo=99).run()["incidencias"] if i["severidad"] != "baja"}
    print("Línea base (sin mutar):", sorted(BASE) or "limpia")
    det = 0
    for n, p in casos:
        name, ok, ids = mut(n, p)
        det += ok
        print(f"{'✔ detectada' if ok else '✘ NO detectada':15} {name:45} {', '.join(ids[:4])}")
    print(f"\nPuntuación de mutación: {det}/{len(casos)}")
