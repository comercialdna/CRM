"""Modelo de referencia del CRM Comercial DNA (lógica de negocio, sin UI).

Implementa la especificación técnica para validarla con el arnés de pruebas
antes del desarrollo productivo. Todo en memoria; el reloj lo pasa el llamador.
"""
from __future__ import annotations

import heapq
import itertools
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import interpreter

UTC = timezone.utc
VERSION = "0.1"


class CRMError(Exception):
    pass


class PermissionDenied(CRMError):
    pass


class NotFound(CRMError):
    pass


class FeatureNotInPlan(CRMError):
    pass


PLAN_FEATURES = {"basico": {"crm", "calendar", "calendar_sync", "whatsapp_texto", "okr_equipo"}}
PLAN_FEATURES["pro"] = PLAN_FEATURES["basico"] | {
    "whatsapp_audio", "whatsapp_clientes", "okr_individual", "twin_informes"}
PLAN_FEATURES["premium"] = PLAN_FEATURES["pro"] | {"okr_auto", "twin_alertas", "llamadas"}

STAGES = ["nuevo", "contactado", "cualificado", "reunion", "propuesta", "negociacion", "ganada", "perdida"]
STAGE_TYPE = {s: ("ganada" if s == "ganada" else "perdida" if s == "perdida" else "abierta") for s in STAGES}
CONTACT_TYPES = {"llamada", "whatsapp", "email", "reunion", "visita"}

# Capacidades implementadas (las usa el arnés para el benchmark con otros CRM)
CAPABILITIES = {
    "multiempresa", "roles_territorios", "embudo", "actividades", "tareas", "calendario_alarmas",
    "sync_google_microsoft", "whatsapp_texto", "whatsapp_audio_ia", "confirmacion_ia", "okr",
    "kr_automaticos", "perfil_dna", "twin_alertas", "twin_informes", "planes_niveles", "auditoria",
}


class CRM:
    def __init__(self):
        self.t = defaultdict(dict)
        self._ids = itertools.count(1)
        self.audit = []
        self.outbox = []
        self.act_by_user = defaultdict(list)
        self.act_by_deal = defaultdict(list)
        self.tasks_by_deal = defaultdict(list)
        self._alarm_heap = []
        self.last_inbound = {}

    # ------------------------------------------------------------ utilidades
    def _new(self, kind, **kw):
        rec = {"id": next(self._ids), **kw}
        self.t[kind][rec["id"]] = rec
        return rec

    def _get(self, kind, id_):
        try:
            return self.t[kind][id_]
        except KeyError:
            raise NotFound(f"{kind} {id_}") from None

    def _audit(self, actor, accion, entidad, rec, now):
        self.audit.append({"tenant_id": rec.get("tenant_id"), "user_id": actor["id"] if actor else None,
                           "accion": accion, "entidad": entidad, "entidad_id": rec["id"], "ts": now})

    def tz(self, tenant_id):
        return ZoneInfo(self.t["tenants"][tenant_id]["tz"])

    def local(self, tenant_id, dt_utc):
        return dt_utc.astimezone(self.tz(tenant_id))

    def has(self, tenant_id, feature):
        return feature in PLAN_FEATURES[self.t["tenants"][tenant_id]["plan"]]

    def require(self, tenant_id, feature):
        if not self.has(tenant_id, feature):
            raise FeatureNotInPlan(feature)

    def _send(self, tenant_id, user_id, canal, texto, now, tipo="aviso", phone=None):
        self.outbox.append({"tenant_id": tenant_id, "user_id": user_id, "canal": canal, "texto": texto,
                            "ts": now, "tipo": tipo, "phone": phone})

    # ------------------------------------------------------ empresas/usuarios
    def create_tenant(self, nombre, plan, wa_number, tz="Europe/Madrid"):
        return self._new("tenants", nombre=nombre, plan=plan, tz=tz, wa_number=wa_number)

    def set_plan(self, tenant_id, plan):
        self.t["tenants"][tenant_id]["plan"] = plan

    def add_territory(self, tenant_id, nombre):
        return self._new("territories", tenant_id=tenant_id, nombre=nombre)

    def add_user(self, tenant_id, nombre, rol, now, movil=None, territory_ids=(), manager_id=None):
        return self._new("users", tenant_id=tenant_id, nombre=nombre, rol=rol, movil=movil,
                         territory_ids=set(territory_ids), manager_id=manager_id, activo=True, alta=now)

    def deactivate_user(self, actor, user_id, now):
        u = self._get("users", user_id)
        self._same_tenant(actor, u)
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("baja")
        u["activo"] = False
        u["baja"] = now
        for p in list(self.t["dna_profiles"].values()):  # RGPD: borrado del perfil DNA
            if p["user_id"] == user_id:
                del self.t["dna_profiles"][p["id"]]
        self._audit(actor, "baja", "users", u, now)

    def _same_tenant(self, actor, rec):
        if actor["tenant_id"] != rec["tenant_id"]:
            raise PermissionDenied("tenant")

    def _team(self, manager):
        out, frontier = set(), {manager["id"]}
        while frontier:
            nxt = {u["id"] for u in self.t["users"].values() if u["manager_id"] in frontier}
            nxt -= out
            out |= nxt
            frontier = nxt
        return out

    def can_view_account(self, actor, acc):
        if actor["tenant_id"] != acc["tenant_id"] or not actor["activo"]:
            return False
        if actor["rol"] in ("admin_empresa", "director"):
            return True
        if actor["rol"] == "responsable":
            return (acc["owner_id"] == actor["id"] or acc["owner_id"] in self._team(actor)
                    or acc["territory_id"] in actor["territory_ids"])
        return acc["territory_id"] in actor["territory_ids"] or acc["owner_id"] == actor["id"]

    # ------------------------------------------------------ cuentas y ventas
    def create_account(self, actor, nombre, territory_id, now, cif=None, origen="prospeccion"):
        self.require(actor["tenant_id"], "crm")
        if actor["rol"] == "comercial" and territory_id not in actor["territory_ids"]:
            raise PermissionDenied("territorio")
        acc = self._new("accounts", tenant_id=actor["tenant_id"], nombre=nombre, cif=cif,
                        territory_id=territory_id, owner_id=actor["id"], origen=origen, creado=now)
        self._audit(actor, "crear", "accounts", acc, now)
        return acc

    def get_account(self, actor, id_):
        acc = self._get("accounts", id_)
        if not self.can_view_account(actor, acc):
            raise PermissionDenied("cuenta")
        return acc

    def visible_accounts(self, actor):
        return [a for a in self.t["accounts"].values() if self.can_view_account(actor, a)]

    def create_contact(self, actor, account_id, nombre, now, telefono=None):
        acc = self.get_account(actor, account_id)
        c = self._new("contacts", tenant_id=acc["tenant_id"], account_id=acc["id"], nombre=nombre,
                      telefono=telefono, creado=now)
        self._audit(actor, "crear", "contacts", c, now)
        return c

    def visible_contacts(self, actor):
        return [c for c in self.t["contacts"].values()
                if c["tenant_id"] == actor["tenant_id"]
                and self.can_view_account(actor, self.t["accounts"][c["account_id"]])]

    def create_deal(self, actor, account_id, importe, now, producto=""):
        acc = self.get_account(actor, account_id)
        d = self._new("deals", tenant_id=acc["tenant_id"], account_id=acc["id"], owner_id=actor["id"],
                      stage="nuevo", importe=importe, producto=producto, creado=now, cierre=None,
                      motivo=None, historial=[("nuevo", now)])
        self._audit(actor, "crear", "deals", d, now)
        return d

    def get_deal(self, actor, deal_id):
        d = self._get("deals", deal_id)
        self.get_account(actor, d["account_id"])
        return d

    def move_deal(self, actor, deal_id, stage, now, importe=None, motivo=None, origen="web"):
        d = self.get_deal(actor, deal_id)
        if STAGE_TYPE[d["stage"]] != "abierta":
            raise CRMError("oportunidad cerrada")
        if stage == "perdida" and not motivo:
            raise CRMError("motivo de pérdida obligatorio")
        d["stage"] = stage
        d["historial"].append((stage, now))
        if importe is not None:
            d["importe"] = importe
        if STAGE_TYPE[stage] != "abierta":
            d["cierre"] = now
            d["motivo"] = motivo
        self.log_activity(actor, "cambio_etapa", now, account_id=d["account_id"], deal_id=d["id"],
                          origen=origen, resumen=stage)
        self._audit(actor, "etapa", "deals", d, now)
        return d

    def log_activity(self, actor, tipo, now, account_id=None, deal_id=None, contact_id=None,
                     origen="web", resumen=""):
        if account_id:
            self.get_account(actor, account_id)
        a = self._new("activities", tenant_id=actor["tenant_id"], user_id=actor["id"], tipo=tipo,
                      account_id=account_id, deal_id=deal_id, contact_id=contact_id, origen=origen,
                      resumen=resumen, ts=now)
        self.act_by_user[actor["id"]].append(a)
        if deal_id:
            self.act_by_deal[deal_id].append(a)
        return a

    def create_task(self, actor, titulo, vence, now, deal_id=None, account_id=None, origen="web"):
        if account_id:
            self.get_account(actor, account_id)
        tk = self._new("tasks", tenant_id=actor["tenant_id"], user_id=actor["id"], titulo=titulo,
                       vence=vence, estado="pendiente", deal_id=deal_id, account_id=account_id,
                       creado=now, origen=origen)
        if deal_id:
            self.tasks_by_deal[deal_id].append(tk)
        self._audit(actor, "crear", "tasks", tk, now)
        return tk

    def complete_task(self, actor, task_id, now):
        tk = self._get("tasks", task_id)
        self._same_tenant(actor, tk)
        tk["estado"] = "hecha"
        tk["hecha"] = now

    # -------------------------------------------------------------- agenda
    def create_event(self, actor, titulo, inicio_local, minutos, now, alarmas=(15,), canales=("push",),
                     contact_id=None, deal_id=None, origen="web"):
        self.require(actor["tenant_id"], "calendar")
        inicio = inicio_local.replace(tzinfo=self.tz(actor["tenant_id"])).astimezone(UTC)
        ev = self._new("events", tenant_id=actor["tenant_id"], user_id=actor["id"], titulo=titulo,
                       inicio=inicio, fin=inicio + timedelta(minutes=minutos), contact_id=contact_id,
                       deal_id=deal_id, canales=list(canales), origen=origen, creado=now,
                       alarmas=[{"min": m, "enviada": None} for m in alarmas])
        for i, al in enumerate(ev["alarmas"]):
            heapq.heappush(self._alarm_heap, (inicio - timedelta(minutes=al["min"]), ev["id"], i))
        self._audit(actor, "crear", "events", ev, now)
        return ev

    def run_alarms(self, now):
        while self._alarm_heap and self._alarm_heap[0][0] <= now:
            _, ev_id, i = heapq.heappop(self._alarm_heap)
            ev = self.t["events"].get(ev_id)
            if not ev or ev["alarmas"][i]["enviada"]:
                continue
            ev["alarmas"][i]["enviada"] = now
            loc = self.local(ev["tenant_id"], ev["inicio"])
            for canal in ev["canales"]:
                self._send(ev["tenant_id"], ev["user_id"], canal,
                           f"Recordatorio: {ev['titulo']} a las {loc:%H:%M}", now, tipo="alarma")

    # ------------------------------------------------------------ WhatsApp
    def _tenant_by_number(self, wa_number):
        for t in self.t["tenants"].values():
            if t["wa_number"] == wa_number:
                return t
        raise NotFound("número de WhatsApp")

    def _reply(self, tenant, phone, texto, now, user=None):
        self._send(tenant["id"], user["id"] if user else None, "whatsapp", texto, now, tipo="respuesta",
                   phone=phone)
        return texto

    def wa_inbound(self, wa_number, from_phone, now, text=None, audio=None):
        tenant = self._tenant_by_number(wa_number)
        user = next((u for u in self.t["users"].values() if u["tenant_id"] == tenant["id"]
                     and u["movil"] == from_phone and u["activo"]), None)
        if user is None:
            return {"estado": "desconocido", "respuesta": self._reply(tenant, from_phone,
                                                                      "Número no registrado en el CRM.", now)}
        self.last_inbound[(tenant["id"], from_phone)] = now
        if audio is not None:
            self.require(tenant["id"], "whatsapp_audio")
            text = audio["transcripcion"]  # el motor de voz devuelve la transcripción
        else:
            self.require(tenant["id"], "whatsapp_texto")
        low = text.strip().lower().rstrip(".!")
        if low in ("sí", "si", "confirmar", "sí, confirmar", "ok"):
            return self.wa_confirm(user, now)
        if low.isdigit():
            return self.wa_choose(user, int(low), now)
        acciones = interpreter.interpret(self, user, text, now)
        pend = [a for a in acciones if a.get("candidatos")]
        cmd = self._new("ai_commands", tenant_id=tenant["id"], user_id=user["id"], texto=text,
                        acciones=acciones, estado="aclaracion" if pend else "pendiente", creado=now,
                        origen="whatsapp_audio" if audio is not None else "whatsapp_texto")
        if pend:
            opts = "; ".join(f"{i + 1}) {c['etiqueta']}" for i, c in enumerate(pend[0]["candidatos"]))
            resp = f"Hay varias coincidencias para «{pend[0]['nombre']}»: {opts}. Responde con el número."
        elif not acciones:
            cmd["estado"] = "vacio"
            resp = "No he entendido ninguna acción. ¿Puedes reformularlo?"
        else:
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(a) for a in acciones)
        self._reply(tenant, from_phone, resp, now, user)
        return {"estado": cmd["estado"], "cmd": cmd, "respuesta": resp}

    def _last_cmd(self, user, estados):
        cmds = [c for c in self.t["ai_commands"].values() if c["user_id"] == user["id"] and c["estado"] in estados]
        return max(cmds, key=lambda c: c["id"]) if cmds else None

    def wa_choose(self, user, n, now):
        tenant = self.t["tenants"][user["tenant_id"]]
        cmd = self._last_cmd(user, {"aclaracion"})
        if not cmd:
            return {"estado": "sin_pendiente", "respuesta": self._reply(tenant, user["movil"], "No hay nada que elegir.", now, user)}
        a = next(a for a in cmd["acciones"] if a.get("candidatos"))
        if not 1 <= n <= len(a["candidatos"]):
            return {"estado": "aclaracion", "respuesta": self._reply(tenant, user["movil"], "Opción no válida.", now, user)}
        interpreter.apply_choice(a, a["candidatos"][n - 1])
        if not any(x.get("candidatos") for x in cmd["acciones"]):
            cmd["estado"] = "pendiente"
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(x) for x in cmd["acciones"])
        else:
            resp = "Elige la siguiente opción."
        return {"estado": cmd["estado"], "cmd": cmd, "respuesta": self._reply(tenant, user["movil"], resp, now, user)}

    def wa_confirm(self, user, now):
        tenant = self.t["tenants"][user["tenant_id"]]
        cmd = self._last_cmd(user, {"pendiente"})
        if not cmd:
            return {"estado": "sin_pendiente",
                    "respuesta": self._reply(tenant, user["movil"], "No hay acciones pendientes.", now, user)}
        for a in cmd["acciones"]:
            interpreter.execute(self, user, a, now, cmd["origen"])
        cmd["estado"] = "confirmado"
        cmd["confirmado"] = now
        return {"estado": "confirmado", "cmd": cmd,
                "respuesta": self._reply(tenant, user["movil"], "CRM actualizado.", now, user)}

    # ----------------------------------------------------------------- OKR
    def create_objective(self, actor, nivel, titulo, inicio, fin, owner_id=None, parent_id=None):
        self.require(actor["tenant_id"], "okr_individual" if nivel == "individual" else "okr_equipo")
        return self._new("objectives", tenant_id=actor["tenant_id"], nivel=nivel, titulo=titulo,
                         inicio=inicio, fin=fin, owner_id=owner_id or actor["id"], parent_id=parent_id)

    def add_kr(self, actor, objective_id, titulo, metrica, objetivo, auto=False):
        if auto:
            self.require(actor["tenant_id"], "okr_auto")
        o = self._get("objectives", objective_id)
        self._same_tenant(actor, o)
        return self._new("key_results", tenant_id=o["tenant_id"], objective_id=o["id"], titulo=titulo,
                         metrica=metrica, objetivo=objetivo, auto=auto, valor=0.0)

    def _scope_users(self, o):
        if o["nivel"] == "individual":
            return {o["owner_id"]}
        return {u["id"] for u in self.t["users"].values() if u["tenant_id"] == o["tenant_id"]}

    def recompute_krs(self, tenant_id):
        tz = self.tz(tenant_id)
        for kr in self.t["key_results"].values():
            if kr["tenant_id"] != tenant_id or not kr["auto"]:
                continue
            o = self.t["objectives"][kr["objective_id"]]
            users = self._scope_users(o)

            def in_period(dt):
                return dt is not None and o["inicio"] <= dt.astimezone(tz).date() <= o["fin"]

            deals = [d for d in self.t["deals"].values() if d["tenant_id"] == tenant_id and d["owner_id"] in users]
            won = [d for d in deals if d["stage"] == "ganada" and in_period(d["cierre"])]
            if kr["metrica"] == "ventas_importe":
                kr["valor"] = float(sum(d["importe"] for d in won))
            elif kr["metrica"] == "clientes_nuevos":
                kr["valor"] = float(len({d["account_id"] for d in won}))
            elif kr["metrica"] == "conversion_propuestas":
                closed = [d for d in deals if in_period(d["cierre"])
                          and any(s == "propuesta" for s, _ in d["historial"])]
                w = sum(1 for d in closed if d["stage"] == "ganada")
                kr["valor"] = w / len(closed) if closed else 0.0

    # ---------------------------------------------------------- DNA y Twin
    def link_dna(self, actor, user_id, perfil, now):
        u = self._get("users", user_id)
        self._same_tenant(actor, u)
        for p in list(self.t["dna_profiles"].values()):
            if p["user_id"] == user_id:
                del self.t["dna_profiles"][p["id"]]
        p = self._new("dna_profiles", tenant_id=u["tenant_id"], user_id=user_id, datos=perfil, sync=now)
        self._recalc_expectations(u)
        return p

    def dna_of(self, user_id):
        return next((p for p in self.t["dna_profiles"].values() if p["user_id"] == user_id), None)

    def _recalc_expectations(self, u):
        p = self.dna_of(u["id"])["datos"]["macrodominios"]
        u["expectativas"] = {
            "contactos_semana": 15 + 0.2 * p["prospeccion"],
            "visitas_mes": 6 + 0.08 * p["relacion"],
            "seguimiento_5d_pct": 0.9,
            "proxima_accion_pct": 0.95,
        }

    UMBRAL = {"contactos_semana": 0.3, "visitas_mes": 0.35, "seguimiento_5d_pct": 0.25, "proxima_accion_pct": 0.2}

    def twin_indicators(self, user, now):
        start = now - timedelta(days=30)
        acts = [a for a in self.act_by_user[user["id"]] if start <= a["ts"] <= now]
        contactos = sum(1 for a in acts if a["tipo"] in ("llamada", "whatsapp", "email"))
        visitas = sum(1 for a in acts if a["tipo"] == "visita")
        deals = [d for d in self.t["deals"].values() if d["owner_id"] == user["id"]]
        prop, ok = 0, 0
        for d in deals:
            t_prop = next((ts for s, ts in d["historial"] if s == "propuesta"), None)
            if t_prop is None or not (now - timedelta(days=35) <= t_prop <= now - timedelta(days=5)):
                continue
            prop += 1
            if any(a["tipo"] in CONTACT_TYPES and t_prop < a["ts"] <= t_prop + timedelta(days=5)
                   for a in self.act_by_deal[d["id"]]):
                ok += 1
        abiertas = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"]
        con_accion = sum(1 for d in abiertas if any(t["deal_id"] == d["id"] and t["estado"] == "pendiente"
                                                     for t in self._tasks_by_deal(d["id"])))
        return {"contactos_semana": contactos / 30 * 7, "visitas_mes": visitas,
                "seguimiento_5d_pct": ok / prop if prop else None,
                "proxima_accion_pct": con_accion / len(abiertas) if abiertas else None}

    def _tasks_by_deal(self, deal_id):
        return self.tasks_by_deal[deal_id]

    def twin_daily(self, tenant_id, now):
        if not self.has(tenant_id, "twin_informes"):
            return
        alerts_on = self.has(tenant_id, "twin_alertas")
        for u in list(self.t["users"].values()):
            if u["tenant_id"] != tenant_id or u["rol"] != "comercial" or not u["activo"] or not self.dna_of(u["id"]):
                continue
            real = self.twin_indicators(u, now)
            self._new("twin_snapshots", tenant_id=tenant_id, user_id=u["id"], ts=now, indicadores=real)
            if not alerts_on:
                continue
            for ind, exp in u["expectativas"].items():
                val = real[ind]
                if val is None:
                    continue
                abierta = next((a for a in self.t["twin_alerts"].values() if a["user_id"] == u["id"]
                                and a["indicador"] == ind and a["estado"] == "abierta"), None)
                if val < exp * (1 - self.UMBRAL[ind]):
                    if not abierta:
                        claves = self.dna_of(u["id"])["datos"]["motivacion"]
                        self._new("twin_alerts", tenant_id=tenant_id, user_id=u["id"], responsable_id=u["manager_id"],
                                  indicador=ind, esperado=exp, real=val, estado="abierta", creado=now,
                                  propuesta=f"Plantear un reto a corto plazo sobre {ind}; motivadores: {', '.join(claves)}")
                elif abierta:
                    abierta["estado"] = "resuelta"
                    abierta["resuelta"] = now

    def set_report_settings(self, actor, frecuencias, canales=("email",)):
        return self._new("twin_report_settings", tenant_id=actor["tenant_id"], responsable_id=actor["id"],
                         frecuencias=set(frecuencias), canales=list(canales))

    def run_reports(self, tenant_id, now):
        if not self.has(tenant_id, "twin_informes"):
            return
        loc = self.local(tenant_id, now)
        for s in self.t["twin_report_settings"].values():
            if s["tenant_id"] != tenant_id:
                continue
            due = []
            if "semanal" in s["frecuencias"] and loc.weekday() == 0 and loc.hour == 8:
                due.append("semanal")
            if "mensual" in s["frecuencias"] and loc.day == 1 and loc.hour == 8:
                due.append("mensual")
            for f in due:
                rep = self._new("twin_reports", tenant_id=tenant_id, responsable_id=s["responsable_id"],
                                frecuencia=f, ts=now)
                for c in s["canales"]:
                    self._send(tenant_id, s["responsable_id"], c, f"Informe {f} del Twin", now, tipo="informe")
