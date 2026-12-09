"""Modelo de referencia del CRM Comercial DNA (lógica de negocio, sin UI).

Implementa la especificación técnica para validarla con el arnés de pruebas
antes del desarrollo productivo. Todo en memoria; el reloj lo pasa el llamador.
"""
from __future__ import annotations

import heapq
import itertools
import math
from decimal import ROUND_HALF_UP, Decimal
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import interpreter

UTC = timezone.utc
VERSION = "0.9.5"


class CRMError(Exception):
    pass


class PermissionDenied(CRMError):
    pass


class NotFound(CRMError):
    pass


class FeatureNotInPlan(CRMError):
    pass


PLAN_FEATURES = {"basico": {"crm", "calendar", "calendar_sync", "whatsapp_texto", "okr_equipo", "tablero_equipo", "agenda_premium"}}
PLAN_FEATURES["pro"] = PLAN_FEATURES["basico"] | {
    "whatsapp_audio", "whatsapp_clientes", "okr_individual", "twin_informes", "automatizaciones", "perfil_incorporacion",
    "reservas", "recordatorio_cliente", "secuencias_email", "asistente_ia"}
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
    # v0.5
    "presupuestos", "app_movil_offline", "perfil_incorporacion", "avatar_mando", "seleccion_candidatos",
    # v0.6: paridad total con el mercado + agenda premium
    "secuencias_email", "asistente_ia", "llamadas_grabacion_resumen", "agenda_premium", "reasignacion_flexible", "informe_traspaso", "twin_sensibilidad", "informe_cliente", "implantacion", "aprobaciones", "migracion_exportacion", "felicitaciones", "presupuestos_marca", "seguimiento_presupuestos",
}
RETENCION_CANDIDATOS = timedelta(days=30)  # tras cerrar el proceso, salvo consentimiento para bolsa de talento
NIVELES_MANDO = {
    "jefe_equipo": {"foco": ["coaching diario", "seguimiento operativo", "ejemplo en campo"], "liderazgo": 75, "planificacion": 70, "estrategia": 55},
    "jefe_zona": {"foco": ["coordinación entre provincias", "cobertura territorial", "priorización de cuentas"], "liderazgo": 80, "planificacion": 80, "estrategia": 65},
    "director_regional": {"foco": ["OKR regionales", "desarrollo de mandos", "previsión"], "liderazgo": 85, "planificacion": 80, "estrategia": 80},
    "director_comercial": {"foco": ["visión y estrategia comercial", "previsión multirregión", "cultura y talento"], "liderazgo": 90, "planificacion": 80, "estrategia": 90},
}
ATRIBUTOS_PROHIBIDOS = ("edad", "sexo", "género", "nacionalidad", "estado civil", "embarazo", "religión", "discapacidad", "origen")
SENSIBILIDAD_TWIN = {"conservadora": 0.01, "equilibrada": 0.05}  # nivel de significación de las alertas
NO_URGENTES = {"seguimiento", "aprobacion", "sla", "lead_sla", "traspaso", "informe", "duplicado", "bandeja"}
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
        u = self._new("users", tenant_id=tenant_id, nombre=nombre, rol=rol, movil=movil,
                      territory_ids=set(territory_ids), manager_id=manager_id, activo=True, alta=now,
                      prefs={"canales_alarma": ("push",)}, ausencias=[])
        self._audit(None, f"alta_usuario:{rol}", "users", u, now)  # registro de accesos y permisos (ISO 27001)
        return u

    def set_user_prefs(self, user, canales_alarma=None, video=None, buffer_min=None):
        if canales_alarma:
            user["prefs"]["canales_alarma"] = tuple(canales_alarma)
        if video:
            user["prefs"]["video"] = video  # meet | teams | zoom
        if buffer_min is not None:
            user["prefs"]["buffer_min"] = buffer_min  # margen de desplazamiento entre citas

    def set_absence(self, user, desde, hasta, motivo, now=None):
        user["ausencias"].append((desde, hasta, motivo))
        # citas futuras afectadas (como organizador o como invitado): aviso para reprogramar
        for ev in self.t["events"].values():
            if ev.get("estado", "programada") != "programada" or (now and ev["inicio"] < now):
                continue
            dia = ev["inicio"].astimezone(self.tz(ev["tenant_id"])).date()
            if not desde <= dia <= hasta:
                continue
            if ev["user_id"] == user["id"] and "ausencia" not in ev["avisos"]:
                ev["avisos"].append("ausencia")
            elif any(i["ref"] == user["id"] for i in ev.get("invitados", [])) and f"invitado_ausente:{user['id']}" not in ev["avisos"]:
                ev["avisos"].append(f"invitado_ausente:{user['id']}")
            else:
                continue
            if now:
                self._send(ev["tenant_id"], ev["user_id"], "push", f"{ev['titulo']} ({dia:%d/%m}) coincide con una ausencia: reprograma", now, tipo="aviso", ref=ev["id"])

    def set_holidays(self, tenant_id, dias):
        self.holidays[tenant_id] |= set(dias)

    def is_absent(self, user, d):
        return any(a <= d <= b for a, b, _ in user["ausencias"])

    def deactivate_user(self, actor, user_id, now, reasignar_a=None, plan=None):
        u = self._get("users", user_id)
        self._same_tenant(actor, u)
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("baja")
        if self._open_items(user_id, now) and reasignar_a is None and plan is None:
            raise CRMError("El usuario tiene cartera abierta: indica cómo reasignarla")
        if plan is not None:
            self.apply_reassignment(actor, user_id, plan, now)
        elif reasignar_a is not None:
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
        """Toda la cartera de un usuario a otro (atajo del plan «a_usuario»)."""
        return self.apply_reassignment(actor, from_id, {"modo": "a_usuario", "destino": to_id}, now)

    def _portfolio_by_account(self, from_id, now, territorio=None):
        """Agrupa la cartera por cliente: un cliente se mueve entero (oportunidades, tareas, citas)."""
        deals, tasks, evs, accs = self._open_items(from_id, now) or ([], [], [], [])
        if territorio is not None:
            accs = [a for a in self.t["accounts"].values() if a["territory_id"] == territorio]
            ids = {a["id"] for a in accs}
            deals = [d for d in self.t["deals"].values() if d["account_id"] in ids and STAGE_TYPE[d["stage"]] == "abierta"]
            tasks = [t for t in self.t["tasks"].values() if t["account_id"] in ids and t["estado"] == "pendiente"]
            evs = [e for e in self.t["events"].values() if e["inicio"] > now and e.get("contact_id")
                   and self.t["contacts"].get(e["contact_id"], {}).get("account_id") in ids]
        grupos = defaultdict(lambda: {"deals": [], "tasks": [], "events": [], "account": None})
        for acc in accs:
            grupos[acc["id"]]["account"] = acc
        for d in deals:
            grupos[d["account_id"]]["deals"].append(d)
        for t in tasks:
            grupos[t["account_id"]]["tasks"].append(t)
        for e in evs:
            con = self.t["contacts"].get(e.get("contact_id")) if e.get("contact_id") else None
            grupos[con["account_id"] if con else None]["events"].append(e)
        return grupos

    def preview_reassignment(self, actor, from_id, plan, now):
        """Vista previa: quién recibe qué, antes de confirmar."""
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("reasignar")
        src = self._get("users", from_id)
        self._same_tenant(actor, src)
        grupos = self._portfolio_by_account(from_id, now, plan.get("territorio"))
        modo = plan["modo"]
        destino = {}
        if modo == "a_usuario" or modo == "en_espera":
            dest = plan.get("destino", actor["id"])
            destino = {k: dest for k in grupos}
        elif modo == "manual":
            destino = {k: plan["asignaciones"].get(k, plan["por_defecto"]) for k in grupos}
        elif modo == "repartir":
            carga = {uid: sum(d["importe"] for d in self.t["deals"].values() if d["owner_id"] == uid and STAGE_TYPE[d["stage"]] == "abierta")
                     for uid in plan["destinos"]}
            orden = sorted(grupos, key=lambda k: -sum(d["importe"] for d in grupos[k]["deals"]))
            for k in orden:  # el cliente con más pipeline va a quien menos carga tiene
                uid = min(carga, key=lambda u: (carga[u], u))
                destino[k] = uid
                carga[uid] += sum(d["importe"] for d in grupos[k]["deals"])
        else:
            raise CRMError(f"modo de reasignación desconocido: {modo}")
        for uid in set(destino.values()):
            du = self._get("users", uid)
            self._same_tenant(actor, du)
            if not du["activo"]:
                raise CRMError("No se puede reasignar a un usuario inactivo")
        resumen = Counter()
        for k, uid in destino.items():
            g = grupos[k]
            resumen[uid] += len(g["deals"])
        return {"grupos": grupos, "destino": destino, "oportunidades_por_destino": dict(resumen)}

    def apply_reassignment(self, actor, from_id, plan, now):
        prev = self.preview_reassignment(actor, from_id, plan, now)
        src = self._get("users", from_id)
        total = Counter()
        informes = defaultdict(list)
        for k, uid in prev["destino"].items():
            g, dst = prev["grupos"][k], self.t["users"][uid]
            if g["account"]:
                g["account"]["owner_id"] = uid
                g["account"]["en_espera"] = plan["modo"] == "en_espera"
            for d in g["deals"]:
                d["owner_id"] = uid
                d["heredado_de"] = from_id
                d["heredado_ts"] = now
                d.setdefault("equipo", []).append(uid)
            for t in g["tasks"]:
                t["user_id"] = uid
            for e in g["events"]:
                e["user_id"] = uid
                if e.get("video"):  # la sala de videollamada pasa a la cuenta del nuevo responsable
                    e["video"] = self._video_link(dst)
                    for inv in e.get("invitados", []):
                        if isinstance(inv["ref"], str):
                            self.outbox.append({"tenant_id": dst["tenant_id"], "user_id": None, "canal": "email", "tipo": "cambio_enlace",
                                                "texto": f"Su reunión se mantiene. Nuevo enlace: {e['video']['unirse']}", "ts": now,
                                                "phone": None, "ref": e["id"], "email": inv["ref"]})
            total[uid] += 1
            if g["account"] and hasattr(self, "handover_report"):
                informes[uid].append(self.handover_report(actor, g["account"], from_id, uid, now)["id"])
        for uid, n in total.items():  # aviso de reasignación con el informe de cada cliente
            self._send(src["tenant_id"], uid, "push", f"Reasignación: has recibido {n} clientes de {src['nombre']}. "
                       f"Tienes {len(informes[uid])} informes con historial y hoja de ruta.", now, tipo="traspaso", ref=informes[uid])
        if informes:
            self._send(src["tenant_id"], actor["id"], "email", f"Resumen del traspaso de {src['nombre']}: "
                       + ", ".join(f"{self.t['users'][u]['nombre']} {len(v)} clientes" for u, v in informes.items()), now,
                       tipo="informe", ref=[i for v in informes.values() for i in v])
        self.audit.append({"tenant_id": src["tenant_id"], "user_id": actor["id"], "accion": "reasignar", "entidad": "users",
                           "entidad_id": from_id, "ts": now, "plan": {k: v for k, v in plan.items() if k != "asignaciones"},
                           "reparto": dict(total)})
        return {"clientes_por_destino": dict(total), "oportunidades_por_destino": prev["oportunidades_por_destino"]}

    def reassign_territory(self, actor, territorio_id, to_id, now, solo_en_espera=False):
        """Pasa a un comercial (p. ej. el nuevo) la cartera de una provincia, esté en manos de quien esté."""
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("reasignar")
        owners = {a["owner_id"] for a in self.t["accounts"].values() if a["territory_id"] == territorio_id
                  and (a.get("en_espera") or not solo_en_espera)}
        res = Counter()
        for uid in owners - {to_id}:
            plan = {"modo": "a_usuario", "destino": to_id, "territorio": territorio_id}
            r = self.apply_reassignment(actor, uid, plan, now)
            res.update(r["clientes_por_destino"])
        for a in self.t["accounts"].values():
            if a["territory_id"] == territorio_id:
                a["en_espera"] = False
        return dict(res)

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
        nombre = con["nombre"]
        con.update(nombre="[suprimido]", telefono=None, email=None, suprimido=now)
        for m in self.t["wa_inbox"].values():
            if m.get("contact_id") == contact_id:
                m.update(texto="[suprimido]", phone=None)
        # barrido del nombre en textos libres: órdenes de IA, citas, actividades, llamadas e informes
        import re as _re
        pat = _re.compile(r"\b" + _re.escape(nombre) + r"\b(?! [A-ZÁÉÍÓÚÑ])")
        limpio = lambda x: pat.sub("[suprimido]", x) if isinstance(x, str) else x
        tid = con["tenant_id"]
        for c in self.t["ai_commands"].values():
            if c["tenant_id"] == tid:
                c["texto"] = limpio(c["texto"])
                for a in c["acciones"]:
                    if a.get("contact_id") == contact_id or a.get("nombre") == nombre:
                        a["nombre"] = "[suprimido]"
        for e in self.t["events"].values():
            if e["tenant_id"] == tid and (e.get("contact_id") == contact_id or pat.search(e["titulo"])):
                e["titulo"] = limpio(e["titulo"])
        for a in self.t["activities"].values():
            if a["tenant_id"] == tid:
                a["resumen"] = limpio(a["resumen"])
        for cl in self.t["calls"].values():
            if cl["contact_id"] == contact_id:  # solo se anonimiza lo que existía
                cl.update(grabacion=None, transcripcion=None, compromisos_propuestos=[],
                          resumen="[suprimido]" if cl.get("resumen") else None)
        for doc in self.t["documents"].values():
            if doc["tenant_id"] == tid:
                doc["contenido"] = limpio(doc["contenido"])
        for g in self.t["recordings"].values():  # grabaciones propias de reuniones con esta persona
            if g["tenant_id"] == tid and g.get("contact_id") == contact_id:
                g.update(audio=None, transcripcion=None, extraccion=None)
        for n in self.t["plaud_notes"].values():  # grabaciones de Plaud de reuniones con esta persona
            if n["tenant_id"] == tid and n.get("contact_id") == contact_id:
                n.update(transcripcion=None, resumen="[suprimido]", purgada=n.get("purgada") or now)
        for r in self.t["handover_reports"].values():
            if r["tenant_id"] == tid:
                for x in r["roadmap"]:
                    x["accion"] = limpio(x["accion"])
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
        if stage == "ganada" and (importe if importe is not None else d.get("importe") or 0) <= 0:
            raise CRMError("Indica el importe de la venta antes de marcarla como ganada")
        d["stage"] = stage
        d["version"] = d.get("version", 0) + 1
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

    # ------------------------------------------------------ presupuestos
    @staticmethod
    def _eur(x):
        return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def create_quote(self, actor, deal_id, lineas, now, iva=0.21):
        d = self.get_deal(actor, deal_id)
        year = self.local(d["tenant_id"], now).year
        seq_key = (d["tenant_id"], year)
        seq = self.t["quote_seq"].get(seq_key, 0) + 1
        self.t["quote_seq"][seq_key] = seq
        base = sum((self._eur(l["cantidad"] * l["precio"] * (1 - l.get("dto", 0))) for l in lineas), Decimal("0"))
        cuota = self._eur(base * Decimal(str(iva)))
        q = self._new("quotes", tenant_id=d["tenant_id"], deal_id=d["id"], numero=f"P-{year}-{seq:05d}", lineas=lineas,
                      base=base, iva=cuota, total=base + cuota, estado="enviado", creado=now, autor=actor["id"])
        self._audit(actor, "crear", "quotes", q, now)
        if hasattr(self, "_quote_policy"):
            self._quote_policy(actor, q, now)
        if q["estado"] == "enviado":
            q["estado"] = "listo"  # listo para enviar al cliente (el seguimiento empieza al enviarlo)
        return q

    def accept_quote(self, actor, quote_id, now):
        q = self._get("quotes", quote_id)
        d = self.get_deal(actor, q["deal_id"])
        if q["estado"] not in ("enviado", "listo"):
            raise CRMError("presupuesto no aceptable")
        for other in self.t["quotes"].values():
            if other["deal_id"] == d["id"] and other["id"] != q["id"] and other["estado"] in ("enviado", "listo"):
                other["estado"] = "sustituido"
                if hasattr(self, "_cancel_followups"):
                    self._cancel_followups(other, "sustituido", now)
        q["estado"] = "aceptado"
        q["cerrado"] = now
        if hasattr(self, "_cancel_followups"):
            self._cancel_followups(q, "aceptado", now)
        return self.move_deal(actor, d["id"], "ganada", now, importe=float(q["base"]))

    # ------------------------------------------------------ móvil sin conexión
    def sync_offline(self, actor, ops, now):
        """Aplica la cola del móvil con la hora real de cada acción; si la oportunidad cambió mientras
        tanto (otra persona la movió), no se sobrescribe: se marca conflicto y se avisa."""
        res = {"aplicadas": 0, "conflictos": []}
        for op in sorted(ops, key=lambda o: o["ts"]):
            if op["op"] == "actividad":
                self.log_activity(actor, op["tipo"], op["ts"], account_id=op["account_id"], deal_id=op.get("deal_id"),
                                  origen="movil_offline")
                res["aplicadas"] += 1
            elif op["op"] == "etapa":
                d = self.get_deal(actor, op["deal_id"])
                if d.get("version", 0) != op["version_vista"] or STAGE_TYPE[d["stage"]] != "abierta":
                    c = self._new("sync_conflicts", tenant_id=actor["tenant_id"], user_id=actor["id"], deal_id=d["id"],
                                  propuesto=op["stage"], actual=d["stage"], ts_cliente=op["ts"], ts=now)
                    res["conflictos"].append(c)
                    self._send(actor["tenant_id"], actor["id"], "push",
                               f"Conflicto al sincronizar: la oportunidad ya está en «{d['stage']}». Revísala.", now, tipo="conflicto", ref=d["id"])
                    continue
                self.move_deal(actor, d["id"], op["stage"], op["ts"], importe=op.get("importe"), motivo=op.get("motivo"), origen="movil_offline")
                res["aplicadas"] += 1
        self._resync_lead_sla(actor, {op["account_id"] if op["op"] == "actividad" else self.t["deals"][op["deal_id"]]["account_id"]
                                      for op in ops}, now)
        return res

    def _resync_lead_sla(self, actor, cuentas, now):
        """Las acciones sincronizadas llegan con su hora real: se reevalúa el SLA y se rectifica el aviso."""
        for d in self.t["deals"].values():
            if d["account_id"] not in cuentas or d.get("lead_avisado") not in ("sin_atender", "atendido_tarde"):
                continue
            hechos = [a["ts"] for a in self.act_by_user[d["owner_id"]][-300:] if a["account_id"] == d["account_id"]
                      and (a["tipo"] in CONTACT_TYPES or a["tipo"] == "cambio_etapa") and a["ts"] >= d["creado"]]
            if hechos and min(hechos) <= d["lead_limite"]:
                antes = d["lead_avisado"]
                d["lead_avisado"] = "atendido"
                d["corregido_por_sync"] = now
                if antes == "sin_atender":
                    owner = self.t["users"][d["owner_id"]]
                    for uid in {owner["id"], owner.get("manager_id")} - {None}:
                        self._send(d["tenant_id"], uid, "push", "Rectificación: el lead se atendió a tiempo (sincronizado desde el móvil)",
                                   now, tipo="lead_sla_corregido", ref=d["id"])

    # ------------------------------------------------------ perfil para nueva incorporación
    def set_sales_asset(self, actor, tipo, ticket_medio, ciclo_dias, recurrente):
        self.t["tenants"][actor["tenant_id"]]["activo_venta"] = {"tipo": tipo, "ticket_medio": ticket_medio,
                                                                 "ciclo_dias": ciclo_dias, "recurrente": recurrente}

    def hiring_profile(self, actor, now):
        """Propone el perfil del puesto (no evalúa personas) a partir de las carencias del equipo y del activo de venta."""
        if actor["rol"] not in ("admin_empresa", "director", "responsable"):
            raise PermissionDenied("perfil_incorporacion")
        tid = actor["tenant_id"]
        self.require(tid, "perfil_incorporacion")
        tz = self.tz(tid)
        reps = [u for u in self.t["users"].values() if u["tenant_id"] == tid and u["rol"] == "comercial" and u["activo"]]
        score = defaultdict(float)  # arquetipo -> necesidad
        evid = []
        dims = ("prospeccion", "relacion", "seguimiento", "resultados")
        arq_de = {"prospeccion": "Cazador", "relacion": "Granjero", "seguimiento": "Consultor", "resultados": "Closer"}
        # 1) composición del equipo según DNA
        perfiles = [self.dna_of(u["id"])["datos"]["macrodominios"] for u in reps if self.dna_of(u["id"])]
        if perfiles:
            medias = {d: sum(p[d] for p in perfiles) / len(perfiles) for d in dims}
            debil = min(medias, key=medias.get)
            score[arq_de[debil]] += 1.0
            evid.append(f"Macrodominio más débil del equipo: {debil} (media {medias[debil]:.0f}/100)")
        else:
            medias, debil = {}, None
        # 2) alertas del Twin de los últimos 90 días
        ind_dim = {"contactos_semana": "prospeccion", "visitas_mes": "relacion", "seguimiento_5d_pct": "seguimiento",
                   "proxima_accion_pct": "seguimiento"}
        recientes = [a for a in self.t["twin_alerts"].values() if a["tenant_id"] == tid and now - a["creado"] <= timedelta(days=90)]
        for ind, n in Counter(a["indicador"] for a in recientes).items():
            score[arq_de[ind_dim[ind]]] += 0.5 * n
            evid.append(f"{n} alertas del Twin en «{ind}» (90 días)")
        # 3) embudo: conversión de propuesta a cierre (180 días)
        cerr = [d for d in self.t["deals"].values() if d["tenant_id"] == tid and d["cierre"] and now - d["cierre"] <= timedelta(days=180)
                and any(s == "propuesta" for s, _ in d["historial"])]
        if len(cerr) >= 20:
            win = sum(1 for d in cerr if d["stage"] == "ganada") / len(cerr)
            if win < 0.45:
                score["Closer"] += 1.5
                evid.append(f"Conversión propuesta → cierre baja: {win:.0%}")
        # 4) tablero de equipo: columna cuello de botella
        rol_equipo = None
        if self.board_active(tid):
            plantilla = TEAM_TEMPLATES[self.t["tenants"][tid]["equipo"]["plantilla"]]
            carga = {}
            for col, rol, _ in plantilla:
                activas = [k for k in self.t["cards"].values() if k["tenant_id"] == tid and k["columna"] == col and k["estado"] == "activa"]
                miembros = [uid for uid, r in self.t["tenants"][tid]["equipo"]["miembros"].items() if r == rol and self.t["users"][uid]["activo"]]
                atascadas = sum(1 for k in activas if now - k["desde"] > timedelta(days=SLA_DIAS[col]))
                carga[rol] = (atascadas / max(1, len(miembros)), len(activas) / max(1, len(miembros)))
            rol_equipo = max(carga, key=lambda r: carga[r])
            if carga[rol_equipo][0] > 0:
                evid.append(f"Cuello de botella en el tablero: rol «{rol_equipo}» con {carga[rol_equipo][0]:.0f} tarjetas fuera de SLA por persona")
                score[{"cazador": "Cazador", "consultor": "Consultor", "closer": "Closer", "granjero": "Granjero",
                       "calle": "Cazador", "backoffice": "Consultor"}[rol_equipo]] += 3.0
        # 5) cobertura territorial: provincias sin comercial o con leads sin atender
        territorio = None
        terrs = [t for t in self.t["territories"].values() if t["tenant_id"] == tid]
        if len(terrs) > 1:
            vacantes = [t["nombre"] for t in terrs if not any(t["id"] in u["territory_ids"] for u in reps)]
            sin_atender = Counter()
            for d in self.t["deals"].values():
                if d["tenant_id"] == tid and d.get("lead_avisado") in ("sin_atender", "atendido_tarde") and now - d["creado"] <= timedelta(days=90):
                    acc = self.t["accounts"][d["account_id"]]
                    if acc["territory_id"]:
                        sin_atender[self.t["territories"][acc["territory_id"]]["nombre"]] += 1
            if vacantes:
                territorio = vacantes[0]
                evid.append(f"Provincia sin comercial asignado: {', '.join(vacantes)}")
            elif sin_atender:
                territorio, n = sin_atender.most_common(1)[0]
                evid.append(f"Más leads atendidos tarde o sin atender: {territorio} ({n} en 90 días)")
        # 6) activo de venta
        av = self.t["tenants"][tid].get("activo_venta")
        if av:
            if av["ticket_medio"] >= 10000 or av["ciclo_dias"] >= 60:
                score["Consultor"] += 0.7
                score["Closer"] += 0.5
                evid.append("Activo de venta de ticket alto o ciclo largo: pesa la venta consultiva y el cierre")
            elif av["ticket_medio"] < 3000 and av["ciclo_dias"] < 20:
                score["Cazador"] += 0.8
                evid.append("Activo de venta transaccional: pesa la prospección y el volumen")
            if av["recurrente"]:
                score["Granjero"] += 0.6
                evid.append("Venta recurrente: pesa el desarrollo de cartera")
        arquetipo = max(score, key=score.get) if score else "Cazador"
        dim_obj = {v: k for k, v in arq_de.items()}[arquetipo]
        objetivo = {d: 60 for d in dims}
        objetivo[dim_obj] = 85
        if debil:
            objetivo[debil] = max(objetivo[debil], 80)
        return {"arquetipo": arquetipo, "rol_equipo": rol_equipo, "territorio": territorio,
                "macrodominios_objetivo": objetivo, "evidencias": evid, "puntuacion": dict(score),
                "criterios_excluidos": list(ATRIBUTOS_PROHIBIDOS),
                "revision_humana": True,
                "nota": "Propuesta de perfil del puesto basada en datos de actividad agregados. No evalúa candidatos. "
                        "La decisión la toma una persona."}

    def leadership_avatar(self, actor, nivel, territorios=None, now=None):
        """Avatar para un nuevo mando: analiza a las personas bajo su paraguas (equipo, zona o empresa)."""
        if actor["rol"] not in ("admin_empresa", "director", "responsable"):
            raise PermissionDenied("avatar_mando")
        tid = actor["tenant_id"]
        self.require(tid, "perfil_incorporacion")
        cfg = NIVELES_MANDO[nivel]
        bajo = [u for u in self.t["users"].values() if u["tenant_id"] == tid and u["activo"] and u["rol"] == "comercial"]
        if actor["rol"] == "responsable":  # un responsable solo puede analizar su propio paraguas
            equipo = self._team(actor)
            bajo = [u for u in bajo if u["id"] in equipo]
        if territorios:
            ids = {t["id"] for t in self.t["territories"].values() if t["tenant_id"] == tid and t["nombre"] in territorios}
            bajo = [u for u in bajo if u["territory_ids"] & ids]
        perfiles = [(u, self.dna_of(u["id"])["datos"]) for u in bajo if self.dna_of(u["id"])]
        if not perfiles:
            raise CRMError("No hay perfiles DNA bajo ese paraguas")
        dims = ("prospeccion", "relacion", "seguimiento", "resultados")
        medias = {d: sum(p["macrodominios"][d] for _, p in perfiles) / len(perfiles) for d in dims}
        debil = min(medias, key=medias.get)
        arquetipos = Counter(p["arquetipo"] for _, p in perfiles)
        motivos = Counter(m for _, p in perfiles for m in p["motivacion"])
        ids_bajo = {u["id"] for u, _ in perfiles}
        alertas = Counter(a["indicador"] for a in self.t["twin_alerts"].values() if a["user_id"] in ids_bajo)
        estilo = {"retos a corto plazo": "por objetivos y retos", "reconocimiento visible": "reconocimiento público",
                  "autonomía": "delegación y confianza", "competición sana": "rankings y competición sana",
                  "aprendizaje": "mentoría y formación", "estabilidad": "planificación y seguridad"}
        top_mot = [m for m, _ in motivos.most_common(2)]
        # el mando complementa al equipo: fuerte donde el equipo es débil
        objetivo = {d: 65 for d in dims}
        objetivo[debil] = 85
        dominante = arquetipos.most_common(1)[0][0]
        avatar = {"Cazador": "Organizador-coach", "Granjero": "Impulsor", "Consultor": "Acelerador de cierre",
                  "Estratega": "Ejecutor"}.get(dominante, "Coach")
        evid = [f"{len(perfiles)} perfiles analizados bajo su paraguas",
                f"Arquetipo dominante del equipo: {dominante} ({arquetipos[dominante]} de {len(perfiles)})",
                f"Macrodominio más débil: {debil} (media {medias[debil]:.0f}/100) → el mando debe ser fuerte ahí",
                f"Motivadores más frecuentes: {', '.join(top_mot)}"]
        if alertas:
            ind, n = alertas.most_common(1)[0]
            evid.append(f"Alerta del Twin más repetida en el equipo: {ind} ({n})")
        return {"nivel": nivel, "avatar": avatar, "personas_analizadas": [u["id"] for u, _ in perfiles],
                "macrodominios_objetivo": objetivo,
                "competencias_mando": {"liderazgo": cfg["liderazgo"], "planificacion": cfg["planificacion"], "estrategia": cfg["estrategia"]},
                "foco_del_puesto": cfg["foco"], "estilo_de_liderazgo": [estilo.get(m, m) for m in top_mot],
                "evidencias": evid, "criterios_excluidos": list(ATRIBUTOS_PROHIBIDOS), "revision_humana": True,
                "nota": "Avatar del puesto de mando basado en datos agregados del equipo. No evalúa candidatos. Decide una persona."}

    # ------------------------------------------------------ selección de candidatos
    def open_hiring_process(self, actor, perfil, puesto, now):
        if actor["rol"] not in ("admin_empresa", "director", "responsable"):
            raise PermissionDenied("seleccion")
        return self._new("hiring_processes", tenant_id=actor["tenant_id"], puesto=puesto, creado=now, autor=actor["id"],
                         objetivo=dict(perfil["macrodominios_objetivo"]), estado="abierto", candidatos={}, decision=None)

    def add_candidate(self, actor, proceso_id, ref, informe_dna, consentimiento, now, **otros):
        """Solo se guarda lo necesario: referencia, informe DNA del test y consentimiento.
        Cualquier otro dato (edad, sexo, nacionalidad…) se descarta (minimización, RGPD art. 5)."""
        pr = self._get("hiring_processes", proceso_id)
        self._same_tenant(actor, pr)
        if not consentimiento:
            pr["candidatos"][ref] = {"ref": ref, "estado": "excluido_sin_consentimiento"}
            return pr["candidatos"][ref]
        cand = {"ref": ref, "dna": {"macrodominios": dict(informe_dna["macrodominios"]),
                                    "motivacion": list(informe_dna.get("motivacion", []))},
                "estado": "preseleccion", "entrevista": None, "alta": now}
        pr["candidatos"][ref] = cand
        self.audit.append({"tenant_id": pr["tenant_id"], "user_id": actor["id"], "accion": "candidato", "entidad": "hiring",
                           "entidad_id": proceso_id, "ts": now, "descartados": sorted(otros)})
        return cand

    def _fit(self, objetivo, dna):
        detalle, deficit = {}, []
        for d, obj in objetivo.items():
            v = dna["macrodominios"].get(d, 0)
            detalle[d] = {"objetivo": obj, "candidato": v, "brecha": max(0, obj - v)}
            deficit.append(max(0, obj - v))
        return round(100 - sum(deficit) / len(deficit), 1), detalle

    def record_interview(self, actor, proceso_id, ref, puntuacion, notas, now):
        pr = self._get("hiring_processes", proceso_id)
        self._same_tenant(actor, pr)
        if not 0 <= puntuacion <= 10:
            raise CRMError("puntuación 0-10")
        pr["candidatos"][ref].update(entrevista={"puntuacion": puntuacion, "entrevistador": actor["id"], "notas": notas, "ts": now},
                                     estado="entrevistado")

    def candidate_report(self, actor, proceso_id):
        """Apoyo a la decisión: encaje explicado por macrodominio. Ranking final solo con entrevista humana."""
        pr = self._get("hiring_processes", proceso_id)
        self._same_tenant(actor, pr)
        filas = []
        for c in pr["candidatos"].values():
            if c["estado"].startswith("excluido") or c["estado"] == "suprimido":
                continue
            fit, det = self._fit(pr["objetivo"], c["dna"])
            fila = {"ref": c["ref"], "encaje_dna": fit, "detalle": det, "entrevista": c["entrevista"]["puntuacion"] if c["entrevista"] else None}
            fila["puntuacion_combinada"] = round(0.6 * fit + 4 * c["entrevista"]["puntuacion"], 1) if c["entrevista"] else None
            filas.append(fila)
        pre = sorted(filas, key=lambda f: -f["encaje_dna"])
        final = sorted([f for f in filas if f["puntuacion_combinada"] is not None], key=lambda f: -f["puntuacion_combinada"])
        return {"preseleccion": pre, "ranking_final": final,
                "aviso": "El ranking final solo incluye candidatos entrevistados por una persona. La decisión es humana."}

    def record_hiring_decision(self, actor, proceso_id, ref, justificacion, now):
        pr = self._get("hiring_processes", proceso_id)
        self._same_tenant(actor, pr)
        if actor["rol"] not in ("admin_empresa", "director", "responsable"):
            raise PermissionDenied("decision")
        c = pr["candidatos"].get(ref)
        if not c or not c.get("entrevista"):
            raise CRMError("Solo se puede elegir a un candidato entrevistado")
        if not justificacion or len(justificacion.strip()) < 20:
            raise CRMError("La decisión requiere una justificación")
        rk = self.candidate_report(actor, proceso_id)["ranking_final"]
        pr.update(decision={"ref": ref, "por": actor["id"], "ts": now, "justificacion": justificacion,
                            "posicion_en_ranking": next(i + 1 for i, f in enumerate(rk) if f["ref"] == ref)},
                  estado="cerrado", cerrado=now)
        self.audit.append({"tenant_id": pr["tenant_id"], "user_id": actor["id"], "accion": "decision_seleccion",
                           "entidad": "hiring", "entidad_id": proceso_id, "ts": now})

    def purge_candidates(self, now):
        for pr in self.t["hiring_processes"].values():
            if pr["estado"] == "cerrado" and now - pr["cerrado"] > RETENCION_CANDIDATOS:
                for ref, c in pr["candidatos"].items():
                    if ref != (pr["decision"] or {}).get("ref") and c["estado"] != "suprimido":
                        pr["candidatos"][ref] = {"ref": ref, "estado": "suprimido"}

    # ------------------------------------------------------ importación
    def import_data(self, actor, filas, now):
        """Importa clientes, contactos, oportunidades e histórico (Excel/otro CRM). Informe de resultado.
        Botón interno: solo lo usa el equipo de implantación de Comercial DNA."""
        if actor["rol"] != "implantador_nea":
            raise PermissionDenied("importar (uso interno de implantación)")
        tid = actor["tenant_id"]
        terr = {t["nombre"]: t for t in self.t["territories"].values() if t["tenant_id"] == tid}
        users = {u["nombre"]: u for u in self.t["users"].values() if u["tenant_id"] == tid}
        cifs = {a["cif"]: a for a in self.t["accounts"].values() if a["tenant_id"] == tid and a["cif"]}
        res = {"clientes": 0, "duplicados": 0, "oportunidades": 0, "actividades": 0, "errores": []}
        for i, f in enumerate(filas, 1):
            if f.get("provincia") not in terr or f.get("comercial") not in users:  # (los históricos ya existen como usuarios inactivos)
                res["errores"].append((i, "provincia o comercial desconocido"))
                continue
            owner = users[f["comercial"]]
            if f.get("cif") in cifs and not f.get("ref"):
                acc = cifs[f["cif"]]
                res["duplicados"] += 1
            else:
                acc = self._new("accounts", tenant_id=tid, nombre=f["nombre"], cif=f.get("cif"),
                                territory_id=terr[f["provincia"]]["id"], owner_id=owner["id"], origen="importacion",
                                creado=f.get("creado", now), ref_origen=f.get("ref"),
                                posible_duplicado=cifs[f["cif"]]["id"] if f.get("cif") in cifs else None)
                if acc["posible_duplicado"]:
                    res["duplicados"] += 1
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
                if STAGE_TYPE[d["stage"]] == "abierta":  # checklist de arranque: cada oportunidad importada abierta pide próxima acción
                    tk = self._new("tasks", tenant_id=tid, user_id=owner["id"], titulo="Definir próxima acción (importada)",
                                   vence=(now + timedelta(days=7)).date(), estado="pendiente", deal_id=d["id"],
                                   account_id=acc["id"], creado=now, origen="importacion")
                    self.tasks_by_deal[d["id"]].append(tk)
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
        cal = self._forecast_calibrado(actor, desde, hasta)
        return {"importe_ponderado": round(total, 2), "oportunidades": n, **cal}

    def _forecast_calibrado(self, actor, desde, hasta):
        """Previsión aprendida del histórico de la empresa: probabilidad real de ganar desde cada etapa y días
        reales hasta el cierre (con prudencia hacia los valores por defecto mientras hay poco histórico), más el
        negocio nuevo que suele crearse y cerrarse dentro de un periodo de la misma duración."""
        tz = self.tz(actor["tenant_id"])
        visibles = [d for d in self.t["deals"].values() if d["tenant_id"] == actor["tenant_id"]
                    and self.can_view_account(actor, self.t["accounts"][d["account_id"]])]
        empresa = [d for d in self.t["deals"].values() if d["tenant_id"] == actor["tenant_id"]]
        hoy = datetime.combine(desde, datetime.min.time(), tzinfo=tz)
        cerradas = [d for d in empresa if STAGE_TYPE[d["stage"]] != "abierta" and d.get("cierre") and d["cierre"] < hoy]
        prob, dias = {}, {}
        for st, p0 in PROB_ETAPA.items():
            pasaron = [d for d in cerradas if any(x == st for x, _ in d["historial"])]
            ganadas = [d for d in pasaron if d["stage"] == "ganada"]
            prob[st] = (len(ganadas) + 10 * p0) / (len(pasaron) + 10)
            dur = sorted((d["cierre"] - next(ts for x, ts in d["historial"] if x == st)).days for d in ganadas)
            med = dur[len(dur) // 2] if dur else 45
            dias[st] = (len(dur) * med + 5 * 45) / (len(dur) + 5)
        pipeline = 0.0
        for d in visibles:
            if STAGE_TYPE[d["stage"]] != "abierta":
                continue
            prevista = (d["historial"][-1][1] + timedelta(days=dias[d["stage"]])).astimezone(tz).date()
            if prevista < desde:  # vencida: se reparte dentro del periodo, con la probabilidad de su etapa
                prevista = desde
            if prevista <= hasta:
                pipeline += d["importe"] * prob[d["stage"]]
        largo = (hasta - desde).days + 1
        ini_hist = hoy - timedelta(days=largo)
        nuevo = sum(d["importe"] for d in visibles if d["stage"] == "ganada" and d.get("cierre")
                    and ini_hist <= d["creado"] and d["cierre"] < hoy)
        return {"prevision": round(pipeline + nuevo, 2), "prevision_pipeline": round(pipeline, 2),
                "prevision_negocio_nuevo": round(nuevo, 2),
                "probabilidades_aprendidas": {k: round(v, 2) for k, v in prob.items()}}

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
            self._audit(actor, f"rol_equipo:{r}", "users", u, None)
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
                     contact_id=None, deal_id=None, origen="web", tipo="reunion", video=None, invitados=(),
                     recurrencia=None, ubicacion=None, recordar_cliente=False, _serie=None):
        self.require(actor["tenant_id"], "calendar")
        if recurrencia and _serie is None:
            serie = self._new("event_series", tenant_id=actor["tenant_id"], user_id=actor["id"], regla=dict(recurrencia), creado=now)
            return [self.create_event(actor, titulo, f, minutos, now, alarmas, canales, contact_id, deal_id, origen, tipo,
                                      video, invitados, None, ubicacion, recordar_cliente, _serie=serie["id"])
                    for f in self._expand(inicio_local, recurrencia)]
        tz = self.tz(actor["tenant_id"])
        inicio = inicio_local.replace(tzinfo=tz).astimezone(UTC)
        if canales is None:
            canales = actor["prefs"]["canales_alarma"]
        if video is None:
            video = tipo == "reunion" and bool(actor["prefs"].get("video"))
        ev = self._new("events", tenant_id=actor["tenant_id"], user_id=actor["id"], titulo=titulo,
                       inicio=inicio, fin=inicio + timedelta(minutes=minutos), contact_id=contact_id,
                       deal_id=deal_id, canales=list(canales), origen=origen, creado=now, tipo=tipo,
                       video=self._video_link(actor) if video else None, ubicacion=ubicacion,
                       invitados=[{"ref": i, "rsvp": "pendiente"} for i in invitados], serie_id=_serie,
                       recordar_cliente=recordar_cliente, rev=0, estado="programada", avisos=[],
                       alarmas=[{"min": m, "enviada": None} for m in alarmas])
        ev["conflictos"] = self._conflicts(ev)
        dia = inicio.astimezone(tz).date()
        if dia in self.holidays[actor["tenant_id"]]:
            ev["avisos"].append("festivo")
        if self.is_absent(actor, dia):
            ev["avisos"].append("ausencia")
        for inv in invitados:  # invitado interno ausente ese día
            iu = self.t["users"].get(inv) if isinstance(inv, int) else None
            if iu and self.is_absent(iu, dia):
                ev["avisos"].append(f"invitado_ausente:{inv}")
        self._schedule_alarms(ev)
        self._audit(actor, "crear", "events", ev, now)
        return ev

    @staticmethod
    def _expand(inicio_local, regla):
        """Recurrencia simple (diaria/semanal/mensual) en hora local: respeta el cambio de hora."""
        freq, n, k = regla["freq"], regla.get("count", 10), regla.get("intervalo", 1)
        out, f = [], inicio_local
        while len(out) < n:
            out.append(f)
            if freq == "daily":
                f = f + timedelta(days=k)
            elif freq == "weekly":
                f = f + timedelta(weeks=k)
            else:
                m = f.month - 1 + k
                f = f.replace(year=f.year + m // 12, month=m % 12 + 1)
        return out

    def _video_link(self, actor):
        prov = actor["prefs"].get("video") or "meet"
        code = f"{actor['tenant_id']:03d}{next(self._ids):07d}"
        url = {"meet": f"https://meet.google.com/crm-{code}", "teams": f"https://teams.microsoft.com/l/meetup-join/crm-{code}",
               "zoom": f"https://zoom.us/j/{code}"}[prov]
        return {"proveedor": prov, "url": url, "unirse": url}

    def _conflicts(self, ev):
        u = self.t["users"][ev["user_id"]]
        buf = timedelta(minutes=u["prefs"].get("buffer_min", 0))
        return [o["id"] for o in self.t["events"].values()
                if o["id"] != ev["id"] and o["user_id"] == ev["user_id"] and o.get("estado", "programada") == "programada"
                and ev["inicio"] < o["fin"] + buf and o["inicio"] < ev["fin"] + buf]

    def _schedule_alarms(self, ev):
        for i, al in enumerate(ev["alarmas"]):
            heapq.heappush(self._alarm_heap, (ev["inicio"] - timedelta(minutes=al["min"]), ev["id"], i, ev["rev"]))
        if ev.get("recordar_cliente") and ev.get("contact_id"):
            heapq.heappush(self._alarm_heap, (ev["inicio"] - timedelta(hours=24), ev["id"], -1, ev["rev"]))

    def reschedule_event(self, actor, event_id, nuevo_inicio_local, now):
        ev = self._get("events", event_id)
        self._same_tenant(actor, ev)
        if ev["user_id"] != actor["id"] and actor["rol"] not in ("director", "admin_empresa"):
            raise PermissionDenied("evento")
        dur = ev["fin"] - ev["inicio"]
        ev["inicio"] = nuevo_inicio_local.replace(tzinfo=self.tz(ev["tenant_id"])).astimezone(UTC)
        ev["fin"] = ev["inicio"] + dur
        ev["rev"] += 1
        for al in ev["alarmas"]:
            al["enviada"] = None
        ev.pop("recordatorio_cliente_enviado", None)
        ev["conflictos"] = self._conflicts(ev)
        self._schedule_alarms(ev)
        for inv in ev["invitados"]:
            inv["rsvp"] = "pendiente"
        self._audit(actor, "reprogramar", "events", ev, now)
        return ev

    def cancel_event(self, actor, event_id, now):
        ev = self._get("events", event_id)
        self._same_tenant(actor, ev)
        ev["estado"] = "cancelada"
        ev["rev"] += 1

    def mark_no_show(self, actor, event_id, now):
        ev = self._get("events", event_id)
        self._same_tenant(actor, ev)
        ev["estado"] = "no_presentado"

    def rsvp(self, event_id, ref, respuesta):
        ev = self._get("events", event_id)
        for inv in ev["invitados"]:
            if inv["ref"] == ref:
                inv["rsvp"] = respuesta

    def run_alarms(self, now):
        while self._alarm_heap and self._alarm_heap[0][0] <= now:
            _, ev_id, i, rev = heapq.heappop(self._alarm_heap)
            ev = self.t["events"].get(ev_id)
            if not ev or ev["rev"] != rev or ev["estado"] != "programada":
                continue  # reprogramada o cancelada: la alarma antigua no suena
            loc = self.local(ev["tenant_id"], ev["inicio"])
            enlace = f" · Unirse: {ev['video']['unirse']}" if ev.get("video") else ""
            if i == -1:
                self._client_reminder(ev, loc, enlace, now)
                continue
            if ev["alarmas"][i]["enviada"]:
                continue
            ev["alarmas"][i]["enviada"] = now
            u = self.t["users"][ev["user_id"]]
            grabar = ""
            if ev.get("tipo") != "tarea" and self.has(ev["tenant_id"], "llamadas"):
                grabar = " · Recuerda grabar la reunión con el CRM (avisa antes a los asistentes)"
            for canal in ev["canales"]:
                self._wa_or_push(u, canal, f"Recordatorio: {ev['titulo']} a las {loc:%H:%M}{enlace}{grabar}", now, "alarma")

    def _client_reminder(self, ev, loc, enlace, now):
        con = self.t["contacts"].get(ev["contact_id"])
        if not con or not self.has(ev["tenant_id"], "recordatorio_cliente") or con.get("suprimido"):
            return
        texto = f"Le recordamos su cita del {loc:%d/%m} a las {loc:%H:%M}{enlace}"
        if con.get("whatsapp_optin") and con.get("telefono"):
            self.outbox.append({"tenant_id": ev["tenant_id"], "user_id": None, "canal": "whatsapp", "texto": texto, "ts": now,
                                "tipo": "recordatorio_cliente", "phone": con["telefono"], "ref": ev["id"],
                                "plantilla": "recordatorio_cita_cliente"})
        elif con.get("email"):  # transaccional (cita que el cliente reservó): permitido aunque se diera de baja del marketing
            self.outbox.append({"tenant_id": ev["tenant_id"], "user_id": None, "canal": "email", "texto": texto, "ts": now,
                                "tipo": "recordatorio_cliente", "phone": None, "ref": ev["id"], "email": con["email"],
                                "transaccional": True})
        else:
            return
        ev["recordatorio_cliente_enviado"] = now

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
        if not from_phone:
            raise CRMError("Mensaje sin número de origen")
        user = next((u for u in self.t["users"].values() if u["tenant_id"] == tenant["id"] and u["movil"]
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
        espera = self._last_cmd(user, {"falta_importe"})
        if espera and now - espera["creado"] <= CMD_TTL:
            r = self._completar_importe(user, tenant, espera, text, now)
            if r:
                return r
        if low in ("sí", "si", "confirmar", "sí, confirmar", "ok"):
            return self.wa_confirm(user, now)
        if low.isdigit():
            return self.wa_choose(user, int(low), now)
        for old in self.t["ai_commands"].values():  # una orden nueva sustituye a las pendientes
            if old["user_id"] == user["id"] and old["estado"] in ("pendiente", "aclaracion", "falta_importe"):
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
        elif any(a["tipo"] == "pregunta" for a in acciones):
            cmd["estado"] = "falta_importe"  # se espera la cifra en el siguiente mensaje; nada se escribe aún
            resp = next(a["texto"] for a in acciones if a["tipo"] == "pregunta")
        elif not acciones:
            cmd["estado"] = "vacio"
            resp = "No he entendido ninguna acción. ¿Puedes reformularlo?"
        else:
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(a) for a in acciones) + f" [Sí, confirmar → confirmar:{cmd['id']}]"
        self._reply(tenant, from_phone, resp, now, user)
        return {"estado": cmd["estado"], "cmd": cmd, "respuesta": resp}

    def _completar_importe(self, user, tenant, cmd, text, now):
        """El comercial responde con la cifra que faltaba («4.500», «4.500 euros», «4 mil»)."""
        preg = next(a for a in cmd["acciones"] if a["tipo"] == "pregunta")
        cifra = text.strip().lower().replace("€", " euros")
        if "euro" not in cifra and "mil" not in cifra:
            cifra += " euros"
        nuevas = [a for a in interpreter.interpret(self, user, f"he cerrado con {preg['nombre']} por {cifra}", now) if a["tipo"] == "venta"]
        if not nuevas:
            return None  # no era una cifra: se trata como mensaje nuevo
        cmd["acciones"] = [a for a in cmd["acciones"] if a["tipo"] != "pregunta"] + nuevas
        pend = [a for a in cmd["acciones"] if a.get("candidatos")]
        cmd["estado"] = "aclaracion" if pend else "pendiente"
        cmd["creado_confirmable"] = now
        if pend:
            opts = "; ".join(f"{i + 1}) {c['etiqueta']}" for i, c in enumerate(pend[0]["candidatos"]))
            resp = f"Hay varias coincidencias para «{pend[0]['nombre']}»: {opts}. Responde con el número."
        else:
            resp = "¿Confirmo? " + " | ".join(interpreter.describe(a) for a in cmd["acciones"]) + f" [Sí, confirmar → confirmar:{cmd['id']}]"
        self._reply(tenant, user["movil"], resp, now, user)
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
        self.purge_candidates(now)
        if hasattr(self, "run_quote_followups"):
            self.run_quote_followups(now)
        self._purge_recordings(now)
        if hasattr(self, "_purge_plaud"):
            self._purge_plaud(now)
            self._purge_meeting_recordings(now)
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
    # seguimiento a 5 días: indicador estable (poco ruido) → se mide sobre los seguimientos que se dejan de hacer
    # (medido en 8 años simulados; «próxima acción» es más ruidoso y mantiene el umbral relativo)
    UMBRAL_FALLOS = {"seguimiento_5d_pct": (1.6, 0.07)}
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

    def twin_indicators(self, user, now, ventana=30):
        start = now - timedelta(days=ventana)
        dias = self.effective_days(user, start, now)
        acts = [a for a in self.act_by_user[user["id"]] if start <= a["ts"] <= now]
        contactos = sum(1 for a in acts if a["tipo"] in ("llamada", "whatsapp", "email"))
        visitas = sum(1 for a in acts if a["tipo"] == "visita")
        deals = [d for d in self.t["deals"].values() if d["owner_id"] == user["id"]]
        prop, ok = 0, 0
        for d in deals:
            t_prop = next((ts for s, ts in d["historial"] if s == "propuesta"), None)
            if t_prop is None or not (now - timedelta(days=2 * ventana) <= t_prop):
                continue
            limite = self.add_working_days(user, t_prop, 5)  # 5 días laborables efectivos
            if limite > now:
                continue
            prop += 1
            # cuenta como seguimiento cualquier contacto o un avance de etapa posterior a la propuesta
            if any((a["tipo"] in CONTACT_TYPES or (a["tipo"] == "cambio_etapa" and a["resumen"] != "propuesta"))
                   and t_prop < a["ts"] <= limite for a in self.act_by_deal[d["id"]]):
                ok += 1
        # oportunidades heredadas: 30 días de gracia (su atraso no es del nuevo responsable)
        abiertas = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"
                    and not (d.get("heredado_ts") and now - d["heredado_ts"] < timedelta(days=30))]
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

    def set_twin_sensitivity(self, actor, nivel):
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("sensibilidad")
        if nivel not in SENSIBILIDAD_TWIN:
            raise CRMError("nivel no válido")
        self.t["tenants"][actor["tenant_id"]]["twin_sensibilidad"] = nivel
        self._audit(actor, "twin_sensibilidad", "tenants", self.t["tenants"][actor["tenant_id"]], None)

    def _significant_low(self, ind, val, exp, real, tenant_id=None):
        """Desviación significativa por debajo de lo esperado, según la sensibilidad elegida por la empresa."""
        alfa = SENSIBILIDAD_TWIN[self.t["tenants"][tenant_id].get("twin_sensibilidad", "conservadora")] if tenant_id else 0.01
        if ind in ("contactos_semana", "visitas_mes"):
            per = 5 if ind == "contactos_semana" else 21
            dias = real["dias_efectivos"]
            return self._poisson_cdf(val * dias / per, exp * dias / per) < alfa
        n = real["_n"][ind]
        return self._binom_cdf(round(val * n), n, min(exp, 0.999)) < alfa

    def _por_debajo(self, ind, val, exp):
        """Magnitud mínima de la desviación. En porcentajes cercanos al 100 % se mide sobre lo que se deja
        de hacer: pasar de fallar el 10 % al 19 % es casi el doble, aunque solo baje 9 puntos."""
        if ind in self.UMBRAL_FALLOS:
            veces, puntos = self.UMBRAL_FALLOS[ind]
            return (1 - val) >= (1 - exp) * veces and (exp - val) >= puntos
        return val < exp * (1 - self.UMBRAL[ind])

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
            largo = None
            for ind, exp in u["expectativas"].items():
                val = real[ind]
                if val is None:
                    continue  # sin datos suficientes: no se evalúa
                abierta = next((a for a in self.t["twin_alerts"].values() if a["user_id"] == u["id"]
                                and a["indicador"] == ind and a["estado"] == "abierta"), None)
                bajo = self._por_debajo(ind, val, exp)
                signif = bajo and self._significant_low(ind, val, exp, real, tenant_id)
                if bajo and not signif:
                    # desviación moderada y persistente: con 30 días no hay muestra suficiente; se contrasta
                    # con 90 días (mismo nivel de significación), exigiendo que también ahí esté por debajo del umbral
                    if largo is None:
                        largo = self.twin_indicators(u, now, ventana=90)
                    vl = largo[ind]
                    signif = (vl is not None and self._por_debajo(ind, vl, exp)
                              and self._significant_low(ind, vl, exp, largo, tenant_id))
                if signif:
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


from .premium import CumplimientoMixin, GrabacionesMixin, PlaudMixin, FelicitacionesMixin, HandoverMixin, ImplantacionMixin, MarcaMixin, MigracionMixin, PremiumMixin, PresupuestosMixin  # noqa: E402

for _mx in (PremiumMixin, HandoverMixin, ImplantacionMixin, MigracionMixin, FelicitacionesMixin, PresupuestosMixin, MarcaMixin, CumplimientoMixin, PlaudMixin, GrabacionesMixin):
    for _k, _v in _mx.__dict__.items():
        if not _k.startswith("__"):
            setattr(CRM, _k, _v)
