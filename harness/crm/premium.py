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
        hoy = self.local(q["tenant_id"], now).date()
        q["rangos"] = [self.allowed_discount(actor, l, fecha=hoy) for l in q["lineas"]]  # rango de decisión por línea
        fuera = [(l, r) for l, r in zip(q["lineas"], q["rangos"]) if l.get("dto", 0) > r + 1e-9]
        if fuera:
            l, r = max(fuera, key=lambda x: x[0].get("dto", 0) - x[1])
            motivos.append(f"descuento {l.get('dto', 0):.0%} > {r:.0%} permitido")
        especiales = [l for l in q["lineas"] if l.get("especial")]
        if especiales:  # descuento especial: siempre lo autoriza el superior directo
            motivos.append("descuento especial: " + "; ".join(l.get("motivo_especial") or "sin motivo" for l in especiales))
        if float(q["base"]) > lvl["importe_max"]:
            motivos.append(f"importe {float(q['base']):.0f} € > {lvl['importe_max']:.0f} €")
        if margen < cfg["margen_minimo"] and not lvl["puede_bajar_margen"]:
            motivos.append(f"margen {margen:.0%} < {cfg['margen_minimo']:.0%}")
        if not motivos:
            return
        aprobador = self._approver_for(actor, dto, float(q["base"]), margen, cfg)
        if especiales and self.t["users"].get(actor.get("manager_id"), {}).get("activo") and aprobador["id"] != actor["manager_id"] \
                and not fuera and float(q["base"]) <= lvl["importe_max"]:
            aprobador = self.t["users"][actor["manager_id"]]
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
        tops = [x for x in self.t["users"].values() if x["tenant_id"] == actor["tenant_id"] and x["activo"]
                and x["rol"] in ("director", "admin_empresa") and x["id"] != actor["id"]]
        for x in tops:  # dirección con nivel suficiente
            if self._cubre(x, dto, importe, margen, cfg):
                return x
        return tops[0]  # nadie cubre: la petición queda en dirección, que solo podrá rechazarla o revisar niveles

    def _cubre(self, u, dto, importe, margen, cfg):
        lvl = self.decision_level(u)
        return dto <= lvl["dto_max"] + 1e-9 and importe <= lvl["importe_max"] and (margen >= cfg.get("margen_minimo", 0) or lvl["puede_bajar_margen"])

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
        cfg = self.t["tenants"][ap["tenant_id"]].get("implantacion", {})
        if aprobar and not self._cubre(actor, ap.get("dto", 0), float(q["base"]), ap.get("margen", 1), cfg):
            # tope del mando: no puede aprobar por encima de su propio nivel; sube al siguiente de la cadena
            sig = self._approver_for(actor, ap.get("dto", 0), float(q["base"]), ap.get("margen", 1), cfg)
            if sig["id"] != actor["id"] and self._cubre(sig, ap.get("dto", 0), float(q["base"]), ap.get("margen", 1), cfg):
                ap.setdefault("escalado", []).append({"de": actor["id"], "a": sig["id"], "ts": now})
                ap["aprobador"] = sig["id"]
                self._send(ap["tenant_id"], sig["id"], "push", f"Petición de valoración escalada: presupuesto {q['numero']}", now, tipo="aprobacion", ref=ap["id"])
                raise CRMError(f"Supera tu nivel de decisión: se ha escalado a {sig['nombre']}")
            raise CRMError("Nadie en la cadena de mando tiene nivel para aprobarlo: revisa los niveles de decisión")
        ap.update(estado="aprobada" if aprobar else "rechazada", decidido_por=actor["id"], comentario=comentario, decidido=now)
        q["estado"] = "listo" if aprobar else "rechazado"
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


# ------------------------------------------------------------ presupuestos: imagen corporativa, rango de decisión y seguimiento
PANTONE_HEX = {  # tabla de referencia de los Pantone más habituales en imagen corporativa
    "286 C": "#0033A0", "287 C": "#003087", "300 C": "#005EB8", "485 C": "#DA291C", "186 C": "#C8102E",
    "354 C": "#00B140", "348 C": "#00843D", "021 C": "#FE5000", "116 C": "#FFCD00", "Black C": "#2D2926",
    "Cool Gray 11 C": "#53565A", "7547 C": "#131E29", "2728 C": "#0047BB", "Process Blue C": "#0085CA",
}
MODOS_VENTA = {  # cadencias de seguimiento tras enviar un presupuesto (días laborables)
    "consultivo": [{"dia": 2, "canal": "llamada"}, {"dia": 5, "canal": "email"}, {"dia": 10, "canal": "llamada"}],
    "transaccional": [{"dia": 1, "canal": "whatsapp"}, {"dia": 3, "canal": "llamada"}],
    "proyecto": [{"dia": 3, "canal": "email"}, {"dia": 7, "canal": "llamada"}, {"dia": 15, "canal": "reunion"}, {"dia": 25, "canal": "llamada"}],
}


def _lum(hexc):
    h = hexc.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contraste(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _saturacion(hexc):
    h = hexc.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    mx, mn = max(r, g, b), min(r, g, b)
    return 0 if mx == 0 else (mx - mn) / mx


class PresupuestosMixin:
    def set_quote_branding(self, actor, modo, now, logo=None, plantilla=None, validez_dias=30, condiciones="", pie_legal=""):
        """Imagen corporativa del presupuesto. modo «plantilla_propia» (la empresa trae logo, Pantone/colores,
        tipografía…) o «desde_logo» (se genera la plantilla a partir de los colores del logo).
        Queda pendiente de aprobación de la empresa antes de usarse."""
        from .model import CRMError, PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director", "implantador_nea"):
            raise PermissionDenied("imagen corporativa")
        extra = {}
        if modo == "plantilla_propia":
            if not plantilla or not plantilla.get("logo"):
                raise CRMError("La plantilla propia necesita al menos el logo")
            colores = []
            for c in plantilla.get("colores", []):
                hexc = PANTONE_HEX.get(c.replace("PANTONE", "").strip()) if not c.startswith("#") else c
                if not hexc:
                    raise CRMError(f"Pantone «{c}» sin equivalencia: indica también su valor hexadecimal")
                colores.append(hexc)
            if not colores:
                raise CRMError("Indica al menos un color corporativo")
            principal, secundario = colores[0], (colores[1] if len(colores) > 1 else colores[0])
            tipografia = plantilla.get("tipografia", "Inter")
            logo_ref = plantilla["logo"]
        elif modo == "desde_logo":
            if not logo or not logo.get("colores_dominantes"):
                raise CRMError("Sube el logo para generar la plantilla")
            # fuera solo blancos y negros puros; principal = color de marca que admite texto blanco encima
            utiles = [c for c in dict.fromkeys(x.upper() for x in logo["colores_dominantes"]) if 0.01 < _lum(c) < 0.9] \
                or [x.upper() for x in logo["colores_dominantes"]]
            legibles = sorted((c for c in utiles if contraste(c, "#FFFFFF") >= 4.5), key=_saturacion, reverse=True)
            resto = sorted((c for c in utiles if c not in legibles), key=_saturacion, reverse=True)
            orden = legibles + resto
            principal = orden[0]
            secundario = next((c for c in orden[1:] if c != principal), principal)
            tipografia = "Inter"
            logo_ref = logo["archivo"]
            # marcas sobre fondo oscuro (p. ej. azul noche + azul eléctrico): se conserva ese fondo para la cabecera
            # y el color más vivo pasa a botones, ajustado para que el texto blanco se lea
            base = logo["colores_dominantes"][0].upper()
            if _lum(base) < 0.02 and _saturacion(base) > 0.5:
                vivo = max(utiles, key=lambda c: (_saturacion(c) * (0.2 + _lum(c))))
                extra = {"fondo_marca": base, "vivo": vivo}
            else:
                extra = {}
        else:
            raise CRMError("modo no válido")
        texto_sobre_principal = "#FFFFFF" if contraste(principal, "#FFFFFF") >= contraste(principal, "#111111") else "#111111"
        tinta = "#111111"
        acento_texto = principal if contraste(principal, "#FFFFFF") >= 4.5 else "#111111"  # el color corporativo solo se usa en texto si se lee
        tpl = {"modo": modo, "logo": logo_ref, "principal": principal, "secundario": secundario, "texto_sobre_principal": texto_sobre_principal,
               "tinta": tinta, "acento_texto": acento_texto, "tipografia": tipografia, "validez_dias": validez_dias,
               "condiciones": condiciones or "Precios sin IVA. Forma de pago: transferencia a 30 días.", "pie_legal": pie_legal,
               "estado": "pendiente_aprobacion", "creada": now,
               "contraste_cabecera": round(contraste(principal, texto_sobre_principal), 2), **extra}
        cfg = self.t["tenants"][actor["tenant_id"]].setdefault("implantacion", {"catalogo": {}, "margen_minimo": 0.0, "niveles": {}, "checklists": {}, "proceso": None})
        cfg["plantilla_presupuesto"] = tpl
        return tpl

    def approve_branding(self, actor, now):
        from .model import PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director"):
            raise PermissionDenied("aprobar plantilla")
        tpl = self.t["tenants"][actor["tenant_id"]]["implantacion"]["plantilla_presupuesto"]
        tpl.update(estado="aprobada", aprobada=now, aprobada_por=actor["id"])
        return tpl

    def set_sales_mode(self, actor, modo, cadencia=None, validez_dias=None):
        from .model import PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director", "implantador_nea"):
            raise PermissionDenied("modo de venta")
        cfg = self.t["tenants"][actor["tenant_id"]].setdefault("implantacion", {"catalogo": {}, "margen_minimo": 0.0, "niveles": {}, "checklists": {}, "proceso": None})
        cfg["modo_venta"] = {"modo": modo, "cadencia": cadencia or MODOS_VENTA[modo]}
        if validez_dias:
            cfg.setdefault("plantilla_presupuesto", {})["validez_dias"] = validez_dias
        return cfg["modo_venta"]

    def allowed_discount(self, user, linea, cliente_tipo=None, fecha=None):
        """Rango de decisión del comercial para una línea: el menor entre su nivel y la pauta de la empresa
        para esa familia de producto, volumen y tipo de cliente."""
        cfg = self.t["tenants"][user["tenant_id"]].get("implantacion", {})
        lvl = self.decision_level(user)["dto_max"]
        prod = cfg.get("catalogo", {}).get(linea.get("sku"), {})
        pauta = None
        for p in cfg.get("pautas", []):
            if p.get("familia") not in (None, prod.get("familia")):
                continue
            if p.get("tipo_cliente") not in (None, cliente_tipo):
                continue
            if linea["cantidad"] < p.get("cantidad_min", 0):
                continue
            if (p.get("desde") or p.get("hasta")) and (fecha is None or not (p.get("desde", fecha) <= fecha <= p.get("hasta", fecha))):
                continue  # campaña temporal fuera de sus fechas
            pauta = p["dto_max"] if pauta is None else max(pauta, p["dto_max"])
        return round(min(lvl, pauta) if pauta is not None else lvl, 4)

    def _schedule_followups(self, q, now):
        cfg = self.t["tenants"][q["tenant_id"]].get("implantacion", {})
        mv = cfg.get("modo_venta")
        d = self.t["deals"][q["deal_id"]]
        u = self.t["users"][d["owner_id"]]
        validez = cfg.get("plantilla_presupuesto", {}).get("validez_dias", 30)
        q["enviado"] = now
        q["valido_hasta"] = (now + timedelta(days=validez)).astimezone(self.tz(q["tenant_id"])).date()
        q["seguimientos"] = []
        if not mv:
            return
        for paso in mv["cadencia"]:
            vence = self.add_working_days(u, now, paso["dia"])
            tk = self._new("tasks", tenant_id=q["tenant_id"], user_id=u["id"], titulo=f"Seguimiento {q['numero']}: {paso['canal']}",
                           vence=vence.astimezone(self.tz(q["tenant_id"])).date(), estado="pendiente", deal_id=d["id"],
                           account_id=d["account_id"], creado=now, origen="seguimiento_presupuesto", quote_id=q["id"], canal=paso["canal"])
            self.tasks_by_deal[d["id"]].append(tk)
            q["seguimientos"].append(tk["id"])

    def _cancel_followups(self, q, motivo, now):
        for tid in q.get("seguimientos", []):
            tk = self.t["tasks"][tid]
            if tk["estado"] == "pendiente":
                tk.update(estado="cancelada", cancelada=now, motivo=motivo)

    def reject_quote(self, actor, quote_id, motivo, now):
        from .model import CRMError
        q = self._get("quotes", quote_id)
        self.get_deal(actor, q["deal_id"])
        if q["estado"] not in ("enviado", "listo"):
            raise CRMError("solo se rechaza un presupuesto enviado")
        if not motivo:
            raise CRMError("indica el motivo del rechazo del cliente")
        q.update(estado="rechazado_cliente", motivo=motivo, cerrado=now)
        self._cancel_followups(q, "rechazado", now)
        return q

    def send_quote_email(self, actor, quote_id, contact_id, now, mensaje=""):
        """El CRM envía el presupuesto al email del contacto de la ficha, con la imagen corporativa aprobada,
        y abre el hilo donde se hará el seguimiento."""
        import secrets
        from .model import CRMError
        q = self._get("quotes", quote_id)
        d = self.get_deal(actor, q["deal_id"])
        if q["estado"] == "pendiente_aprobacion":
            raise CRMError("Pendiente de valoración del responsable: aún no se puede enviar")
        if q["estado"] not in ("listo", "enviado"):
            raise CRMError(f"Un presupuesto {q['estado']} no se puede enviar")
        con = self._get("contacts", contact_id)
        if con["account_id"] != d["account_id"]:
            raise CRMError("El contacto no pertenece a este cliente")
        if con.get("suprimido") or not con.get("email"):
            raise CRMError("El contacto no tiene un email válido en la ficha")
        if not q.get("valido_hasta"):
            self._schedule_followups(q, now)  # la cadencia arranca al enviar
            q["valido_hasta"] = q["valido_hasta"]
        html = self.render_quote_html(actor, quote_id)
        q.setdefault("hilo", f"hilo-{q['numero']}")
        q["token_aceptacion"] = q.get("token_aceptacion") or secrets.token_urlsafe(16)
        q.update(estado="enviado", enviado_a=con["email"], contacto_envio=contact_id)
        self.outbox.append({"tenant_id": q["tenant_id"], "user_id": None, "canal": "email", "tipo": "presupuesto", "ts": now,
                            "email": con["email"], "phone": None, "ref": q["id"], "hilo": q["hilo"],
                            "asunto": f"Presupuesto {q['numero']}", "texto": (mensaje or "Le adjuntamos nuestro presupuesto.") +
                            f" [Aceptar presupuesto → /aceptar/{q['token_aceptacion']}]", "adjunto": f"{q['numero']}.pdf", "html": html})
        self.log_activity(actor, "email", now, account_id=d["account_id"], deal_id=d["id"], contact_id=contact_id,
                          origen="presupuesto", resumen=f"Presupuesto {q['numero']} enviado a {con['email']}")
        return q

    def client_accept_quote(self, token, nombre_firmante, now):
        """El cliente acepta desde el enlace del email: queda registrado quién y cuándo."""
        from .model import CRMError
        q = next((x for x in self.t["quotes"].values() if x.get("token_aceptacion") == token), None)
        if not q or q["estado"] != "enviado":
            raise CRMError("Enlace no válido o presupuesto ya cerrado")
        if self.local(q["tenant_id"], now).date() > q["valido_hasta"]:
            raise CRMError("El presupuesto ha caducado")
        d = self.t["deals"][q["deal_id"]]
        owner = self.t["users"][d["owner_id"]]
        q["aceptado_por_cliente"] = {"nombre": nombre_firmante, "ts": now}
        self.accept_quote(owner, q["id"], now)
        self._send(q["tenant_id"], owner["id"], "push", f"{nombre_firmante} ha aceptado el presupuesto {q['numero']}", now, tipo="aviso", ref=q["id"])
        return q

    def quote_email_reply(self, quote_id, now, texto=""):
        """Respuesta del cliente en el hilo: se registra, se pausa la cadencia y se avisa al comercial."""
        q = self._get("quotes", quote_id)
        d = self.t["deals"][q["deal_id"]]
        q.setdefault("respuestas", []).append({"ts": now, "texto": texto})
        q["cadencia_pausada"] = now
        a = self._new("activities", tenant_id=q["tenant_id"], user_id=d["owner_id"], tipo="email", account_id=d["account_id"], deal_id=d["id"],
                      contact_id=q.get("contacto_envio"), origen="hilo_presupuesto", resumen="Respuesta del cliente al presupuesto", ts=now)
        self.act_by_user[d["owner_id"]].append(a)
        self.act_by_deal[d["id"]].append(a)
        self._send(q["tenant_id"], d["owner_id"], "push", f"El cliente ha respondido al presupuesto {q['numero']}", now, tipo="bandeja", ref=q["id"])

    def run_quote_followups(self, now):
        """Recordatorios de seguimiento del día y caducidad de presupuestos."""
        for q in self.t["quotes"].values():
            if q["estado"] != "enviado" or not q.get("valido_hasta"):
                continue
            hoy = self.local(q["tenant_id"], now).date()
            d = self.t["deals"][q["deal_id"]]
            if hoy > q["valido_hasta"]:
                q["estado"] = "caducado"
                self._cancel_followups(q, "caducado", now)
                self._send(q["tenant_id"], d["owner_id"], "push", f"El presupuesto {q['numero']} ha caducado: renueva o cierra la oportunidad",
                           now, tipo="seguimiento", ref=q["id"])
                continue
            if q.get("cadencia_pausada"):
                continue  # el cliente ha respondido: el comercial sigue la conversación
            auto = self.t["tenants"][q["tenant_id"]].get("implantacion", {}).get("seguimiento_email_auto", False)
            for tid in q.get("seguimientos", []):
                tk = self.t["tasks"][tid]
                if tk["estado"] == "pendiente" and tk["vence"] == hoy and not tk.get("recordado"):
                    tk["recordado"] = now
                    if tk["canal"] == "email":  # respuesta en el mismo hilo del presupuesto
                        borrador = {"tenant_id": q["tenant_id"], "user_id": None, "canal": "email", "tipo": "seguimiento_presupuesto",
                                    "ts": now, "email": q.get("enviado_a"), "phone": None, "ref": q["id"], "hilo": q.get("hilo"),
                                    "asunto": f"Re: Presupuesto {q['numero']}",
                                    "texto": f"¿Ha podido revisar el presupuesto {q['numero']}? Quedo a su disposición. [Aceptar presupuesto → /aceptar/{q.get('token_aceptacion')}]"}
                        if auto:
                            self.outbox.append(borrador)
                            tk.update(estado="hecha", hecha=now)
                        else:
                            tk["borrador"] = borrador
                    self._send(q["tenant_id"], tk["user_id"], "push",
                               f"Hoy toca {tk['canal']} de seguimiento del presupuesto {q['numero']}" + (" (borrador listo en el hilo)" if tk["canal"] == "email" and not auto else ""),
                               now, tipo="seguimiento", ref=tk["id"])

    def render_quote_html(self, actor, quote_id):
        """Documento del presupuesto con la imagen corporativa aprobada (para enviar o descargar en PDF)."""
        from .model import CRMError
        q = self._get("quotes", quote_id)
        d = self.get_deal(actor, q["deal_id"])
        cfg = self.t["tenants"][q["tenant_id"]].get("implantacion", {})
        tpl = cfg.get("plantilla_presupuesto")
        if not tpl or tpl.get("estado") != "aprobada":
            raise CRMError("La plantilla de presupuesto no está aprobada")
        acc = self.t["accounts"][d["account_id"]]
        esc = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        eur = lambda v: f"{float(v):,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
        filas = "".join(f"<tr><td>{esc(cfg.get('catalogo', {}).get(l.get('sku'), {}).get('nombre', l.get('sku', '')))}</td><td>{l['cantidad']}</td>"
                        f"<td>{eur(l['precio'])}</td><td>{l.get('dto', 0):.0%}</td><td>{eur(l['cantidad'] * l['precio'] * (1 - l.get('dto', 0)))}</td></tr>"
                        for l in q["lineas"])
        return (f"<!doctype html><html lang='es'><head><meta charset='utf-8'><title>{esc(q['numero'])}</title></head>"
                f"<body style=\"font-family:{esc(tpl['tipografia'])},sans-serif;color:{tpl['tinta']}\">"
                f"<header style=\"background:{tpl['principal']};color:{tpl['texto_sobre_principal']};padding:24px\">"
                f"<img src=\"{esc(tpl['logo'])}\" alt=\"Logo\" style=\"height:48px\"><h1>Presupuesto {esc(q['numero'])}</h1></header>"
                f"<p>Cliente: {esc(acc['nombre'])}{(' · CIF ' + esc(acc['cif'])) if acc.get('cif') else ''}</p>"
                f"<table><thead><tr><th>Concepto</th><th>Cant.</th><th>Precio</th><th>Dto.</th><th>Importe</th></tr></thead><tbody>{filas}</tbody></table>"
                f"<p>Base imponible: {eur(q['base'])} · IVA 21%: {eur(q['iva'])} · <strong style=\"color:{tpl['acento_texto']}\">Total: {eur(q['total'])}</strong></p>"
                f"<p>Válido hasta el {q['valido_hasta']:%d/%m/%Y}. {esc(tpl['condiciones'])}</p>"
                f"<footer style=\"border-top:4px solid {tpl['secundario']}\">{esc(tpl['pie_legal'])}</footer></body></html>")

    def implementation_checklist(self, actor):
        """Lo que la implantación tiene que dejar configurado para presupuestos (facturas: fuera de alcance)."""
        cfg = self.t["tenants"][actor["tenant_id"]].get("implantacion", {})
        tpl = cfg.get("plantilla_presupuesto", {})
        return [
            {"paso": "Imagen corporativa (plantilla propia o generada desde el logo) aprobada: viste el CRM, el móvil, los correos y los presupuestos", "hecho": tpl.get("estado") == "aprobada"},
            {"paso": "Catálogo con precios, costes y familias", "hecho": bool(cfg.get("catalogo")) and all(p.get("familia") for p in cfg["catalogo"].values())},
            {"paso": "Margen mínimo", "hecho": cfg.get("margen_minimo", 0) > 0},
            {"paso": "Niveles de decisión por rol o persona", "hecho": bool(cfg.get("niveles"))},
            {"paso": "Tope de cada mando que aprueba (superior directo, dirección regional…)",
             "hecho": all(u["rol"] in ("director", "admin_empresa") and not u.get("manager_id")
                          or u["id"] in cfg.get("niveles", {}) or u["rol"] in cfg.get("niveles", {})
                          for u in self.t["users"].values() if u["tenant_id"] == actor["tenant_id"] and u["activo"]
                          and any(x.get("manager_id") == u["id"] for x in self.t["users"].values()))},
            {"paso": "Pautas de descuento (familia, volumen, tipo de cliente)", "hecho": bool(cfg.get("pautas"))},
            {"paso": "Modo de venta y cadencia de seguimiento", "hecho": bool(cfg.get("modo_venta"))},
            {"paso": "Validez y condiciones del presupuesto", "hecho": bool(tpl.get("validez_dias")) and bool(tpl.get("condiciones"))},
        ]


# ---------------------------------------------------------------------------
# Marca blanca: la identidad corporativa aprobada viste TODO el CRM (escritorio, móvil,
# correos, presupuestos, enlaces de aceptación). Nuestra firma queda solo como un pie mínimo.
NOMBRE_PRODUCTO = "Comercial DNA"  # nombre comercial del CRM pendiente de decidir; solo aparece en el pie
TEMA_BASE = {"principal": "#1F4FD1", "secundario": "#A8480A", "logo": None, "tipografia": "Inter"}
SEMANTICOS = {"exito": "#1E7B3A", "aviso": "#A8480A", "error": "#B42318"}  # la marca nunca los sustituye


def _mezcla(hexc, otro, t):
    a = [int(hexc.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    b = [int(otro.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


def _legible_sobre(hexc, fondo, minimo=4.5):
    """Oscurece (o aclara) el color de marca lo justo para que se lea sobre el fondo dado."""
    hacia = "#000000" if _lum(fondo) > 0.4 else "#FFFFFF"
    for paso in range(0, 21):
        c = _mezcla(hexc, hacia, paso / 20)
        if contraste(c, fondo) >= minimo:
            return c
    return hacia


class MarcaMixin:
    def ui_theme(self, tenant_id, oscuro=False):
        """Tokens de interfaz del CRM para una empresa, derivados de su imagen corporativa aprobada.
        Mientras no esté aprobada se usa el tema base. Garantiza contraste AA en botones, enlaces y cabecera."""
        cfg = self.t["tenants"][tenant_id].get("implantacion", {})
        tpl = cfg.get("plantilla_presupuesto", {})
        marca = tpl if tpl.get("estado") == "aprobada" else TEMA_BASE
        fondo, superficie, tinta = ("#111318", "#1A1D24", "#ECEEF2") if oscuro else ("#F5F6F8", "#FFFFFF", "#15181E")
        p = marca["principal"]
        sobre = lambda c: "#FFFFFF" if contraste(c, "#FFFFFF") >= contraste(c, "#111111") else "#111111"
        cab = marca.get("fondo_marca") or p
        if marca.get("vivo"):
            p = _legible_sobre(marca["vivo"], "#FFFFFF")               # botón en el color vivo, con texto blanco legible
        return {
            "empresa": self.t["tenants"][tenant_id].get("nombre"),
            "logo": marca.get("logo"), "tipografia": marca.get("tipografia", "Inter"),
            "cabecera": cab, "texto_cabecera": sobre(cab),                   # barra superior / lateral
            "boton": p, "texto_boton": sobre(p),
            "enlace": _legible_sobre(p, superficie),                         # texto en color de marca, ajustado si no se lee
            "acento": _legible_sobre(marca.get("vivo") or marca.get("secundario", p), superficie, 3.0),
            "seleccion": _mezcla(p, superficie, 0.88),                       # fondo suave de filas/pestañas activas
            "fondo": fondo, "superficie": superficie, "tinta": tinta,
            "semanticos": dict(SEMANTICOS),
            "firma": f"con tecnología {NOMBRE_PRODUCTO}",                     # pie mínimo, no se puede quitar
            "personalizado": marca is not TEMA_BASE,
        }


# ---------------------------------------------------------------------------
# Cumplimiento: Reglamento de IA (sistema de alto riesgo: evaluación de trabajadores y selección),
# RGPD (art. 22, 28, 30, 33, 35), Estatuto de los Trabajadores art. 64.4.d, e ISO 27001/42001/27701.
TWIN_VERSION = "twin-1.1 (modelo v0.9.0)"
TWIN_CAMBIOS = [
    ("twin-1.0", "v0.5", "Indicadores por perfil DNA, días efectivos, ausencias, rampa de 30 días, significación estadística"),
    ("twin-1.0.1", "v0.7", "Sensibilidad configurable por empresa (conservadora p<0,01 / equilibrada p<0,05); gracia de 30 días en heredados"),
    ("twin-1.1", "v0.9.0", "Seguimiento a 5 días medido sobre seguimientos fallados; contraste a 90 días para desviaciones moderadas. "
                           "Validado en 8 años simulados: 44/44 alertas correctas, 0 sin detectar"),
]
ACCIONES_TWIN = {"formacion", "coaching_1a1", "reto", "sin_accion", "revisar_datos"}  # nunca sanción, despido ni comisión
ACCIONES_PROHIBIDAS = {"sancion", "despido", "comision", "retribucion", "disciplinario"}
PLAZO_AEPD = timedelta(hours=72)


class CumplimientoMixin:
    def codigo_usuario(self, user_id):
        """Seudónimo estable para informes agregados, comparativas y exportaciones (no reversible sin la tabla)."""
        import hashlib
        u = self.t["users"][user_id]
        sal = self.t["tenants"][u["tenant_id"]].setdefault("sal_seudonimos", hashlib.sha256(f"{u['tenant_id']}".encode()).hexdigest()[:12])
        return "C-" + hashlib.sha256(f"{sal}:{user_id}".encode()).hexdigest()[:6].upper()

    def team_report(self, actor, now):
        """Informe agregado del equipo: comerciales por código, nunca por nombre. El nombre solo en la ficha y en el 1:1."""
        from .model import PermissionDenied
        if actor["rol"] not in ("director", "responsable", "admin_empresa"):
            raise PermissionDenied("informe de equipo")
        filas = []
        for u in self.t["users"].values():
            if u["tenant_id"] != actor["tenant_id"] or u["rol"] != "comercial" or not u["activo"]:
                continue
            real = self.twin_indicators(u, now)
            filas.append({"codigo": self.codigo_usuario(u["id"]),
                          "indicadores": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in real.items() if not k.startswith("_")},
                          "alertas_abiertas": sum(1 for a in self.t["twin_alerts"].values() if a["user_id"] == u["id"] and a["estado"] == "abierta")})
        self._audit(actor, "informe_equipo", "tenants", self.t["tenants"][actor["tenant_id"]], now)
        return {"generado": now, "version_twin": TWIN_VERSION, "filas": sorted(filas, key=lambda f: f["codigo"])}

    def twin_explanation(self, actor, user_id=None):
        """Explicación en lenguaje claro para el comercial, la plantilla y sus representantes
        (art. 64.4.d ET, art. 26.7 Reglamento de IA). Con user_id: lo esperado para esa persona y por qué."""
        from .model import CRM, SENSIBILIDAD_TWIN
        ten = self.t["tenants"][actor["tenant_id"]]
        sens = ten.get("twin_sensibilidad", "conservadora")
        txt = {
            "version": TWIN_VERSION,
            "que_es": "Una herramienta de autoformación que compara la actividad comercial registrada en el CRM con lo esperado "
                      "para el perfil comercial de cada persona (informe Comercial DNA). Sugiere formación o un reto; nunca decide.",
            "datos_que_usa": ["llamadas, emails y WhatsApp con clientes registrados en el CRM", "visitas registradas",
                              "seguimiento de propuestas en 5 días laborables", "oportunidades abiertas con próxima acción"],
            "datos_que_no_usa": ["ubicación continua", "contenido personal", "voz, tono, emociones o sentimiento",
                                 "atributos protegidos (edad, sexo, origen, salud, afiliación…)", "nada fuera del horario laboral"],
            "como_se_calcula_lo_esperado": "Cada indicador tiene un valor esperado derivado del perfil DNA (por ejemplo, más contactos "
                                           "para perfiles de prospección, más visitas para perfiles de relación). La empresa puede ajustarlo.",
            "cuando_avisa": f"Solo si el indicador baja del umbral ({', '.join(f'{k}: {int(v*100)} %' for k, v in CRM.UMBRAL.items() if k not in CRM.UMBRAL_FALLOS)}; "
                            f"seguimiento: fallar 1,6 veces más de lo esperado y al menos 7 puntos), la diferencia es estadísticamente "
                            f"significativa (sensibilidad «{sens}», p < {SENSIBILIDAD_TWIN[sens]}) y se mantiene {CRM.PERSISTENCIA} días "
                            f"seguidos. Se descuentan vacaciones, bajas y festivos; no hay avisos el primer mes tras el alta.",
            "quien_lo_ve": "Primero la propia persona, como herramienta de autoformación. Su responsable directo ve las alertas y "
                           "tendencias; en informes agregados y comparativas aparece con un código, no con su nombre.",
            "decisiones": "Las decide y registra una persona. Solo se admiten formación, coaching uno a uno, reto o ninguna acción. "
                          "El Twin no se usa para sanciones, despidos, retribución ni comisiones (art. 22 RGPD).",
            "derechos": "Acceso a sus datos y a esta explicación, rectificación de datos erróneos y revisión humana de cualquier alerta.",
        }
        if user_id:
            u = self.t["users"][user_id]
            txt["persona"] = {"codigo": self.codigo_usuario(user_id), "esperado": dict(u.get("expectativas", {}))}
        return txt

    def decide_twin_alert(self, actor, alert_id, accion, nota, now):
        """Supervisión humana: la persona responsable registra qué hace con la alerta."""
        from .model import CRMError, PermissionDenied
        a = self._get("twin_alerts", alert_id)
        if a["tenant_id"] != actor["tenant_id"] or actor["id"] not in (a["responsable_id"],) and actor["rol"] not in ("director",):
            raise PermissionDenied("alerta")
        if accion in ACCIONES_PROHIBIDAS or accion not in ACCIONES_TWIN:
            raise CRMError("El Twin solo puede dar lugar a formación, coaching, un reto o ninguna acción")
        a.setdefault("decisiones", []).append({"por": actor["id"], "accion": accion, "nota": nota, "ts": now})
        self._audit(actor, f"twin_decision:{accion}", "twin_alerts", a, now)
        return a

    def report_security_incident(self, actor, descripcion, afecta_datos_personales, now, categorias=()):
        """Registro de incidentes (ISO 27001) y brechas (art. 33 RGPD: AEPD en 72 h; aviso a la empresa cliente)."""
        inc = self._new("security_incidents", tenant_id=actor["tenant_id"], detectado=now, por=actor["id"], descripcion=descripcion,
                        datos_personales=bool(afecta_datos_personales), categorias=list(categorias), estado="abierto",
                        limite_aepd=now + PLAZO_AEPD if afecta_datos_personales else None)
        for u in self.t["users"].values():
            if u["tenant_id"] == actor["tenant_id"] and u["activo"] and u["rol"] in ("admin_empresa", "director"):
                self._send(actor["tenant_id"], u["id"], "email", f"Incidente de seguridad registrado: {descripcion}", now, tipo="incidente")
        self._audit(actor, "incidente", "security_incidents", inc, now)
        return inc

    def compliance_dossier(self, actor, now):
        """Información para la evaluación de impacto (EIPD), el registro de actividades (art. 30) y las auditorías ISO:
        tratamientos, finalidades, plazos, accesos, riesgos y medidas, más las evidencias que genera el CRM."""
        from .model import PermissionDenied, RETENCION_CANDIDATOS
        if actor["rol"] not in ("admin_empresa", "director", "implantador_nea"):
            raise PermissionDenied("dossier")
        tid = actor["tenant_id"]
        roles = sorted({u["rol"] for u in self.t["users"].values() if u["tenant_id"] == tid})
        return {
            "generado": now, "version_modelo": __import__("crm.model", fromlist=["VERSION"]).VERSION, "version_twin": TWIN_VERSION,
            "tratamientos": [
                {"nombre": "Gestión comercial de clientes", "base": "contrato / interés legítimo", "datos": "contactos de empresa, actividad comercial",
                 "plazo": "mientras dure la relación; supresión total a petición"},
                {"nombre": "Twin: autoformación y apoyo al responsable (alto riesgo, Reglamento de IA)", "base": "contrato laboral e interés legítimo documentado (no consentimiento)",
                 "datos": "actividad comercial registrada; nunca ubicación continua, voz ni emociones", "plazo": "configurable por la empresa"},
                {"nombre": "Selección de candidatos (alto riesgo)", "base": "diligencias precontractuales y consentimiento para bolsa de talento",
                 "datos": "informe DNA del test, referencia", "plazo": f"{RETENCION_CANDIDATOS.days} días tras cerrar el proceso"},
                {"nombre": "Grabación de llamadas", "base": "consentimiento del cliente tras aviso", "datos": "audio, transcripción, resumen",
                 "plazo": f"{RETENCION_GRABACIONES.days} días (queda el resumen)"},
                {"nombre": "Email y WhatsApp comercial", "base": "LSSI: consentimiento o relación previa; bajas respetadas", "datos": "email, teléfono", "plazo": "hasta la baja"},
            ],
            "accesos_por_rol": roles,
            "riesgos_y_medidas": [
                ("decisión automatizada sobre trabajadores", "solo sugiere; decisiones humanas registradas; acciones sancionadoras bloqueadas"),
                ("sesgo en selección", "atributos protegidos excluidos y probados en el simulador; decisión final humana"),
                ("reidentificación en comparativas", "seudónimos en informes agregados y exportaciones"),
                ("alertas injustas", "ausencias y festivos descontados, rampa de 30 días, significación estadística, persistencia"),
                ("emociones en el trabajo (prohibido)", "no se analiza voz, tono ni sentimiento"),
                ("desconexión digital", "avisos no urgentes retenidos fuera de horario"),
            ],
            "evidencias": {
                "registro_de_actividad": len([a for a in self.audit if a["tenant_id"] == tid]),
                "decisiones_humanas_twin": sum(len(a.get("decisiones", [])) for a in self.t["twin_alerts"].values() if a["tenant_id"] == tid),
                "incidentes": [{"descripcion": i["descripcion"], "estado": i["estado"], "limite_aepd": i["limite_aepd"]}
                               for i in self.t["security_incidents"].values() if i["tenant_id"] == tid],
                "cambios_del_twin": TWIN_CAMBIOS,
                "pruebas": "batería del simulador (invariantes, verdad independiente) y pruebas de mutación por ciclo",
            },
            "pendiente_fuera_del_producto": ["contrato de encargado (art. 28)", "servidores en la UE y garantías de transferencia",
                                             "cifrado en reposo y tránsito (infraestructura)", "copias y pruebas de restauración",
                                             "pentest anual", "DPO si procede", "revisión de convenios colectivos"],
        }


# ---------------------------------------------------------------------------
# Integración Plaud (grabadoras de voz con IA): la grabación de una visita o reunión llega como
# resumen + transcripción por webhook firmado de la plataforma de desarrolladores de Plaud.
# Principios: nada se guarda en la ficha sin que el comercial lo revise; aviso al cliente obligatorio;
# nunca se guardan análisis de emoción, tono o sentimiento (Reglamento de IA, art. 5); la transcripción se purga.
RETENCION_TRANSCRIPCION_PLAUD = timedelta(days=90)
CAMPOS_PROHIBIDOS_PLAUD = ("sentiment", "sentimiento", "emotion", "emocion", "emoción", "tone", "tono", "mood", "animo", "ánimo")


def _sin_emociones(obj):
    """Quita cualquier campo de emoción, tono o sentimiento que traiga la plantilla de resumen."""
    if isinstance(obj, dict):
        return {k: _sin_emociones(v) for k, v in obj.items() if not any(p in k.lower() for p in CAMPOS_PROHIBIDOS_PLAUD)}
    if isinstance(obj, list):
        return [_sin_emociones(x) for x in obj]
    return obj


class PlaudMixin:
    def plaud_connect(self, actor, webhook_secret, usuarios_plaud):
        """Implantación: secreto del webhook y correspondencia cuenta Plaud → usuario del CRM."""
        from .model import PermissionDenied
        if actor["rol"] not in ("admin_empresa", "director", "implantador_nea"):
            raise PermissionDenied("integración Plaud")
        self.require(actor["tenant_id"], "llamadas")
        self.t["tenants"][actor["tenant_id"]]["plaud"] = {"secreto": webhook_secret, "usuarios": dict(usuarios_plaud), "activo": True}
        self._audit(actor, "plaud_conectado", "tenants", self.t["tenants"][actor["tenant_id"]], None)

    def plaud_webhook(self, tenant_id, cuerpo: bytes, firma: str, now):
        """Entrada del webhook (evento de transcripción completada). Verifica la firma HMAC-SHA256."""
        import hmac, hashlib, json
        from .model import CRMError
        cfg = self.t["tenants"][tenant_id].get("plaud")
        if not cfg or not cfg.get("activo"):
            raise CRMError("Integración Plaud no activa")
        esperada = hmac.new(cfg["secreto"].encode(), cuerpo, hashlib.sha256).hexdigest()
        if not firma or not hmac.compare_digest(esperada, firma.split("=")[-1]):
            raise CRMError("Firma de Plaud no válida")
        ev = json.loads(cuerpo)
        datos = ev.get("data", ev)
        if self.t.get("plaud_notes") and any(n["plaud_id"] == datos.get("id") for n in self.t["plaud_notes"].values()):
            return None  # reintento del mismo evento: idempotente
        uid = cfg["usuarios"].get(datos.get("owner") or datos.get("user"))
        user = self.t["users"].get(uid)
        if not user or not user["activo"]:
            raise CRMError("Grabación de una cuenta Plaud sin usuario activo del CRM")
        inicio = datetime.fromisoformat(datos["start_time"].replace("Z", "+00:00"))
        # cliente: la cita de su agenda que solapa con la grabación (±30 min)
        cita = min((e for e in self.t["events"].values() if e["user_id"] == user["id"] and e.get("contact_id")
                    and abs((e["inicio"] - inicio).total_seconds()) <= 1800),
                   key=lambda e: abs((e["inicio"] - inicio).total_seconds()), default=None)
        con = self.t["contacts"].get(cita["contact_id"]) if cita else None
        resumen = _sin_emociones(datos.get("summary") or {})
        nota = self._new("plaud_notes", tenant_id=tenant_id, user_id=user["id"], plaud_id=datos.get("id"), recibido=now,
                         inicio=inicio, duracion_s=datos.get("duration"), contact_id=con["id"] if con else None,
                         account_id=con["account_id"] if con else None, event_id=cita["id"] if cita else None,
                         resumen=resumen, transcripcion=datos.get("transcript"), estado="pendiente_revision", purgada=None)
        cli = self.t["accounts"][con["account_id"]]["nombre"] if con else "cliente sin identificar"
        self._send(tenant_id, user["id"], "push", f"Nota de Plaud lista para revisar ({cli})", now, tipo="plaud")
        return nota

    def plaud_pending(self, actor):
        return [n for n in self.t["plaud_notes"].values() if n["user_id"] == actor["id"] and n["estado"] == "pendiente_revision"]

    def confirm_plaud_note(self, actor, nota_id, now, cliente_informado, account_id=None, resumen_editado=None, compromisos=None):
        """El comercial revisa: confirma el cliente, que avisó de la grabación, y qué compromisos crea como tareas."""
        from .model import CRMError, PermissionDenied
        n = self._get("plaud_notes", nota_id)
        if n["user_id"] != actor["id"]:
            raise PermissionDenied("nota de otra persona")
        if n["estado"] != "pendiente_revision":
            raise CRMError("Nota ya revisada")
        if not cliente_informado:
            # sin aviso al cliente no se incorpora nada: se descarta el contenido
            n.update(estado="descartada", resumen=None, transcripcion=None, purgada=now, motivo="cliente no informado")
            self._audit(actor, "plaud_descartada", "plaud_notes", n, now)
            return n
        acc_id = account_id or n["account_id"]
        if not acc_id:
            raise CRMError("Elige el cliente de esta reunión")
        texto = resumen_editado or (n["resumen"].get("text") if isinstance(n["resumen"], dict) else str(n["resumen"] or ""))
        act = self.log_activity(actor, "visita", n["inicio"], account_id=acc_id, contact_id=n["contact_id"], origen="plaud", resumen=texto)
        tareas = []
        for c in (compromisos if compromisos is not None else (n["resumen"] or {}).get("action_items", [])):
            tareas.append(self.create_task(actor, c, (now + timedelta(days=2)).date(), now, account_id=acc_id, origen="plaud"))
        n.update(estado="incorporada", account_id=acc_id, activity_id=act["id"], tareas=[t["id"] for t in tareas], revisado=now)
        n["documento_id"] = self._meeting_document(actor, acc_id, n["inicio"], texto, None, [t["titulo"] for t in tareas], now, origen="plaud")["id"]
        self._audit(actor, "plaud_incorporada", "plaud_notes", n, now)
        return n

    def _purge_plaud(self, now):
        for n in self.t["plaud_notes"].values():
            if n.get("transcripcion") and not n["purgada"] and now - n["recibido"] > RETENCION_TRANSCRIPCION_PLAUD:
                n.update(transcripcion=None, purgada=now)  # queda el resumen revisado en la ficha


# ---------------------------------------------------------------------------
# Grabadora propia del CRM: «Grabar reunión» (voz en móvil y PC) y «Grabar videollamada» (PC: pestaña
# de la llamada + micrófono, o transcripción oficial de Meet/Teams/Zoom). Transcripción en la UE,
# resumen estructurado por la IA del CRM, revisión obligatoria del comercial.
DURACION_MAX_GRABACION = timedelta(hours=3)
RETENCION_TRANSCRIPCION = timedelta(days=90)
MODOS_GRABACION = {"presencial": {"microfono"}, "videollamada": {"pestana", "plataforma"}}
PLATAFORMAS_VIDEO = {"meet", "teams", "zoom"}
DIAS_SEMANA = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def _fecha_dicha(texto, hoy):
    """«el viernes», «mañana», «el 15» → fecha (mismo criterio que el intérprete de WhatsApp)."""
    t = texto.lower()
    if "pasado mañana" in t:
        return hoy + timedelta(days=2)
    if "mañana" in t:
        return hoy + timedelta(days=1)
    for i, d in enumerate(DIAS_SEMANA):
        if re.search(rf"\b{d}\b", t):
            return hoy + timedelta(days=(i - hoy.weekday()) % 7 or 7)
    m = re.search(r"\bel (\d{1,2})\b", t)
    if m and 1 <= int(m.group(1)) <= 31:
        n = int(m.group(1))
        y, mo = (hoy.year, hoy.month) if n > hoy.day else ((hoy.year + (hoy.month == 12)), hoy.month % 12 + 1)
        try:
            return date(y, mo, n)
        except ValueError:
            return None
    return None


def extraer_reunion(segmentos, hoy, nombre_comercial):
    """Extractor de referencia (en producción lo hace la IA con salida estructurada y el mismo esquema).
    Nunca produce emociones, tono ni valoraciones de personas."""
    from .interpreter import parse_amount
    out = {"resumen": "", "conclusiones": [], "pendientes": [], "decisiones": [], "importes": [], "proximas_citas": []}
    frases = []
    for s in segmentos:
        for f in re.split(r"(?<=[.!?])\s+", s["texto"].strip()):
            if f:
                frases.append((s.get("hablante", ""), f))
    for hablante, f in frases:
        low = f.lower()
        es_comercial = hablante == "comercial" or hablante == nombre_comercial
        if re.search(r"\b(acordamos|quedamos en|conclusi[oó]n|en resumen|de acuerdo en)\b", low):
            out["conclusiones"].append(f)
        if re.search(r"\b(decidimos|aprobad[oa]|vamos adelante|cerramos|confirmamos)\b", low):
            out["decisiones"].append(f)
        if re.search(r"\b(enviar[ée]|te env[ií]o|os env[ií]o|te mando|os mando|preparar[ée]|llamar[ée]|me encargo|me comprometo)\b", low):
            out["pendientes"].append({"texto": f, "responsable": "comercial" if es_comercial else "cliente", "fecha": _fecha_dicha(low, hoy)})
        elif re.search(r"\b(nos enviar[áa]is|nos mandar[áa]is|os enviaremos|te enviaremos|revisar[ée]mos|lo consulto|lo hablo con)\b", low):
            out["pendientes"].append({"texto": f, "responsable": "cliente" if not es_comercial else "comercial", "fecha": _fecha_dicha(low, hoy)})
        for m in re.finditer(r"([\d\.,]+)(?: ?(mil))? ?(?:euros|€)", low):
            try:
                out["importes"].append(parse_amount(m.group(1), m.group(2)))
            except ValueError:
                pass
        if re.search(r"\b(nos vemos|reuni[oó]n|visita|llamada)\b.*\b(el|mañana|lunes|martes|miércoles|jueves|viernes)\b", low):
            fd = _fecha_dicha(low, hoy)
            if fd:
                h = re.search(r"a las (\d{1,2})", low)
                out["proximas_citas"].append({"texto": f, "fecha": fd, "hora": int(h.group(1)) if h else 10})
    claves = out["conclusiones"][:2] + out["decisiones"][:1] + [p["texto"] for p in out["pendientes"][:2]]
    out["resumen"] = " ".join(dict.fromkeys(claves)) or " ".join(f for _, f in frases[:3])
    return out


class GrabacionesMixin:
    def start_recording(self, actor, modo, fuente, now, aviso_participantes, account_id=None, event_id=None, plataforma=None, asistentes_ids=None):
        """Empieza una grabación. Sin aviso a los participantes no se graba (en videollamada, también mensaje en el chat)."""
        from .model import CRMError
        self.require(actor["tenant_id"], "llamadas")
        if modo not in MODOS_GRABACION or fuente not in MODOS_GRABACION[modo]:
            raise CRMError("Modo o fuente de grabación no válidos")
        if fuente == "plataforma" and plataforma not in PLATAFORMAS_VIDEO:
            raise CRMError("Plataforma de videollamada no soportada")
        if not aviso_participantes:
            raise CRMError("Antes de grabar hay que avisar a todos los participantes")
        if any(r["user_id"] == actor["id"] and r["estado"] == "grabando" for r in self.t["recordings"].values()):
            raise CRMError("Ya hay una grabación en curso")
        ev = self.t["events"].get(event_id) if event_id else None
        if ev and ev["user_id"] != actor["id"]:
            raise CRMError("Esa cita no es tuya")
        acc_id = account_id or (self.t["contacts"][ev["contact_id"]]["account_id"] if ev and ev.get("contact_id") else None)
        if acc_id:
            self.get_account(actor, acc_id)
        asistentes = []  # asistentes del cliente: contacto de la cita, contactos añadidos e invitados externos por email
        for cid in ([ev["contact_id"]] if ev and ev.get("contact_id") else []) + list(asistentes_ids or []):
            k = self.t["contacts"].get(cid)
            if k and k["tenant_id"] == actor["tenant_id"] and not any(a.get("contact_id") == cid for a in asistentes):
                asistentes.append({"contact_id": cid, "nombre": k["nombre"]})
        for inv in (ev.get("invitados", []) if ev else []):
            if isinstance(inv["ref"], str) and "@" in inv["ref"] and not any(a.get("email") == inv["ref"] for a in asistentes):
                asistentes.append({"contact_id": None, "nombre": inv["ref"], "email": inv["ref"]})
        rec = self._new("recordings", tenant_id=actor["tenant_id"], user_id=actor["id"], modo=modo, fuente=fuente, plataforma=plataforma, asistentes=asistentes,
                        account_id=acc_id, event_id=event_id, contact_id=ev.get("contact_id") if ev else None,
                        inicio=now, fin=None, estado="grabando", audio=None, audio_borrado=None,
                        transcripcion=None, extraccion=None, aviso={"participantes": True, "chat": modo == "videollamada", "ts": now})
        self._audit(actor, f"grabacion_inicio:{modo}", "recordings", rec, now)
        return rec

    def stop_recording(self, actor, rec_id, now, audio_ref):
        from .model import CRMError, PermissionDenied
        r = self._get("recordings", rec_id)
        if r["user_id"] != actor["id"]:
            raise PermissionDenied("grabación de otra persona")
        if r["estado"] != "grabando":
            raise CRMError("No está grabando")
        fin = min(now, r["inicio"] + DURACION_MAX_GRABACION)  # tope de duración: se corta sola
        r.update(fin=fin, estado="transcribiendo", audio=audio_ref, duracion_s=int((fin - r["inicio"]).total_seconds()))
        return r

    def transcription_done(self, rec_id, segmentos, now):
        """Llega la transcripción (servicio en la UE o transcripción oficial de la plataforma).
        El audio se borra en ese momento; la IA prepara la propuesta estructurada."""
        r = self._get("recordings", rec_id)
        u = self.t["users"][r["user_id"]]
        segs = [_sin_emociones(dict(s)) for s in segmentos]
        hoy = self.local(r["tenant_id"], r["inicio"]).date()
        r.update(transcripcion=segs, audio=None, audio_borrado=now, estado="pendiente_revision",
                 extraccion=_sin_emociones(extraer_reunion(segs, hoy, u["nombre"])))
        self._send(r["tenant_id"], u["id"], "push", "Resumen de la reunión listo para revisar", now, tipo="grabacion")
        return r

    def import_platform_transcript(self, actor, plataforma, event_id, segmentos, now, asistentes_ids=None):
        """Videollamada de Meet/Teams/Zoom con transcripción oficial activada: se importa sin grabar audio en el CRM."""
        r = self.start_recording(actor, "videollamada", "plataforma", now, aviso_participantes=True, event_id=event_id, plataforma=plataforma,
                                 asistentes_ids=asistentes_ids)
        r.update(fin=now, estado="transcribiendo", audio=None, duracion_s=None)
        return self.transcription_done(r["id"], segmentos, now)

    def meeting_summary_email(self, r, resumen):
        """Resumen para los asistentes del cliente: lo acordado y los próximos pasos de ambas partes.
        Nunca incluye notas internas, importes internos de la oportunidad ni la transcripción."""
        ex = r["extraccion"]
        u = self.t["users"][r["user_id"]]
        loc = self.local(r["tenant_id"], r["inicio"])
        partes = [f"Resumen de nuestra reunión del {loc:%d/%m/%Y}", "", resumen]
        if ex["conclusiones"] or ex["decisiones"]:
            partes += ["", "Acuerdos:"] + [f"- {x}" for x in dict.fromkeys(ex["conclusiones"] + ex["decisiones"])]
        sel = r.get("pendientes_confirmados", ex["pendientes"])
        if sel:
            partes += ["", "Próximos pasos:"] + [f"- {p['texto']}" + (f" ({p['fecha']:%d/%m})" if p.get("fecha") else "") for p in sel]
        if ex["proximas_citas"]:
            c = ex["proximas_citas"][0]
            partes += ["", f"Próxima reunión: {c['fecha']:%d/%m} a las {c['hora']}:00"]
        partes += ["", "Si algo no refleja lo que hablamos, respóndenos a este correo y lo corregimos.", "", u["nombre"]]
        return "\n".join(partes)

    def confirm_recording(self, actor, rec_id, now, account_id=None, resumen=None, pendientes=None, crear_citas=True, aplicar_importe=None,
                          enviar_resumen=True, destinatarios=None):
        """Revisión del comercial: nada entra en la ficha hasta aquí. Pendientes propios → tareas; citas → agenda;
        el importe solo se aplica a la oportunidad si el comercial lo elige."""
        from .model import CRMError, PermissionDenied, STAGE_TYPE
        r = self._get("recordings", rec_id)
        if r["user_id"] != actor["id"]:
            raise PermissionDenied("grabación de otra persona")
        if r["estado"] != "pendiente_revision":
            raise CRMError("No hay nada que revisar")
        acc_id = account_id or r["account_id"]
        if not acc_id:
            raise CRMError("Elige el cliente de esta reunión")
        ex = r["extraccion"]
        texto = resumen if resumen is not None else ex["resumen"]
        if ex["conclusiones"]:
            texto += " · Conclusiones: " + " ".join(ex["conclusiones"])
        act = self.log_activity(actor, "visita" if r["modo"] == "presencial" else "reunion_video", r["inicio"], account_id=acc_id,
                                contact_id=r.get("contact_id"), origen="grabacion", resumen=texto)
        sel = ex["pendientes"] if pendientes is None else [ex["pendientes"][i] for i in pendientes]
        tareas = [self.create_task(actor, ("Cliente: " if p["responsable"] == "cliente" else "") + p["texto"],
                                   p["fecha"] or (now + timedelta(days=2)).date(), now, account_id=acc_id, origen="grabacion")
                  for p in sel]
        citas = []
        if crear_citas and self.has(actor["tenant_id"], "calendar"):
            for c in ex["proximas_citas"]:
                citas.append(self.create_event(actor, f"Seguimiento: {c['texto'][:60]}", datetime.combine(c["fecha"], time(c["hora"])), 60, now,
                                               contact_id=r.get("contact_id"), origen="grabacion"))
        if aplicar_importe is not None:
            d = self._get("deals", aplicar_importe["deal_id"])
            if d["account_id"] != acc_id or STAGE_TYPE[d["stage"]] != "abierta":
                raise CRMError("Oportunidad no válida para este cliente")
            d["importe"] = float(aplicar_importe["importe"])
            self._audit(actor, "importe_desde_grabacion", "deals", d, now)
        r.update(estado="incorporada", account_id=acc_id, activity_id=act["id"], tareas=[t["id"] for t in tareas],
                 citas=[c["id"] for c in citas], revisado=now, pendientes_confirmados=sel)
        r["documento_id"] = self._meeting_document(actor, acc_id, r["inicio"], texto, ex, sel, now, origen="grabacion")["id"]
        # resumen a todos los asistentes del cliente (el comercial puede quitar destinatarios al revisar)
        enviados = []
        if enviar_resumen:
            cuerpo = self.meeting_summary_email(r, resumen if resumen is not None else ex["resumen"])
            for a in r.get("asistentes", []):
                if destinatarios is not None and (a.get("contact_id") or a.get("email")) not in destinatarios:
                    continue
                k = self.t["contacts"].get(a["contact_id"]) if a.get("contact_id") else None
                email = (k or {}).get("email") or a.get("email")
                if not email or (k and k.get("suprimido")):
                    continue
                self.outbox.append({"tenant_id": r["tenant_id"], "user_id": None, "canal": "email", "tipo": "resumen_reunion",
                                    "email": email, "ts": now, "ref": r["id"], "de": actor["id"],
                                    "asunto": f"Resumen de la reunión · {self.t['accounts'][acc_id]['nombre']}", "texto": cuerpo})
                enviados.append(email)
            if enviados:
                self.log_activity(actor, "email", now, account_id=acc_id, origen="grabacion",
                                  resumen=f"Resumen de la reunión enviado a {len(enviados)} asistente(s)")
        r["resumen_enviado_a"] = enviados
        self._audit(actor, "grabacion_incorporada", "recordings", r, now)
        return r

    def _meeting_document(self, actor, acc_id, cuando, texto, ex, pendientes, now, origen):
        """Documento del cliente con el resumen de la reunión, adjunto a sus tarjetas del tablero de equipo,
        para que quien recibe la tarjeta en la fase siguiente tenga lo hablado."""
        loc = self.local(actor["tenant_id"], cuando)
        cuerpo = texto
        if ex and ex.get("decisiones"):
            cuerpo += "\n\nDecisiones:\n" + "\n".join(f"- {x}" for x in ex["decisiones"])
        if pendientes:
            cuerpo += "\n\nPróximos pasos:\n" + "\n".join(f"- {p['texto'] if isinstance(p, dict) else p}" for p in pendientes)
        doc = self._new("documents", tenant_id=actor["tenant_id"], account_id=acc_id, tipo="resumen_reunion", origen=origen,
                        titulo=f"Resumen de reunión · {loc:%d/%m/%Y}", contenido=cuerpo, autor_id=actor["id"], creado=now)
        for card in self.t["cards"].values():
            if card["account_id"] == acc_id and card["estado"] == "activa":
                card.setdefault("adjuntos", []).append(doc["id"])
        return doc

    def client_documents(self, actor, account_id):
        self.get_account(actor, account_id)
        return sorted((d for d in self.t["documents"].values() if d["account_id"] == account_id), key=lambda d: d["creado"], reverse=True)

    def discard_recording(self, actor, rec_id, now):
        r = self._get("recordings", rec_id)
        from .model import PermissionDenied
        if r["user_id"] != actor["id"]:
            raise PermissionDenied("grabación de otra persona")
        r.update(estado="descartada", audio=None, transcripcion=None, extraccion=None, audio_borrado=r["audio_borrado"] or now)
        self._audit(actor, "grabacion_descartada", "recordings", r, now)
        return r

    def _purge_meeting_recordings(self, now):
        for r in self.t["recordings"].values():
            if r.get("transcripcion") and r.get("fin") and now - r["fin"] > RETENCION_TRANSCRIPCION:
                r.update(transcripcion=None, transcripcion_purgada=now)  # queda el resumen revisado en la ficha
