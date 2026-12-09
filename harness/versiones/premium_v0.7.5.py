"""Funciones v0.6: agenda premium (reservas, disponibilidad), llamadas con grabación y resumen,
secuencias de email y asistente de IA sobre los datos del CRM.

Se añaden a la clase CRM al final de model.py.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

RESERVA_HORARIO = (9, 19)          # franja que se ofrece a clientes externos
RESERVA_ANTELACION = timedelta(hours=2)
RESERVA_BUFFER = timedelta(minutes=15)
RETENCION_GRABACIONES = timedelta(days=90)
EMAIL_HORARIO = (9, 19)


class PremiumMixin:
    # ------------------------------------------------------------ disponibilidad y reservas
    def _busy(self, user_id, desde, hasta):
        return [(e["inicio"], e["fin"]) for e in self.t["events"].values()
                if e["user_id"] == user_id and e.get("estado", "programada") == "programada"
                and e["inicio"] < hasta and e["fin"] > desde]

    def availability(self, user, desde, dias, duracion, now):
        """Huecos libres para clientes: laborables, sin festivos ni ausencias, franja 9-19, con margen entre citas."""
        from .model import UTC
        tz = self.tz(user["tenant_id"])
        slots = []
        for k in range(dias):
            d = desde + timedelta(days=k)
            if d.weekday() >= 5 or d in self.holidays[user["tenant_id"]] or self.is_absent(user, d):
                continue
            day0 = datetime.combine(d, time(0)).replace(tzinfo=tz).astimezone(UTC)
            ocupado = self._busy(user["id"], day0, day0 + timedelta(days=1, hours=2))
            for m in range(RESERVA_HORARIO[0] * 60, RESERVA_HORARIO[1] * 60 - duracion + 1, 30):
                ini = datetime.combine(d, time(m // 60, m % 60)).replace(tzinfo=tz).astimezone(UTC)
                fin = ini + timedelta(minutes=duracion)
                if ini < now + RESERVA_ANTELACION:
                    continue
                if any(ini < b + RESERVA_BUFFER and a < fin + RESERVA_BUFFER for a, b in ocupado):
                    continue
                slots.append(ini)
        return slots

    def create_booking_page(self, actor, duracion=30, dias=14, video=True):
        self.require(actor["tenant_id"], "reservas")
        token = f"rsv-{next(self._ids)}"
        self.t["booking_pages"][token] = {"id": token, "tenant_id": actor["tenant_id"], "user_id": actor["id"],
                                          "duracion": duracion, "dias": dias, "video": video, "activa": True}
        return token

    def booking_slots(self, token, now):
        pg = self.t["booking_pages"][token]
        u = self.t["users"][pg["user_id"]]
        hoy = self.local(u["tenant_id"], now).date()
        return self.availability(u, hoy, pg["dias"], pg["duracion"], now)

    def book_slot(self, token, inicio_utc, cliente, now):
        from .model import CRMError
        pg = self.t["booking_pages"].get(token)
        if not pg or not pg["activa"] or not self.t["users"][pg["user_id"]]["activo"]:
            raise CRMError("Página de reservas no disponible")
        if inicio_utc not in set(self.booking_slots(token, now)):
            raise CRMError("Ese hueco ya no está disponible")
        u = self.t["users"][pg["user_id"]]
        loc = self.local(u["tenant_id"], inicio_utc).replace(tzinfo=None)
        ev = self.create_event(u, f"Reunión con {cliente['nombre']}", loc, pg["duracion"], now, tipo="reunion",
                               video=pg["video"], invitados=[cliente["email"]], origen="reserva",
                               contact_id=cliente.get("contact_id"), recordar_cliente=True)
        enlace = f" Enlace: {ev['video']['unirse']}" if ev.get("video") else ""
        self.outbox.append({"tenant_id": u["tenant_id"], "user_id": None, "canal": "email", "tipo": "confirmacion_reserva",
                            "texto": f"Cita confirmada el {self.local(u['tenant_id'], ev['inicio']):%d/%m %H:%M}.{enlace}",
                            "ts": now, "phone": None, "ref": ev["id"], "email": cliente["email"]})
        self._send(u["tenant_id"], u["id"], "push", f"Nueva reserva: {cliente['nombre']}", now, tipo="reserva", ref=ev["id"])
        return ev

    def free_busy(self, actor, user_id, desde, hasta):
        """Agenda del equipo: los compañeros ven ocupado/libre; el propio usuario y dirección ven el detalle."""
        from .model import PermissionDenied
        u = self._get("users", user_id)
        if u["tenant_id"] != actor["tenant_id"]:
            raise PermissionDenied("agenda")
        detalle = actor["id"] == user_id or actor["rol"] in ("director", "admin_empresa") or u.get("manager_id") == actor["id"]
        out = []
        for e in self.t["events"].values():
            if e["user_id"] == user_id and e.get("estado", "programada") == "programada" and e["inicio"] < hasta and e["fin"] > desde:
                out.append({"inicio": e["inicio"], "fin": e["fin"], **({"titulo": e["titulo"], "video": e.get("video")} if detalle else {"titulo": "Ocupado"})})
        return sorted(out, key=lambda x: x["inicio"])

    # ------------------------------------------------------------ llamadas
    def update_contact(self, actor, contact_id, **campos):
        con = self._get("contacts", contact_id)
        self.get_account(actor, con["account_id"])
        for k in ("email", "whatsapp_optin", "telefono"):
            if k in campos:
                con[k] = campos[k]
        return con

    @staticmethod
    def _summarize(texto):
        frases = [f.strip() for f in re.split(r"(?<=[.!?])\s+", texto) if f.strip()]
        comp = [f for f in frases if re.search(r"\b(enviar|mandar|llamar|presupuesto|reuni[oó]n|visita|demo)\b", f, re.I)]
        return " ".join(frases[:2]), comp

    def call(self, actor, contact_id, now, duracion_s, acepta_grabacion, transcripcion=None):
        """Llamada desde el CRM: siempre se reproduce el aviso legal; solo se graba si el cliente lo acepta.
        El resumen se hace sobre el contenido; nunca se analiza la voz ni las emociones (AI Act)."""
        self.require(actor["tenant_id"], "llamadas")
        con = self._get("contacts", contact_id)
        acc = self.get_account(actor, con["account_id"])
        grabada = bool(acepta_grabacion)
        resumen, compromisos = self._summarize(transcripcion) if grabada and transcripcion else (None, [])
        act = self.log_activity(actor, "llamada", now, account_id=acc["id"], contact_id=contact_id, origen="telefonia",
                                resumen=resumen or "Llamada sin grabación")
        return self._new("calls", tenant_id=actor["tenant_id"], user_id=actor["id"], contact_id=contact_id,
                         activity_id=act["id"], ts=now, duracion_s=duracion_s, aviso_grabacion=True, grabada=grabada,
                         grabacion=f"rec://{act['id']}" if grabada else None,
                         transcripcion=transcripcion if grabada else None, resumen=resumen,
                         compromisos_propuestos=compromisos, purgada=None)

    def _purge_recordings(self, now):
        for c in self.t["calls"].values():
            if c["grabada"] and not c["purgada"] and now - c["ts"] > RETENCION_GRABACIONES:
                c.update(grabacion=None, transcripcion=None, purgada=now)  # el resumen queda en la ficha

    # ------------------------------------------------------------ secuencias de email
    def create_sequence(self, actor, nombre, pasos):
        self.require(actor["tenant_id"], "secuencias_email")
        return self._new("sequences", tenant_id=actor["tenant_id"], nombre=nombre, pasos=list(pasos), autor=actor["id"])

    def enroll(self, actor, contact_id, seq_id, now):
        from .model import CRMError
        con = self._get("contacts", contact_id)
        self.get_account(actor, con["account_id"])
        if not con.get("email"):
            raise CRMError("El contacto no tiene email")
        if con.get("baja_comercial") or con.get("suprimido"):
            raise CRMError("El contacto se dio de baja de comunicaciones comerciales")
        if any(e["contact_id"] == contact_id and e["estado"] == "activa" for e in self.t["enrollments"].values()):
            raise CRMError("Ya está en una secuencia activa")
        seq = self._get("sequences", seq_id)
        return self._new("enrollments", tenant_id=con["tenant_id"], contact_id=contact_id, seq_id=seq_id, user_id=actor["id"],
                         paso=0, estado="activa", inicio=now, proximo=now + timedelta(days=seq["pasos"][0]["dias"]))

    def email_inbound(self, contact_id, now, tipo="respuesta"):
        con = self._get("contacts", contact_id)
        if tipo == "baja":
            con["baja_comercial"] = now
        for e in self.t["enrollments"].values():
            if e["contact_id"] == contact_id and e["estado"] == "activa":
                e["estado"] = "baja" if tipo == "baja" else "respondida"
                e["fin"] = now
                if tipo == "respuesta":
                    self._send(e["tenant_id"], e["user_id"], "push", f"{con['nombre']} ha respondido a tu secuencia", now, tipo="bandeja")

    def _tenant_business(self, tenant_id, now, franja):
        loc = self.local(tenant_id, now)
        return loc.weekday() < 5 and loc.date() not in self.holidays[tenant_id] and franja[0] <= loc.hour < franja[1]

    def run_sequences(self, now):
        for e in self.t["enrollments"].values():
            if e["estado"] != "activa" or e["proximo"] > now or not self._tenant_business(e["tenant_id"], now, EMAIL_HORARIO):
                continue
            con = self.t["contacts"][e["contact_id"]]
            if con.get("baja_comercial") or con.get("suprimido"):
                e["estado"] = "baja"
                continue
            seq = self.t["sequences"][e["seq_id"]]
            paso = seq["pasos"][e["paso"]]
            nombre = con["nombre"].split()[0]
            texto = paso["cuerpo"].replace("{nombre}", nombre) + "\n\nSi no desea recibir más comunicaciones: [Darse de baja]"
            self.outbox.append({"tenant_id": e["tenant_id"], "user_id": None, "canal": "email", "tipo": "secuencia",
                                "texto": texto, "asunto": paso["asunto"].replace("{nombre}", nombre), "ts": now,
                                "phone": None, "ref": e["id"], "email": con["email"]})
            e["paso"] += 1
            if e["paso"] >= len(seq["pasos"]):
                e["estado"] = "completada"
            else:
                e["proximo"] = e["inicio"] + timedelta(days=seq["pasos"][e["paso"]]["dias"])

    # ------------------------------------------------------------ asistente de IA
    def ask(self, actor, pregunta, now):
        """Asistente sobre los datos del CRM. En producción: LLM con herramientas limitadas a los permisos
        del usuario. Aquí, un intérprete determinista con exactamente las mismas reglas de alcance."""
        from .model import PROB_ETAPA, STAGE_TYPE
        self.require(actor["tenant_id"], "asistente_ia")
        tid, q = actor["tenant_id"], pregunta.lower()
        tz = self.tz(tid)
        hoy = self.local(tid, now).date()
        if "este mes" in q:
            ini = hoy.replace(day=1)
        elif "este trimestre" in q:
            ini = date(hoy.year, 3 * ((hoy.month - 1) // 3) + 1, 1)
        else:
            ini = date(hoy.year, 1, 1)
        terr = next((t for t in self.t["territories"].values() if t["tenant_id"] == tid and t["nombre"].lower() in q), None)
        if terr and actor["rol"] not in ("director", "admin_empresa") and terr["id"] not in actor["territory_ids"]:
            return {"respuesta": f"No tienes acceso a los datos de {terr['nombre']}.", "denegado": True}

        def en_alcance(d):
            acc = self.t["accounts"][d["account_id"]]
            if d["tenant_id"] != tid or not self.can_view_account(actor, acc):
                return False
            if terr:
                return acc["territory_id"] == terr["id"]
            return actor["rol"] in ("director", "admin_empresa") or d["owner_id"] == actor["id"]

        deals = [d for d in self.t["deals"].values() if en_alcance(d)]
        if "vend" in q:
            won = [d for d in deals if d["stage"] == "ganada" and ini <= d["cierre"].astimezone(tz).date() <= hoy]
            v = round(sum(d["importe"] for d in won), 2)
            return {"respuesta": f"{v:,.2f} € en {len(won)} ventas desde el {ini:%d/%m}", "valor": v, "fuentes": [d["id"] for d in won]}
        if "pipeline" in q or "previsi" in q:
            ab = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"]
            v = round(sum(d["importe"] * PROB_ETAPA[d["stage"]] for d in ab), 2)
            return {"respuesta": f"Pipeline ponderado: {v:,.2f} € en {len(ab)} oportunidades", "valor": v, "fuentes": [d["id"] for d in ab]}
        if "sin próxima acción" in q or "sin proxima accion" in q:
            ab = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"
                  and not any(t["estado"] == "pendiente" for t in self.tasks_by_deal[d["id"]])]
            return {"respuesta": f"{len(ab)} oportunidades sin próxima acción", "valor": len(ab), "fuentes": [d["id"] for d in ab]}
        if "próxima cita" in q or "proxima cita" in q:
            evs = sorted((e for e in self.t["events"].values() if e["user_id"] == actor["id"] and e["inicio"] > now
                          and e.get("estado", "programada") == "programada"), key=lambda e: e["inicio"])
            if not evs:
                return {"respuesta": "No tienes citas próximas.", "valor": None, "fuentes": []}
            e = evs[0]
            return {"respuesta": f"{e['titulo']} el {self.local(tid, e['inicio']):%d/%m a las %H:%M}", "valor": e["id"], "fuentes": [e["id"]]}
        return {"respuesta": "No sé responder a eso todavía. Prueba con ventas, pipeline, próxima cita u oportunidades sin próxima acción.",
                "valor": None, "fuentes": []}


# ------------------------------------------------------------ informe de traspaso (reasignación)
RIESGO_POR_INDICADOR = {  # (riesgo, motivo) a partir del Twin del comercial
    "seguimiento_5d_pct": ("Propuestas que pueden haberse enfriado", "el comercial anterior tenía desviación en seguimiento"),
    "proxima_accion_pct": ("Oportunidades sin plan definido", "el comercial anterior dejaba oportunidades sin próxima acción"),
    "contactos_semana": ("Cartera poco trabajada en las últimas semanas", "el comercial anterior tenía baja actividad de contacto"),
    "visitas_mes": ("Relación presencial floja", "el comercial anterior hacía pocas visitas"),
}


class HandoverMixin:
    def handover_report(self, actor, cuenta, de_id, para_id, now):
        """Informe por cliente al reasignar: historial resumido + hoja de ruta guiada por el Twin del comercial anterior."""
        brief = self._client_brief(cuenta, de_id, para_id, now, traspaso=True)
        return self._new("handover_reports", tenant_id=cuenta["tenant_id"], account_id=cuenta["id"], de=de_id, para=para_id, ts=now,
                         historial=brief["historial"], riesgos=brief["riesgos"], roadmap=brief["roadmap"], autor=actor["id"])

    def client_report(self, actor, account_id, now):
        """Botón «Informe cliente» en cualquier ficha: preparación de visita con historial, riesgos y siguientes pasos.
        Si el cliente es heredado, añade el contexto del traspaso."""
        cuenta = self.get_account(actor, account_id)
        brief = self._client_brief(cuenta, cuenta["owner_id"], cuenta["owner_id"], now, traspaso=False)
        her = [r for r in self.t["handover_reports"].values() if r["account_id"] == account_id]
        if her:
            ult = max(her, key=lambda r: r["ts"])
            brief["traspaso"] = {"de": self.t["users"][ult["de"]]["nombre"], "fecha": ult["ts"], "riesgos_heredados": ult["riesgos"]}
        brief["generado"] = now
        return brief

    def inherited_accounts(self, actor):
        """Pestaña «Clientes heredados»: clientes recibidos por reasignación, con su informe de traspaso."""
        out = {}
        for r in sorted(self.t["handover_reports"].values(), key=lambda r: r["ts"]):
            acc = self.t["accounts"].get(r["account_id"])
            if r["para"] == actor["id"] and acc and acc["owner_id"] == actor["id"]:
                out[acc["id"]] = {"cliente": acc["nombre"], "de": self.t["users"][r["de"]]["nombre"], "fecha": r["ts"], "informe_id": r["id"]}
        return list(out.values())

    def _client_brief(self, cuenta, de_id, para_id, now, traspaso):
        from .model import CONTACT_TYPES, STAGE_TYPE
        tid = cuenta["tenant_id"]
        acts = sorted((a for a in self.t["activities"].values() if a["account_id"] == cuenta["id"]), key=lambda a: a["ts"], reverse=True)
        deals = [d for d in self.t["deals"].values() if d["account_id"] == cuenta["id"]]
        abiertas = [d for d in deals if STAGE_TYPE[d["stage"]] == "abierta"]
        contactos = [a for a in acts if a["tipo"] in CONTACT_TYPES]
        ultimo = contactos[0]["ts"] if contactos else None
        llamadas = [c for c in self.t["calls"].values() if c["contact_id"] and self.t["contacts"].get(c["contact_id"], {}).get("account_id") == cuenta["id"]]
        citas = sorted((e for e in self.t["events"].values() if e.get("estado") == "programada" and e["inicio"] > now and e.get("contact_id")
                        and self.t["contacts"].get(e["contact_id"], {}).get("account_id") == cuenta["id"]), key=lambda e: e["inicio"])
        presupuestos = [q for q in self.t["quotes"].values() if q["deal_id"] in {d["id"] for d in deals}]
        bandeja = [m for m in self.t["wa_inbox"].values() if m.get("contact_id") and self.t["contacts"].get(m["contact_id"], {}).get("account_id") == cuenta["id"]
                   and not m.get("leido")]
        historial = {
            "cliente": cuenta["nombre"],
            "oportunidades_abiertas": [{"id": d["id"], "etapa": d["stage"], "importe": d["importe"]} for d in abiertas],
            "ganadas": sum(1 for d in deals if d["stage"] == "ganada"),
            "ultimo_contacto": ultimo,
            "dias_sin_contacto": (now - ultimo).days if ultimo else None,
            "ultimas_actividades": [{"tipo": a["tipo"], "fecha": a["ts"], "resumen": a["resumen"]} for a in acts[:5]],
            "resumenes_llamadas": [c["resumen"] for c in sorted(llamadas, key=lambda c: c["ts"], reverse=True)[:3] if c["resumen"]],
            "presupuestos": [{"numero": q["numero"], "estado": q["estado"], "total": float(q["total"])} for q in presupuestos],
            "citas_proximas": [{"id": e["id"], "inicio": e["inicio"], "titulo": e["titulo"]} for e in citas],
            "mensajes_sin_leer": len(bandeja),
        }
        # Twin del comercial anterior: alertas de los últimos 90 días → riesgos
        alertas = {a["indicador"] for a in self.t["twin_alerts"].values()
                   if a["user_id"] == de_id and now - a["creado"] <= timedelta(days=90)}
        riesgos = [{"riesgo": RIESGO_POR_INDICADOR[i][0], "motivo": RIESGO_POR_INDICADOR[i][1], "indicador": i} for i in sorted(alertas)]
        rm, n = [], 0
        dst = self.t["users"][para_id]

        def add(prio, accion, dias, motivo):
            rm.append({"prioridad": prio, "accion": accion, "fecha": self.business_deadline(dst, now, 60 * 12 * dias) if dias else now,
                       "motivo": motivo})

        if traspaso:
            add(1, f"Presentarte a {cuenta['nombre']} como nuevo responsable", 1, "Continuidad de la relación tras el traspaso")
        for d in abiertas:
            ult = max((a["ts"] for a in self.act_by_deal[d["id"]] if a["tipo"] in CONTACT_TYPES), default=None)
            if d["stage"] in ("propuesta", "negociacion") and (ult is None or now - ult > timedelta(days=5)):
                add(1, f"Llamar para el seguimiento de la oportunidad en «{d['stage']}» ({d['importe']:.0f} €)", 1,
                    "Propuesta sin seguimiento reciente" + ("; " + RIESGO_POR_INDICADOR["seguimiento_5d_pct"][1] if "seguimiento_5d_pct" in alertas else ""))
            if not any(t["estado"] == "pendiente" for t in self.tasks_by_deal[d["id"]]):
                add(2, f"Definir la próxima acción de la oportunidad en «{d['stage']}»", 2,
                    "Sin próxima acción" + ("; " + RIESGO_POR_INDICADOR["proxima_accion_pct"][1] if "proxima_accion_pct" in alertas else ""))
        for e in citas:
            add(1, f"Confirmar la cita «{e['titulo']}» del {self.local(tid, e['inicio']):%d/%m} y presentarte", 0 if e["inicio"] - now < timedelta(days=2) else 1,
                "Cita heredada (el enlace de videollamada ya es tuyo)" if e.get("video") else "Cita heredada")
        vistos = set()
        for c in sorted(llamadas, key=lambda c: c["ts"], reverse=True):
            if now - c["ts"] > timedelta(days=60):
                continue  # compromisos antiguos: ya figuran en el historial, no en la hoja de ruta
            for comp in c["compromisos_propuestos"]:
                if comp.lower() not in vistos:
                    vistos.add(comp.lower())
                    add(2, f"Revisar compromiso de la llamada del {self.local(tid, c['ts']):%d/%m}: «{comp}»", 3,
                        "Compromiso detectado en el resumen de la llamada")
        if bandeja:
            n = len(bandeja)
            add(1, f"Responder {n} mensaje{'s' if n > 1 else ''} de WhatsApp sin leer", 0, "Mensajes del cliente pendientes")
        if "visitas_mes" in alertas and abiertas:
            add(3, "Proponer una visita presencial", 10, RIESGO_POR_INDICADOR["visitas_mes"][1])
        if "contactos_semana" in alertas and (ultimo is None or now - ultimo > timedelta(days=20)):
            add(2, "Retomar el contacto: llamada de reactivación", 3, RIESGO_POR_INDICADOR["contactos_semana"][1])
        if not rm:
            add(3, "Mantener el contacto: revisión de necesidades" if abiertas else "Explorar nuevas oportunidades (venta cruzada o recompra)", 15,
                "Sin acciones pendientes")
        rm.sort(key=lambda x: (x["prioridad"], x["fecha"]))
        return {"historial": historial, "riesgos": riesgos, "roadmap": rm}

    def get_handover_report(self, actor, report_id):
        from .model import PermissionDenied
        r = self._get("handover_reports", report_id)
        if r["tenant_id"] != actor["tenant_id"] or (actor["id"] != r["para"] and actor["rol"] not in ("director", "admin_empresa")):
            raise PermissionDenied("informe de traspaso")
        return r


# ------------------------------------------------------------ implantación: precios, márgenes y niveles de decisión
class ImplantacionMixin:
    def configure_company(self, actor, catalogo=None, margen_minimo=None, niveles=None, checklists=None, proceso=None):
        """Configuración de implantación: catálogo con coste, margen mínimo, nivel de decisión por rol o persona,
        protocolos (checklist por etapa) y proceso de venta."""
        from .model import PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("implantacion")
        cfg = self.t["tenants"][actor["tenant_id"]].setdefault("implantacion", {"catalogo": {}, "margen_minimo": 0.0, "niveles": {}, "checklists": {}, "proceso": None})
        if catalogo is not None:
            cfg["catalogo"] = {p["sku"]: dict(p) for p in catalogo}
        if margen_minimo is not None:
            cfg["margen_minimo"] = margen_minimo
        if niveles is not None:
            cfg["niveles"] = dict(niveles)
        if checklists is not None:
            cfg["checklists"] = dict(checklists)
        if proceso is not None:
            cfg["proceso"] = proceso
        self._audit(actor, "implantacion", "tenants", self.t["tenants"][actor["tenant_id"]], None)
        return cfg

    def decision_level(self, user):
        cfg = self.t["tenants"][user["tenant_id"]].get("implantacion", {})
        niv = cfg.get("niveles", {})
        base = {"dto_max": 1.0, "importe_max": float("inf"), "puede_bajar_margen": True}
        base.update(niv.get(user["rol"], {}))
        base.update(niv.get(user["id"], {}))
        return base

    def _quote_policy(self, actor, q, now):
        """Si el presupuesto supera el nivel de decisión del comercial, queda pendiente de valoración del responsable."""
        from decimal import Decimal
        cfg = self.t["tenants"][q["tenant_id"]].get("implantacion")
        if not cfg:
            return
        coste = Decimal("0")
        for l in q["lineas"]:
            prod = cfg["catalogo"].get(l.get("sku"))
            if prod:
                coste += Decimal(str(prod["coste"])) * l["cantidad"]
        margen = float((q["base"] - coste) / q["base"]) if q["base"] else 0.0
        dto = max((l.get("dto", 0) for l in q["lineas"]), default=0)
        q["margen"] = round(margen, 4)
        motivos = []
        lvl = self.decision_level(actor)
        if dto > lvl["dto_max"] + 1e-9:
            motivos.append(f"descuento {dto:.0%} > {lvl['dto_max']:.0%}")
        if float(q["base"]) > lvl["importe_max"]:
            motivos.append(f"importe {float(q['base']):.0f} € > {lvl['importe_max']:.0f} €")
        if margen < cfg["margen_minimo"] and not lvl["puede_bajar_margen"]:
            motivos.append(f"margen {margen:.0%} < {cfg['margen_minimo']:.0%}")
        if not motivos:
            return
        aprobador = self._approver_for(actor, dto, float(q["base"]), margen, cfg)
        q["estado"] = "pendiente_aprobacion"
        ap = self._new("approvals", tenant_id=q["tenant_id"], quote_id=q["id"], solicitante=actor["id"], aprobador=aprobador["id"],
                       motivos=motivos, estado="pendiente", creado=now, margen=q["margen"], dto=dto)
        self._send(q["tenant_id"], aprobador["id"], "push", f"Petición de valoración: presupuesto {q['numero']} ({'; '.join(motivos)})",
                   now, tipo="aprobacion", ref=ap["id"])
        return ap

    def _approver_for(self, actor, dto, importe, margen, cfg):
        """Sube por la cadena de mando hasta alguien con nivel suficiente (si no, dirección)."""
        u = self.t["users"].get(actor.get("manager_id"))
        while u:
            lvl = self.decision_level(u)
            if u["activo"] and dto <= lvl["dto_max"] + 1e-9 and importe <= lvl["importe_max"] and (margen >= cfg["margen_minimo"] or lvl["puede_bajar_margen"]):
                return u
            u = self.t["users"].get(u.get("manager_id"))
        return next(x for x in self.t["users"].values() if x["tenant_id"] == actor["tenant_id"] and x["activo"] and x["rol"] in ("director", "admin_empresa"))

    def decide_approval(self, actor, approval_id, aprobar, comentario, now):
        from .model import CRMError, PermissionDenied
        ap = self._get("approvals", approval_id)
        if ap["tenant_id"] != actor["tenant_id"] or (actor["id"] != ap["aprobador"] and actor["rol"] not in ("director", "admin_empresa")):
            raise PermissionDenied("aprobacion")
        if actor["id"] == ap["solicitante"]:
            raise PermissionDenied("nadie aprueba lo suyo")
        if ap["estado"] != "pendiente":
            raise CRMError("ya resuelta")
        if not aprobar and not (comentario and comentario.strip()):
            raise CRMError("El rechazo necesita un comentario")
        q = self.t["quotes"][ap["quote_id"]]
        ap.update(estado="aprobada" if aprobar else "rechazada", decidido_por=actor["id"], comentario=comentario, decidido=now)
        q["estado"] = "enviado" if aprobar else "rechazado"
        self._send(ap["tenant_id"], ap["solicitante"], "push", f"Presupuesto {q['numero']} {ap['estado']}" + (f": {comentario}" if comentario else ""),
                   now, tipo="aprobacion", ref=ap["id"])
        self._audit(actor, "aprobacion", "approvals", ap, now)
        return ap

    def stage_checklist(self, actor, deal_id):
        d = self.get_deal(actor, deal_id)
        return self.t["tenants"][d["tenant_id"]].get("implantacion", {}).get("checklists", {}).get(d["stage"], [])


# ------------------------------------------------------------ migración: importar desde otro CRM y exportar todo
import csv
import hashlib
import io

PRESETS_MIGRACION = {
    # columnas del CRM de origen → campos propios
    "crm_comercial_dna": {"cliente": "cliente", "cif": "cif", "provincia": "provincia", "comercial": "comercial",
                          "contacto": "contacto", "telefono": "telefono", "email": "email",
                          "importe": "importe", "etapa": "etapa", "creada": "creada", "cerrada": "cerrada", "motivo": "motivo"},
    "pipedrive": {"cliente": "Organization - Name", "cif": "Organization - Tax ID", "provincia": "Organization - Region",
                  "comercial": "Deal - Owner", "contacto": "Person - Name", "telefono": "Person - Phone", "email": "Person - Email",
                  "importe": "Deal - Value", "etapa": "Deal - Stage", "creada": "Deal - Deal created", "cerrada": "Deal - Won time",
                  "motivo": "Deal - Lost reason"},
    "hubspot": {"cliente": "Company name", "cif": "VAT number", "provincia": "State/Region", "comercial": "Deal owner",
                "contacto": "Contact name", "telefono": "Phone number", "email": "Email", "importe": "Amount",
                "etapa": "Deal Stage", "creada": "Create Date", "cerrada": "Close Date", "motivo": "Closed lost reason"},
}
ETAPAS_EXTERNAS = {
    "lead in": "nuevo", "contact made": "contactado", "qualified": "cualificado", "demo scheduled": "reunion",
    "proposal made": "propuesta", "negotiations started": "negociacion", "won": "ganada", "lost": "perdida",
    "appointmentscheduled": "reunion", "qualifiedtobuy": "cualificado", "presentationscheduled": "reunion",
    "decisionmakerboughtin": "propuesta", "contractsent": "negociacion", "closedwon": "ganada", "closedlost": "perdida",
}


class MigracionMixin:
    def export_data(self, actor, now, incluir_dna=False):
        """Exportación completa de la empresa (CSV por tabla + manifiesto con recuentos y huellas).
        Portabilidad (RGPD art. 20) y cambio de CRM sin ataduras. Los datos suprimidos salen anonimizados;
        los perfiles DNA solo con permiso expreso."""
        from .model import PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("exportar")
        tid = actor["tenant_id"]
        users = {u["id"]: u["nombre"] for u in self.t["users"].values() if u["tenant_id"] == tid}
        terr = {t["id"]: t["nombre"] for t in self.t["territories"].values() if t["tenant_id"] == tid}
        accs = {a["id"]: a for a in self.t["accounts"].values() if a["tenant_id"] == tid}
        cont = {}
        for c in self.t["contacts"].values():
            if c["tenant_id"] == tid:
                cont.setdefault(c["account_id"], c)

        def fecha(x):
            return x.astimezone(self.tz(tid)).isoformat() if x else ""
        tablas = {}
        filas = []
        for d in self.t["deals"].values():
            if d["tenant_id"] != tid:
                continue
            a, c = accs[d["account_id"]], cont.get(d["account_id"], {})
            filas.append({"id_origen": d["id"], "id_cliente": a["id"], "cliente": a["nombre"], "cif": a["cif"] or "", "provincia": terr.get(a["territory_id"], ""),
                          "comercial": users[d["owner_id"]], "contacto": c.get("nombre", ""), "telefono": c.get("telefono") or "",
                          "email": c.get("email") or "", "importe": f"{d['importe']:.2f}", "etapa": d["stage"],
                          "creada": fecha(d["creado"]), "cerrada": fecha(d["cierre"]), "motivo": d["motivo"] or "",
                          "historial": ";".join(f"{s_}@{fecha(t_)}" for s_, t_ in d["historial"])})
        con_deal = {d["account_id"] for d in self.t["deals"].values() if d["tenant_id"] == tid}
        for a in accs.values():  # clientes sin oportunidades también se exportan
            if a["id"] not in con_deal:
                c = cont.get(a["id"], {})
                filas.append({"id_origen": "", "id_cliente": a["id"], "cliente": a["nombre"], "cif": a["cif"] or "", "provincia": terr.get(a["territory_id"], ""),
                              "comercial": users[a["owner_id"]], "contacto": c.get("nombre", ""), "telefono": c.get("telefono") or "",
                              "email": c.get("email") or "", "importe": "", "etapa": "", "creada": fecha(a["creado"]), "cerrada": "",
                              "motivo": "", "historial": ""})
        tablas["oportunidades.csv"] = self._csv(filas)
        tablas["actividades.csv"] = self._csv([{"id_oportunidad": a["deal_id"] or "", "id_cliente": a["account_id"] or "", "cliente": accs[a["account_id"]]["nombre"] if a["account_id"] in accs else "",
                                                 "cif": (accs[a["account_id"]]["cif"] or "") if a["account_id"] in accs else "",
                                                 "comercial": users[a["user_id"]], "tipo": a["tipo"], "fecha": fecha(a["ts"]), "resumen": a["resumen"]}
                                                for a in self.t["activities"].values() if a["tenant_id"] == tid])
        tablas["tareas.csv"] = self._csv([{"id_oportunidad": t["deal_id"] or "", "comercial": users[t["user_id"]], "titulo": t["titulo"],
                                            "vence": str(t["vence"]), "estado": t["estado"]} for t in self.t["tasks"].values() if t["tenant_id"] == tid])
        tablas["citas.csv"] = self._csv([{"usuario": users[e["user_id"]], "titulo": e["titulo"], "inicio": fecha(e["inicio"]), "fin": fecha(e["fin"]),
                                           "tipo": e.get("tipo", ""), "estado": e.get("estado", ""), "video": (e.get("video") or {}).get("url", "")}
                                          for e in self.t["events"].values() if e["tenant_id"] == tid])
        tablas["presupuestos.csv"] = self._csv([{"numero": q["numero"], "id_oportunidad": q["deal_id"], "base": str(q["base"]), "iva": str(q["iva"]),
                                                  "total": str(q["total"]), "estado": q["estado"]} for q in self.t["quotes"].values() if q["tenant_id"] == tid])
        if incluir_dna:
            tablas["perfiles_dna.csv"] = self._csv([{"usuario": users[p["user_id"]], "datos": str(p["datos"])} for p in self.t["dna_profiles"].values() if p["tenant_id"] == tid])
        manifiesto = {k: {"filas": v.count("\n") - 1, "sha256": hashlib.sha256(v.encode()).hexdigest()} for k, v in tablas.items()}
        self.audit.append({"tenant_id": tid, "user_id": actor["id"], "accion": "exportar", "entidad": "tenant", "entidad_id": tid, "ts": now,
                           "tablas": list(tablas), "dna": incluir_dna})
        return {"tablas": tablas, "manifiesto": manifiesto, "formato": "crm_comercial_dna"}

    @staticmethod
    def _csv(filas):
        out = io.StringIO()
        if filas:
            w = csv.DictWriter(out, fieldnames=list(filas[0]))
            w.writeheader()
            w.writerows(filas)
        return out.getvalue()

    def migrate(self, actor, origen, tablas, now, map_comerciales=None):
        """Migración desde otro CRM: lee sus CSV con el mapeo del origen, traduce etapas y comerciales,
        y vuelca clientes, oportunidades (con historial) y actividades con sus fechas reales."""
        from datetime import datetime as _dt
        from .model import STAGES, PermissionDenied
        if actor["rol"] != "implantador_nea":
            raise PermissionDenied("migrar (uso interno de implantación)")
        mp = PRESETS_MIGRACION[origen]
        tz = self.tz(actor["tenant_id"])
        map_comerciales = map_comerciales or {}

        def pdate(x):
            if not x:
                return None
            d = _dt.fromisoformat(x)
            return (d if d.tzinfo else d.replace(tzinfo=tz))

        def etapa(x):
            x = (x or "").strip()
            return x if x in STAGES else ETAPAS_EXTERNAS.get(x.lower().replace(" ", "") if x.lower().replace(" ", "") in ETAPAS_EXTERNAS else x.lower(), "nuevo")
        clientes, informe = {}, {"filas": 0, "sin_mapear": []}
        # el historial de personas que ya no están no se pierde: se crean como usuarios históricos inactivos
        nombres = {u["nombre"] for u in self.t["users"].values() if u["tenant_id"] == actor["tenant_id"]}
        vistos = set()
        for tabla, col in (("oportunidades.csv", mp["comercial"]), ("actividades.csv", "comercial")):
            for r in csv.DictReader(io.StringIO(tablas.get(tabla, ""))):
                n = map_comerciales.get((r.get(col) or "").strip(), (r.get(col) or "").strip())
                if n and n not in nombres and n not in vistos:
                    vistos.add(n)
                    hu = self.add_user(actor["tenant_id"], n, "comercial", now)
                    hu.update(activo=False, historico=True)
        informe["usuarios_historicos"] = sorted(vistos)
        acts_por_deal = {}
        for a in csv.DictReader(io.StringIO(tablas.get("actividades.csv", ""))):
            acts_por_deal.setdefault(a.get("id_oportunidad", ""), []).append(a)
        for r in csv.DictReader(io.StringIO(tablas["oportunidades.csv"])):
            informe["filas"] += 1
            g = lambda k: (r.get(mp[k]) or "").strip()
            key = r.get("id_cliente") or g("cif") or g("cliente")
            com = map_comerciales.get(g("comercial"), g("comercial"))
            f = clientes.setdefault(key, {"ref": key, "nombre": g("cliente"), "cif": g("cif") or None, "provincia": g("provincia"), "comercial": com,
                                          "contacto": g("contacto") or None, "telefono": g("telefono") or None,
                                          "creado": pdate(g("creada")) or now, "oportunidades": []})
            if not g("etapa"):
                continue
            if r.get("historial"):
                hist = [(x.split("@")[0], pdate(x.split("@")[1])) for x in r["historial"].split(";")]
            else:
                hist = [("nuevo", pdate(g("creada")) or now)]
                st = etapa(g("etapa"))
                if st != "nuevo":
                    hist.append((st, pdate(g("cerrada")) or pdate(g("creada")) or now))
            acts = [(a["tipo"], pdate(a["fecha"])) for a in acts_por_deal.get(r.get("id_origen", ""), [])]
            f["oportunidades"].append({"importe": float(g("importe") or 0), "historial": hist, "motivo": g("motivo") or None, "actividades": acts})
        antes = set(self.t["accounts"])
        res = self.import_data(actor, list(clientes.values()), now)
        nuevas = {}
        for aid in set(self.t["accounts"]) - antes:  # índice clave de origen → cliente nuevo
            nuevas[self.t["accounts"][aid]["ref_origen"]] = self.t["accounts"][aid]
        sin_deal = [a for a in csv.DictReader(io.StringIO(tablas.get("actividades.csv", ""))) if not a.get("id_oportunidad")]
        users = {u["nombre"]: u for u in self.t["users"].values() if u["tenant_id"] == actor["tenant_id"]}
        for a in sin_deal:  # actividades de prospección sin oportunidad
            acc = nuevas.get(a.get("id_cliente") or a.get("cif") or a.get("cliente"))
            u = users.get(map_comerciales.get(a["comercial"], a["comercial"]))
            if acc and u:
                act = self._new("activities", tenant_id=actor["tenant_id"], user_id=u["id"], tipo=a["tipo"], account_id=acc["id"], deal_id=None,
                                contact_id=None, origen="migracion", resumen=a.get("resumen", ""), ts=pdate(a["fecha"]))
                self.act_by_user[u["id"]].append(act)
                res["actividades"] += 1
        res["filas_leidas"] = informe["filas"]
        res["usuarios_historicos"] = informe["usuarios_historicos"]
        return res


# ------------------------------------------------------------ felicitaciones (cumpleaños y Año Nuevo)
class FelicitacionesMixin:
    def set_birthday(self, actor, contact_id, dia, mes, acepta_felicitaciones):
        """Solo día y mes (sin año: no se guarda la edad, atributo protegido). Requiere aceptación del contacto."""
        from .model import CRMError
        con = self._get("contacts", contact_id)
        self.get_account(actor, con["account_id"])
        date(2024, mes, dia)  # valida (2024 es bisiesto: admite 29/02)
        if con.get("suprimido"):
            raise CRMError("Contacto suprimido")
        con.update(cumple={"dia": dia, "mes": mes}, acepta_felicitaciones=bool(acepta_felicitaciones))
        return con

    def _greet(self, con, tipo, texto, now, year):
        clave = (con["id"], tipo, year)
        if clave in self.t["greetings_sent"]:
            return
        if con.get("whatsapp_optin") and con.get("telefono"):
            msg = {"canal": "whatsapp", "phone": con["telefono"], "plantilla": f"felicitacion_{tipo}"}
        elif con.get("email"):
            msg = {"canal": "email", "phone": None, "email": con["email"]}
        else:
            return
        acc = self.t["accounts"][con["account_id"]]
        owner = self.t["users"][acc["owner_id"]]
        self.outbox.append({"tenant_id": con["tenant_id"], "user_id": None, "texto": texto.format(nombre=con["nombre"].split()[0], firma=owner["nombre"]),
                            "ts": now, "tipo": f"felicitacion_{tipo}", "ref": con["id"], **msg})
        self.t["greetings_sent"][clave] = now
        if tipo == "cumpleanos":  # el comercial lo sabe y puede llamar en persona
            self._send(con["tenant_id"], owner["id"], "push", f"Hoy es el cumpleaños de {con['nombre']} ({acc['nombre']})", now, tipo="aviso", ref=con["id"])

    def run_greetings(self, tenant_id, now):
        loc = self.local(tenant_id, now).date()
        bisiesto = loc.year % 4 == 0 and (loc.year % 100 != 0 or loc.year % 400 == 0)
        for con in self.t["contacts"].values():
            if con["tenant_id"] != tenant_id or not con.get("acepta_felicitaciones") or con.get("suprimido") or con.get("baja_comercial"):
                continue
            acc = self.t["accounts"].get(con["account_id"])
            if not acc or not self.t["users"][acc["owner_id"]]["activo"]:
                continue
            if loc.month == 1 and loc.day == 1:
                self._greet(con, "ano_nuevo", "¡Feliz Año Nuevo, {nombre}! Gracias por tu confianza. Un saludo, {firma}", now, loc.year)
            cu = con.get("cumple")
            if cu:
                d, m = cu["dia"], cu["mes"]
                if d == 29 and m == 2 and not bisiesto:
                    d = 28
                if (loc.day, loc.month) == (d, m):
                    self._greet(con, "cumpleanos", "¡Feliz cumpleaños, {nombre}! Te deseamos un gran día. {firma}", now, loc.year)
