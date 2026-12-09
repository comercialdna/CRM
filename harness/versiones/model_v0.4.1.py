"""Modelo de referencia del CRM Comercial DNA (lógica de negocio, sin UI).

Implementa la especificación técnica para validarla con el arnés de pruebas
antes del desarrollo productivo. Todo en memoria; el reloj lo pasa el llamador.
"""
from __future__ import annotations

import heapq
import itertools
import math
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import interpreter

UTC = timezone.utc
VERSION = "0.4"


class CRMError(Exception):
    pass


class PermissionDenied(CRMError):
    pass


class NotFound(CRMError):
    pass


class FeatureNotInPlan(CRMError):
    pass


PLAN_FEATURES = {"basico": {"crm", "calendar", "calendar_sync", "whatsapp_texto", "okr_equipo", "tablero_equipo"}}
PLAN_FEATURES["pro"] = PLAN_FEATURES["basico"] | {
    "whatsapp_audio", "whatsapp_clientes", "okr_individual", "twin_informes", "automatizaciones"}
PLAN_FEATURES["premium"] = PLAN_FEATURES["pro"] | {"okr_auto", "twin_alertas", "llamadas"}

STAGES = ["nuevo", "contactado", "cualificado", "reunion", "propuesta", "negociacion", "ganada", "perdida"]
STAGE_TYPE = {s: ("ganada" if s == "ganada" else "perdida" if s == "perdida" else "abierta") for s in STAGES}
CONTACT_TYPES = {"llamada", "whatsapp", "email", "reunion", "visita"}

# Capacidades implementadas (las usa el arnés para el benchmark con otros CRM)
CAPABILITIES = {
    "multiempresa", "roles_territorios", "embudo", "actividades", "tareas", "calendario_alarmas",
    "sync_google_microsoft", "whatsapp_texto", "whatsapp_audio_ia", "confirmacion_ia", "okr",
    "kr_automaticos", "perfil_dna", "twin_alertas", "twin_informes", "planes_niveles", "auditoria",
    # v0.2
    "bandeja_whatsapp_clientes", "deteccion_duplicados", "captura_leads_web", "rgpd_supresion", "ausencias",
    # v0.3
    "tablero_equipo", "automatizaciones",
    # v0.4
    "importacion", "prevision_ventas", "desconexion_digital",
}
NO_URGENTES = {"sla", "lead_sla", "traspaso", "informe", "duplicado", "bandeja"}
HORARIO = (8, 20)  # franja laboral para avisos no urgentes (derecho a la desconexión, LOPDGDD art. 88)
PROB_ETAPA = {"nuevo": 0.1, "contactado": 0.2, "cualificado": 0.35, "reunion": 0.5, "propuesta": 0.65, "negociacion": 0.8}
# Tablero de equipo (tipo Trello): columnas = (id, rol de equipo responsable, etapas del embudo que contiene)
TEAM_TEMPLATES = {
    "ciclo_completo": [("prospeccion", "cazador", {"nuevo", "contactado"}),
                       ("diagnostico", "consultor", {"cualificado", "reunion"}),
                       ("cierre", "closer", {"propuesta", "negociacion"}),
                       ("cuenta_activa", "granjero", {"ganada"})],
    "calle_backoffice": [("visita", "calle", {"nuevo", "contactado", "cualificado"}),
                         ("preparar_oferta", "backoffice", {"reunion"}),
                         ("presentar", "calle", {"propuesta", "negociacion"}),
                         ("tramitacion", "backoffice", {"ganada"})],
}
SLA_DIAS = {"prospeccion": 15, "diagnostico": 15, "cierre": 20, "cuenta_activa": 7,
            "visita": 15, "preparar_oferta": 5, "presentar": 20, "tramitacion": 5}
CMD_TTL = timedelta(hours=24)          # una orden de WhatsApp caduca a las 24 h
CONFIRM_TEXT_WINDOW = timedelta(minutes=30)  # «Sí» escrito solo vale para la última orden reciente
WA_SESSION = timedelta(hours=24)       # ventana de servicio de WhatsApp (fuera: plantilla aprobada)


class CRM:
    WA_BUTTONS = True  # las confirmaciones llevan botones con el id de la orden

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
        self.holidays = defaultdict(set)
        self.deferred = []  # avisos retenidos hasta el siguiente momento laborable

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

    def _send(self, tenant_id, user_id, canal, texto, now, tipo="aviso", phone=None, ref=None):
        msg = {"tenant_id": tenant_id, "user_id": user_id, "canal": canal, "texto": texto,
               "ts": now, "tipo": tipo, "phone": phone, "ref": ref}
        u = self.t["users"].get(user_id) if user_id else None
        if u and tipo in NO_URGENTES and not self.working_now(u, now):
            msg["retenido_desde"] = now
            self.deferred.append(msg)
            return
        self.outbox.append(msg)

    def working_now(self, u, now):
        loc = self.local(u["tenant_id"], now)
        return (loc.weekday() < 5 and loc.date() not in self.holidays[u["tenant_id"]]
                and not self.is_absent(u, loc.date()) and HORARIO[0] <= loc.hour < HORARIO[1])

    def flush_deferred(self, now):
        keep = []
        for m in self.deferred:
            u = self.t["users"][m["user_id"]]
            if self.working_now(u, now):
                m["ts"] = now
                self.outbox.append(m)
            else:
                keep.append(m)
        self.deferred = keep

    def business_deadline(self, u, start, minutes):
        """Suma minutos de horario laboral del usuario (SLA justos): fuera de horario, salta al inicio de la jornada."""
        t, left = start, minutes
        while left > 0:
            loc = self.local(u["tenant_id"], t)
            if self.working_now(u, t):
                fin = loc.replace(hour=HORARIO[1], minute=0, second=0, microsecond=0)
                step = min(left, (fin - loc).total_seconds() / 60)
                t += timedelta(minutes=step)
                left -= step
            else:
                t = (loc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)).astimezone(UTC)
        return t

    # ------------------------------------------------------ empresas/usuarios
    def create_tenant(self, nombre, plan, wa_number, tz="Europe/Madrid"):
        return self._new("tenants", nombre=nombre, plan=plan, tz=tz, wa_number=wa_number)

    def set_plan(self, tenant_id, plan):
        self.t["tenants"][tenant_id]["plan"] = plan

    def add_territory(self, tenant_id, nombre):
        return self._new("territories", tenant_id=tenant_id, nombre=nombre)

    def add_user(self, tenant_id, nombre, rol, now, movil=None, territory_ids=(), manager_id=None):
        return self._new("users", tenant_id=tenant_id, nombre=nombre, rol=rol, movil=movil,
                         territory_ids=set(territory_ids), manager_id=manager_id, activo=True, alta=now,
                         prefs={"canales_alarma": ("push",)}, ausencias=[])

    def set_user_prefs(self, user, canales_alarma=None):
        if canales_alarma:
            user["prefs"]["canales_alarma"] = tuple(canales_alarma)

    def set_absence(self, user, desde, hasta, motivo):
        user["ausencias"].append((desde, hasta, motivo))

    def set_holidays(self, tenant_id, dias):
        self.holidays[tenant_id] |= set(dias)

    def is_absent(self, user, d):
        return any(a <= d <= b for a, b, _ in user["ausencias"])

    def deactivate_user(self, actor, user_id, now, reasignar_a=None):
        u = self._get("users", user_id)
        self._same_tenant(actor, u)
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("baja")
        if self._open_items(user_id, now) and reasignar_a is None:
            raise CRMError("El usuario tiene cartera abierta: indica a quién reasignarla")
        if reasignar_a is not None:
            self.reassign_portfolio(actor, user_id, reasignar_a, now)
        u["activo"] = False
        u["baja"] = now
        for p in list(self.t["dna_profiles"].values()):  # RGPD: borrado del perfil DNA
            if p["user_id"] == user_id:
                del self.t["dna_profiles"][p["id"]]
        self._audit(actor, "baja", "users", u, now)

    def _open_items(self, user_id, now):
        deals = [d for d in self.t["deals"].values() if d["owner_id"] == user_id and STAGE_TYPE[d["stage"]] == "abierta"]
        tasks = [t for t in self.t["tasks"].values() if t["user_id"] == user_id and t["estado"] == "pendiente"]
        evs = [e for e in self.t["events"].values() if e["user_id"] == user_id and e["inicio"] > now]
        accs = [a for a in self.t["accounts"].values() if a["owner_id"] == user_id]
        return deals + tasks + evs + accs and (deals, tasks, evs, accs)

    def reassign_portfolio(self, actor, from_id, to_id, now):
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("reasignar")
        src, dst = self._get("users", from_id), self._get("users", to_id)
        self._same_tenant(actor, src)
        self._same_tenant(actor, dst)
        items = self._open_items(from_id, now) or ([], [], [], [])
        deals, tasks, evs, accs = items
        for d in deals:
            d["owner_id"] = to_id
            d["heredado_de"] = from_id
        for t in tasks:
            t["user_id"] = to_id
        for e in evs:
            e["user_id"] = to_id
        for a in accs:
            a["owner_id"] = to_id
        self._send(dst["tenant_id"], to_id, "push", f"Has recibido la cartera de {src['nombre']}: "
                   f"{len(deals)} oportunidades, {len(tasks)} tareas y {len(evs)} citas", now)
        self.audit.append({"tenant_id": src["tenant_id"], "user_id": actor["id"], "accion": "reasignar",
                           "entidad": "users", "entidad_id": from_id, "ts": now, "a": to_id})
        return {"oportunidades": len(deals), "tareas": len(tasks), "citas": len(evs), "clientes": len(accs)}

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
        dup = next((a for a in self.t["accounts"].values() if cif and a["tenant_id"] == actor["tenant_id"]
                    and a["cif"] == cif), None)
        acc = self._new("accounts", tenant_id=actor["tenant_id"], nombre=nombre, cif=cif,
                        territory_id=territory_id, owner_id=actor["id"], origen=origen, creado=now,
                        posible_duplicado=dup["id"] if dup else None)
        if dup:  # aviso a ambos propietarios y a dirección; la fusión la decide una persona
            for uid in {dup["owner_id"], actor["id"], actor.get("manager_id")} - {None}:
                self._send(actor["tenant_id"], uid, "push", f"Posible duplicado: {nombre} ({cif})", now, tipo="duplicado")
        self._audit(actor, "crear", "accounts", acc, now)
        return acc

    def web_lead(self, tenant_id, nombre, provincia, contacto, telefono, now, cif=None):
        """Lead de formulario web: se asigna al comercial activo y presente de la provincia; si no, a dirección."""
        terr = next((t for t in self.t["territories"].values() if t["tenant_id"] == tenant_id and t["nombre"] == provincia), None)
        today = self.local(tenant_id, now).date()
        cands = [u for u in self.t["users"].values() if u["tenant_id"] == tenant_id and u["activo"] and u["rol"] == "comercial"
                 and terr and terr["id"] in u["territory_ids"] and not self.is_absent(u, today)]
        owner = cands[0] if cands else next(u for u in self.t["users"].values() if u["tenant_id"] == tenant_id
                                            and u["activo"] and u["rol"] in ("director", "admin_empresa"))
        acc = self.create_account(owner, nombre, terr["id"] if terr else None, now, cif=cif, origen="web") \
            if owner["rol"] == "comercial" else self._new("accounts", tenant_id=tenant_id, nombre=nombre, cif=cif,
                                                          territory_id=terr["id"] if terr else None, owner_id=owner["id"],
                                                          origen="web", creado=now, posible_duplicado=None)
        con = self._new("contacts", tenant_id=tenant_id, account_id=acc["id"], nombre=contacto, telefono=telefono, creado=now)
        deal = self._new("deals", tenant_id=tenant_id, account_id=acc["id"], owner_id=owner["id"], stage="nuevo",
                         importe=0, producto="", creado=now, cierre=None, motivo=None, historial=[("nuevo", now)],
                         equipo=[owner["id"]])
        self._board_sync(deal, owner, now)
        for canal in ("push",) + (("whatsapp",) if "whatsapp" in owner["prefs"]["canales_alarma"] else ()):
            self._wa_or_push(owner, canal, f"Nuevo lead web: {nombre} ({provincia}). Contacta en menos de 2 h.", now, "lead")
        return {"account": acc, "contact": con, "deal": deal, "owner_id": owner["id"]}

    def rgpd_erase_contact(self, actor, contact_id, now):
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("rgpd")
        con = self._get("contacts", contact_id)
        self._same_tenant(actor, con)
        con.update(nombre="[suprimido]", telefono=None, suprimido=now)
        for m in self.t["wa_inbox"].values():
            if m.get("contact_id") == contact_id:
                m.update(texto="[suprimido]", phone=None)
        self._audit(actor, "rgpd_supresion", "contacts", con, now)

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
                      motivo=None, historial=[("nuevo", now)], equipo=[actor["id"]])
        self._audit(actor, "crear", "deals", d, now)
        self._board_sync(d, actor, now)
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
        self._board_sync(d, actor, now)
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

    # ------------------------------------------------------ importación
    def import_data(self, actor, filas, now):
        """Importa clientes, contactos, oportunidades e histórico (Excel/otro CRM). Informe de resultado."""
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("importar")
        tid = actor["tenant_id"]
        terr = {t["nombre"]: t for t in self.t["territories"].values() if t["tenant_id"] == tid}
        users = {u["nombre"]: u for u in self.t["users"].values() if u["tenant_id"] == tid}
        cifs = {a["cif"]: a for a in self.t["accounts"].values() if a["tenant_id"] == tid and a["cif"]}
        res = {"clientes": 0, "duplicados": 0, "oportunidades": 0, "actividades": 0, "errores": []}
        for i, f in enumerate(filas, 1):
            if f.get("provincia") not in terr or f.get("comercial") not in users:
                res["errores"].append((i, "provincia o comercial desconocido"))
                continue
            owner = users[f["comercial"]]
            if f.get("cif") in cifs:
                acc = cifs[f["cif"]]
                res["duplicados"] += 1
            else:
                acc = self._new("accounts", tenant_id=tid, nombre=f["nombre"], cif=f.get("cif"),
                                territory_id=terr[f["provincia"]]["id"], owner_id=owner["id"], origen="importacion",
                                creado=f.get("creado", now), posible_duplicado=None)
                if f.get("cif"):
                    cifs[f["cif"]] = acc
                res["clientes"] += 1
                if f.get("contacto"):
                    self._new("contacts", tenant_id=tid, account_id=acc["id"], nombre=f["contacto"],
                              telefono=f.get("telefono"), creado=f.get("creado", now))
            for o in f.get("oportunidades", []):
                hist = [(st, ts) for st, ts in o["historial"]]
                d = self._new("deals", tenant_id=tid, account_id=acc["id"], owner_id=owner["id"], stage=hist[-1][0],
                              importe=o["importe"], producto="", creado=hist[0][1], historial=hist,
                              cierre=hist[-1][1] if hist[-1][0] in ("ganada", "perdida") else None,
                              motivo=o.get("motivo"), equipo=[owner["id"]], importado=True)
                res["oportunidades"] += 1
                for tipo, ts in o.get("actividades", []):
                    a = self._new("activities", tenant_id=tid, user_id=owner["id"], tipo=tipo, account_id=acc["id"],
                                  deal_id=d["id"], contact_id=None, origen="importacion", resumen="", ts=ts)
                    self.act_by_user[owner["id"]].append(a)
                    self.act_by_deal[d["id"]].append(a)
                    res["actividades"] += 1
        for lst in self.act_by_user.values():
            lst.sort(key=lambda a: a["ts"])
        self.audit.append({"tenant_id": tid, "user_id": actor["id"], "accion": "importar", "entidad": "import",
                           "entidad_id": None, "ts": now, "resultado": {k: v for k, v in res.items() if k != "errores"}})
        return res

    # ------------------------------------------------------ previsión de ventas
    def forecast(self, actor, desde, hasta):
        """Previsión ponderada: importe × probabilidad de la etapa, por fecha prevista de cierre (45 días desde la última etapa)."""
        tz = self.tz(actor["tenant_id"])
        total, n = 0.0, 0
        for d in self.t["deals"].values():
            if STAGE_TYPE[d["stage"]] != "abierta" or d["tenant_id"] != actor["tenant_id"]:
                continue
            if not self.can_view_account(actor, self.t["accounts"][d["account_id"]]):
                continue
            prevista = (d["historial"][-1][1] + timedelta(days=d.get("dias_cierre", 45))).astimezone(tz).date()
            if desde <= prevista <= hasta:
                total += d["importe"] * PROB_ETAPA[d["stage"]]
                n += 1
        return {"importe_ponderado": round(total, 2), "oportunidades": n}

    # ------------------------------------------------------ tablero de equipo
    def set_team(self, actor, plantilla, miembros):
        """miembros: {user_id: rol_equipo}. El tablero se activa solo si hay trabajo en equipo."""
        if actor["rol"] not in ("admin_empresa", "director", "responsable"):
            raise PermissionDenied("equipo")
        self.require(actor["tenant_id"], "tablero_equipo")
        roles = {r for _, r, _ in TEAM_TEMPLATES[plantilla]}
        for uid, r in miembros.items():
            if r not in roles:
                raise CRMError(f"rol {r} no existe en la plantilla {plantilla}")
            u = self._get("users", uid)
            self._same_tenant(actor, u)
            u["rol_equipo"] = r
        self.t["tenants"][actor["tenant_id"]]["equipo"] = {"plantilla": plantilla, "miembros": dict(miembros)}

    def board_active(self, tenant_id):
        eq = self.t["tenants"][tenant_id].get("equipo")
        if not eq or not self.has(tenant_id, "tablero_equipo"):
            return False
        activos = {r for uid, r in eq["miembros"].items() if self.t["users"][uid]["activo"]}
        return len(activos) >= 2

    def _column_for(self, tenant_id, stage):
        for col, rol, stages in TEAM_TEMPLATES[self.t["tenants"][tenant_id]["equipo"]["plantilla"]]:
            if stage in stages:
                return col, rol
        return None, None

    def _pick_member(self, tenant_id, rol, prefer=None):
        eq = self.t["tenants"][tenant_id]["equipo"]["miembros"]
        cands = [uid for uid, r in eq.items() if r == rol and self.t["users"][uid]["activo"]]
        if not cands:  # nadie con ese rol: lo coge el responsable del equipo
            return next(u["id"] for u in self.t["users"].values() if u["tenant_id"] == tenant_id and u["activo"]
                        and u["rol"] in ("responsable", "director", "admin_empresa"))
        if prefer in cands:
            return prefer
        carga = lambda uid: sum(1 for c in self.t["cards"].values() if c["asignado"] == uid and c["estado"] == "activa")
        return min(cands, key=lambda uid: (carga(uid), uid))

    def _board_sync(self, deal, actor, now):
        tid = deal["tenant_id"]
        if not self.board_active(tid):
            return
        card = next((c for c in self.t["cards"].values() if c["deal_id"] == deal["id"]), None)
        if deal["stage"] == "perdida":
            if card:
                card["estado"] = "archivada"
            return
        col, rol = self._column_for(tid, deal["stage"])
        if card is None:
            uid = self._pick_member(tid, rol, prefer=actor["id"])
            card = self._new("cards", tenant_id=tid, deal_id=deal["id"], account_id=deal["account_id"], columna=col,
                             asignado=uid, estado="activa", desde=now, historial=[(col, uid, now)], traspasos=[])
            self._handoff_effects(deal, card, None, uid, now)
            return
        if card["columna"] == col:
            return
        prev = card["asignado"]
        uid = self._pick_member(tid, rol, prefer=prev)
        card.update(columna=col, asignado=uid, desde=now, sla_avisado=False)
        card["historial"].append((col, uid, now))
        if uid != prev:
            self._handoff_effects(deal, card, prev, uid, now)

    def _handoff_effects(self, deal, card, prev, uid, now):
        """Traspaso entre roles: nueva persona responsable, nota de contexto y aviso."""
        ultimas = [a for a in self.act_by_deal[deal["id"]]][-3:]
        nota = "; ".join(f"{a['tipo']} {a['ts']:%d/%m}" + (f" ({a['resumen']})" if a["resumen"] else "") for a in ultimas) \
            or "Sin actividad previa"
        if prev is not None:
            card["traspasos"].append({"de": prev, "a": uid, "ts": now, "nota": nota})
        deal["owner_id"] = uid
        if uid not in deal["equipo"]:
            deal["equipo"].append(uid)
        acc = self.t["accounts"][deal["account_id"]]
        self._send(deal["tenant_id"], uid, "push", f"Tarjeta {card['columna']}: {acc['nombre']}. Contexto: {nota}", now, tipo="traspaso")

    def move_card(self, actor, card_id, columna, now):
        """Movimiento manual en el tablero: mueve la oportunidad a la primera etapa de esa columna."""
        card = self._get("cards", card_id)
        self._same_tenant(actor, card)
        cols = TEAM_TEMPLATES[self.t["tenants"][card["tenant_id"]]["equipo"]["plantilla"]]
        destino = next(c for c in cols if c[0] == columna)
        stage = next(s for s in STAGES if s in destino[2])
        return self.move_deal(actor, card["deal_id"], stage, now)

    def board(self, actor):
        tid = actor["tenant_id"]
        if not self.board_active(tid):
            return None
        cols = TEAM_TEMPLATES[self.t["tenants"][tid]["equipo"]["plantilla"]]
        return {c: [k for k in self.t["cards"].values() if k["tenant_id"] == tid and k["columna"] == c and k["estado"] == "activa"]
                for c, _, _ in cols}

    def run_automations(self, now):
        """Reglas automáticas (planes pro y premium): SLA de tarjetas y leads web sin atender."""
        self.flush_deferred(now)
        for card in self.t["cards"].values():
            tid = card["tenant_id"]
            if card["estado"] != "activa" or card.get("sla_avisado") or not self.has(tid, "automatizaciones"):
                continue
            if card["columna"] in ("cuenta_activa", "tramitacion"):
                if now - card["desde"] > timedelta(days=SLA_DIAS[card["columna"]]):
                    card["estado"] = "completada"
                continue
            if now - card["desde"] > timedelta(days=SLA_DIAS[card["columna"]]):
                card["sla_avisado"] = True
                u = self.t["users"][card["asignado"]]
                for uid in {u["id"], u.get("manager_id")} - {None}:
                    self._send(tid, uid, "push", f"Tarjeta parada en {card['columna']} más de {SLA_DIAS[card['columna']]} días", now, tipo="sla")
        for d in self.t["deals"].values():
            tid = d["tenant_id"]
            acc = self.t["accounts"][d["account_id"]]
            if acc["origen"] != "web" or d.get("lead_avisado") or not self.has(tid, "automatizaciones"):
                continue
            owner_u = self.t["users"][d["owner_id"]]
            limite = d.setdefault("lead_limite", self.business_deadline(owner_u, d["creado"], 120))
            primeros = [a["ts"] for a in self.act_by_user[d["owner_id"]][-300:]
                        if a["account_id"] == acc["id"] and (a["tipo"] in CONTACT_TYPES or a["tipo"] == "cambio_etapa")
                        and a["ts"] >= d["creado"]]
            if primeros and min(primeros) <= limite:
                d["lead_avisado"] = "atendido"
            elif now > limite:
                d["lead_avisado"] = "atendido_tarde" if primeros else "sin_atender"
                d["lead_respuesta_min"] = (min(primeros) - d["creado"]).total_seconds() / 60 if primeros else None
                if not primeros:
                    owner = self.t["users"][d["owner_id"]]
                    for uid in {owner["id"], owner.get("manager_id")} - {None}:
                        self._send(tid, uid, "push", f"Lead web sin contactar en 2 h: {acc['nombre']}", now,
                                   tipo="lead_sla", ref=d["id"])

    # -------------------------------------------------------------- agenda
    def create_event(self, actor, titulo, inicio_local, minutos, now, alarmas=(15,), canales=None,
                     contact_id=None, deal_id=None, origen="web"):
        self.require(actor["tenant_id"], "calendar")
        inicio = inicio_local.replace(tzinfo=self.tz(actor["tenant_id"])).astimezone(UTC)
        if canales is None:
            canales = actor["prefs"]["canales_alarma"]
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
            u = self.t["users"][ev["user_id"]]
            for canal in ev["canales"]:
                self._wa_or_push(u, canal, f"Recordatorio: {ev['titulo']} a las {loc:%H:%M}", now, "alarma")

    def _wa_or_push(self, u, canal, texto, now, tipo):
        """WhatsApp fuera de la ventana de 24 h solo admite plantillas aprobadas por Meta."""
        msg = {"tenant_id": u["tenant_id"], "user_id": u["id"], "canal": canal, "texto": texto, "ts": now, "tipo": tipo, "phone": u["movil"]}
        if canal == "whatsapp":
            last = self.last_inbound.get((u["tenant_id"], u["movil"]))
            if last is None or now - last > WA_SESSION:
                msg["plantilla"] = "recordatorio_cita" if tipo == "alarma" else "aviso_crm"
        self.outbox.append(msg)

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

    def wa_inbound(self, wa_number, from_phone, now, text=None, audio=None, button=None):
        tenant = self._tenant_by_number(wa_number)
        user = next((u for u in self.t["users"].values() if u["tenant_id"] == tenant["id"]
                     and u["movil"] == from_phone and u["activo"]), None)
        if user is None:
            return self._client_message(tenant, from_phone, now, text, audio)
        self.last_inbound[(tenant["id"], from_phone)] = now
        if button:
            accion, _, cid = button.partition(":")
            return self.wa_confirm(user, now, cmd_id=int(cid), cancelar=accion == "cancelar")
        if audio is not None:
            if not self.has(tenant["id"], "whatsapp_audio"):
                self._reply(tenant, from_phone, "Tu plan no incluye notas de voz. Escríbemelo en texto y lo registro.", now, user)
                return {"estado": "plan_sin_audio"}
            text = audio["transcripcion"]  # el motor de voz devuelve la transcripción
        low = text.strip().lower().rstrip(".!")
        if low in ("sí", "si", "confirmar", "sí, confirmar", "ok"):
            return self.wa_confirm(user, now)
        if low.isdigit():
            return self.wa_choose(user, int(low), now)
        for old in self.t["ai_commands"].values():  # una orden nueva sustituye a las pendientes
            if old["user_id"] == user["id"] and old["estado"] in ("pendiente", "aclaracion"):
                old["estado"] = "sustituido"
        acciones = interpreter.interpret(self, user, text, now)
        pend = [a for a in acciones if a.get("candidatos")]
        cmd = self._new("ai_commands", tenant_id=tenant["id"], user_id=user["id"], texto=text,
                        acciones=acciones, estado="aclaracion" if pend else "pendiente", creado=now,
                        origen="whatsapp_audio" if audio is not None else "whatsapp_texto")
        pasadas = [a for a in acciones if a.get("en_pasado")]
        if pasadas:
            cmd["estado"] = "rechazado"
            resp = f"La cita con {pasadas[0]['nombre']} quedaría en el pasado ({interpreter.describe(pasadas[0])}). ¿Para qué día es?"
        elif pend:
            opts = "; ".join(f"{i + 1}) {c['etiqueta']}" for i, c in enumerate(pend[0]["candidatos"]))
            resp = f"Hay varias coincidencias para «{pend[0]['nombre']}»: {opts}. Responde con el número."
        elif not acciones:
            cmd["estado"] = "vacio"
            resp = "No he entendido ninguna acción. ¿Puedes reformularlo?"
        else:
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(a) for a in acciones) + f" [Sí, confirmar → confirmar:{cmd['id']}]"
        self._reply(tenant, from_phone, resp, now, user)
        return {"estado": cmd["estado"], "cmd": cmd, "respuesta": resp}

    def _client_message(self, tenant, phone, now, text, audio):
        """Mensaje de alguien que no es usuario: bandeja de clientes (nunca se interpreta como orden)."""
        con = next((c for c in self.t["contacts"].values() if c["tenant_id"] == tenant["id"] and c.get("telefono") == phone), None)
        acc = self.t["accounts"][con["account_id"]] if con else None
        owner_id = acc["owner_id"] if acc else next((u["id"] for u in self.t["users"].values() if u["tenant_id"] == tenant["id"]
                                                     and u["activo"] and u["rol"] in ("director", "admin_empresa")), None)
        owner = self.t["users"].get(owner_id)
        if owner and not owner["activo"]:
            owner = next(u for u in self.t["users"].values() if u["tenant_id"] == tenant["id"] and u["activo"]
                         and u["rol"] in ("director", "admin_empresa"))
        m = self._new("wa_inbox", tenant_id=tenant["id"], phone=phone, contact_id=con["id"] if con else None,
                      owner_id=owner["id"] if owner else None, texto=text if text else "[audio]", ts=now, leido=False)
        if owner:
            self._send(tenant["id"], owner["id"], "push", f"Nuevo WhatsApp de {con['nombre'] if con else phone}", now, tipo="bandeja")
        if not self.has(tenant["id"], "whatsapp_clientes"):
            self._reply(tenant, phone, "Gracias por escribirnos. Te contactaremos lo antes posible.", now)
        return {"estado": "bandeja", "mensaje": m}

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
            cmd["creado_confirmable"] = now
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(x) for x in cmd["acciones"]) + f" [confirmar:{cmd['id']}]"
        else:
            resp = "Elige la siguiente opción."
        return {"estado": cmd["estado"], "cmd": cmd, "respuesta": self._reply(tenant, user["movil"], resp, now, user)}

    def wa_confirm(self, user, now, cmd_id=None, cancelar=False):
        tenant = self.t["tenants"][user["tenant_id"]]
        if cmd_id is not None:
            cmd = self.t["ai_commands"].get(cmd_id)
            if not cmd or cmd["user_id"] != user["id"]:
                return {"estado": "sin_pendiente", "respuesta": self._reply(tenant, user["movil"], "Orden no encontrada.", now, user)}
        else:  # «Sí» escrito: solo la última orden del usuario, si es reciente
            ultimas = [c for c in self.t["ai_commands"].values() if c["user_id"] == user["id"]]
            cmd = max(ultimas, key=lambda c: c["id"]) if ultimas else None
            if not cmd or cmd["estado"] != "pendiente" or now - cmd.get("creado_confirmable", cmd["creado"]) > CONFIRM_TEXT_WINDOW:
                return {"estado": "sin_pendiente",
                        "respuesta": self._reply(tenant, user["movil"], "No hay acciones pendientes recientes. Usa el botón del mensaje que quieras confirmar.", now, user)}
        if cmd["estado"] != "pendiente":
            return {"estado": cmd["estado"], "respuesta": self._reply(tenant, user["movil"], f"Esa orden ya está {cmd['estado']}.", now, user)}
        if now - cmd["creado"] > CMD_TTL:
            cmd["estado"] = "caducado"
            return {"estado": "caducado", "respuesta": self._reply(tenant, user["movil"], "Esa orden ha caducado (más de 24 h). Repítela, por favor.", now, user)}
        if cancelar:
            cmd["estado"] = "cancelado"
            return {"estado": "cancelado", "cmd": cmd, "respuesta": self._reply(tenant, user["movil"], "Cancelado.", now, user)}
        for a in cmd["acciones"]:
            if a["tipo"] == "evento" and a["inicio"].replace(tzinfo=self.tz(user["tenant_id"])) < now:
                cmd["estado"] = "rechazado"
                return {"estado": "rechazado", "respuesta": self._reply(tenant, user["movil"], "La cita ya habría pasado. Indícame otra fecha.", now, user)}
        for a in cmd["acciones"]:
            interpreter.execute(self, user, a, now, cmd["origen"])
        cmd["estado"] = "confirmado"
        cmd["confirmado"] = now
        return {"estado": "confirmado", "cmd": cmd,
                "respuesta": self._reply(tenant, user["movil"], "CRM actualizado.", now, user)}

    def housekeeping(self, now):
        for c in self.t["ai_commands"].values():
            if c["estado"] in ("pendiente", "aclaracion") and now - c["creado"] > CMD_TTL:
                c["estado"] = "caducado"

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
                first = {}
                for d in self.t["deals"].values():
                    if d["tenant_id"] == tenant_id and d["stage"] == "ganada":
                        prev = first.get(d["account_id"])
                        first[d["account_id"]] = d["cierre"] if prev is None else min(prev, d["cierre"])
                kr["valor"] = float(len({d["account_id"] for d in won if first[d["account_id"]] == d["cierre"]}))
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

    UMBRAL = {"contactos_semana": 0.25, "visitas_mes": 0.35, "seguimiento_5d_pct": 0.15, "proxima_accion_pct": 0.2}
    MIN_DIAS_EFECTIVOS = 10   # días laborables disponibles en la ventana para poder evaluar
    MIN_MUESTRA = 5           # mínimo de propuestas / oportunidades para indicadores de porcentaje
    PERSISTENCIA = 5          # evaluaciones diarias seguidas con desviación antes de alertar
    RAMPA_DIAS = 30           # sin alertas en el primer mes tras el alta

    def effective_days(self, user, start, now):
        tz = self.tz(user["tenant_id"])
        d0 = max(start, user["alta"]).astimezone(tz).date()
        d1 = now.astimezone(tz).date()
        n, d = 0, d0
        while d <= d1:
            if d.weekday() < 5 and d not in self.holidays[user["tenant_id"]] and not self.is_absent(user, d):
                n += 1
            d += timedelta(days=1)
        return n

    def add_working_days(self, user, start, n):
        tz = self.tz(user["tenant_id"])
        d, k = start.astimezone(tz), 0
        while k < n:
            d += timedelta(days=1)
            if d.weekday() < 5 and d.date() not in self.holidays[user["tenant_id"]] and not self.is_absent(user, d.date()):
                k += 1
        return d.replace(hour=23, minute=59).astimezone(UTC)

    def twin_indicators(self, user, now):
        start = now - timedelta(days=30)
        dias = self.effective_days(user, start, now)
        acts = [a for a in self.act_by_user[user["id"]] if start <= a["ts"] <= now]
        contactos = sum(1 for a in acts if a["tipo"] in ("llamada", "whatsapp", "email"))
        visitas = sum(1 for a in acts if a["tipo"] == "visita")
        deals = [d for d in self.t["deals"].values() if d["owner_id"] == user["id"]]
        prop, ok = 0, 0
        for d in deals:
            t_prop = next((ts for s, ts in d["historial"] if s == "propuesta"), None)
            if t_prop is None or not (now - timedelta(days=60) <= t_prop):
                continue
            limite = self.add_working_days(user, t_prop, 5)  # 5 días laborables efectivos
            if limite > now:
                continue
            prop += 1
            # cuenta como seguimiento cualquier contacto o un avance de etapa posterior a la propuesta
            if any((a["tipo"] in CONTACT_TYPES or (a["tipo"] == "cambio_etapa" and a["resumen"] != "propuesta"))
                   and t_prop < a["ts"] <= limite for a in self.act_by_deal[d["id"]]):
                ok += 1
        abiertas = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"]
        con_accion = sum(1 for d in abiertas if any(t["estado"] == "pendiente" for t in self._tasks_by_deal(d["id"])))
        ok_dias = dias >= self.MIN_DIAS_EFECTIVOS
        return {"dias_efectivos": dias, "_n": {"seguimiento_5d_pct": prop, "proxima_accion_pct": len(abiertas)},
                "contactos_semana": contactos / dias * 5 if ok_dias else None,
                "visitas_mes": visitas / dias * 21 if ok_dias else None,
                "seguimiento_5d_pct": ok / prop if prop >= self.MIN_MUESTRA else None,
                "proxima_accion_pct": con_accion / len(abiertas) if len(abiertas) >= self.MIN_MUESTRA else None}

    def _tasks_by_deal(self, deal_id):
        return self.tasks_by_deal[deal_id]

    @staticmethod
    def _poisson_cdf(k, lam):
        k = int(round(k))
        term = total = math.exp(-lam)
        for i in range(1, k + 1):
            term *= lam / i
            total += term
        return min(total, 1.0)

    @staticmethod
    def _binom_cdf(k, n, p):
        return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(int(k) + 1))

    def _significant_low(self, ind, val, exp, real):
        """Desviación significativa (p < 0,05) por debajo de lo esperado para su perfil."""
        if ind in ("contactos_semana", "visitas_mes"):
            per = 5 if ind == "contactos_semana" else 21
            dias = real["dias_efectivos"]
            return self._poisson_cdf(val * dias / per, exp * dias / per) < 0.05
        n = real["_n"][ind]
        return self._binom_cdf(round(val * n), n, min(exp, 0.999)) < 0.05

    def twin_daily(self, tenant_id, now):
        if not self.has(tenant_id, "twin_informes"):
            return
        alerts_on = self.has(tenant_id, "twin_alertas")
        today = self.local(tenant_id, now).date()
        for u in list(self.t["users"].values()):
            if u["tenant_id"] != tenant_id or u["rol"] != "comercial" or not u["activo"] or not self.dna_of(u["id"]):
                continue
            real = self.twin_indicators(u, now)
            self._new("twin_snapshots", tenant_id=tenant_id, user_id=u["id"], ts=now, indicadores=real)
            racha = u.setdefault("racha", {})
            if not alerts_on or (now - u["alta"]).days < self.RAMPA_DIAS or self.is_absent(u, today):
                continue
            for ind, exp in u["expectativas"].items():
                val = real[ind]
                if val is None:
                    continue  # sin datos suficientes: no se evalúa
                abierta = next((a for a in self.t["twin_alerts"].values() if a["user_id"] == u["id"]
                                and a["indicador"] == ind and a["estado"] == "abierta"), None)
                if val < exp * (1 - self.UMBRAL[ind]) and self._significant_low(ind, val, exp, real):
                    racha[ind] = racha.get(ind, 0) + 1
                    if not abierta and racha[ind] >= self.PERSISTENCIA:
                        claves = self.dna_of(u["id"])["datos"]["motivacion"]
                        self._new("twin_alerts", tenant_id=tenant_id, user_id=u["id"], responsable_id=u["manager_id"],
                                  indicador=ind, esperado=exp, real=val, estado="abierta", creado=now,
                                  propuesta=f"Plantear un reto a corto plazo sobre {ind}; motivadores: {', '.join(claves)}")
                else:
                    racha[ind] = 0
                    if abierta:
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
