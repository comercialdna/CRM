"""Arnés de pruebas: simula un año de uso (2027) del CRM en PC y móvil.

- Empresa A «Equipo Andalucía» (plan premium): 1 directora + 8 comerciales.
- Empresa B «Distribuciones Norte» (plan pro, baja a básico el 1/10): 1 responsable + 4 comerciales.
- Empresa C «Reformas Levante» (plan básico): 1 admin + 2 comerciales.

Canal PC = acciones desde la web. Canal móvil = PWA y WhatsApp (texto y audio).
El simulador conoce la «verdad» (qué hace cada comercial y qué debería pasar) y la
compara con lo que hace el CRM. Cada discrepancia es una incidencia.
"""
from __future__ import annotations

import inspect
import random
import statistics
import sys
import time as clock
import traceback
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
from crm import model  # noqa: E402
from crm.model import CRM, UTC, CRMError, FeatureNotInPlan, PermissionDenied  # noqa: E402
from decimal import ROUND_HALF_UP, Decimal  # noqa: E402

MAD = ZoneInfo("Europe/Madrid")
Y = 2027
# Calendario laboral aproximado de Andalucía 2027 (nacionales + autonómicos)
FESTIVOS = {date(Y, 1, 1), date(Y, 1, 6), date(Y, 3, 1), date(Y, 3, 25), date(Y, 3, 26), date(Y, 5, 1),
            date(Y, 8, 16), date(Y, 10, 12), date(Y, 11, 1), date(Y, 12, 6), date(Y, 12, 8), date(Y, 12, 25)}
PROVINCIAS = ["Almería", "Cádiz", "Córdoba", "Granada", "Huelva", "Jaén", "Málaga", "Sevilla"]
NOMBRES = ["Ana", "Luis", "Carmen", "Manuel", "Lucía", "Javier", "Rocío", "Antonio", "Elena", "Pablo",
           "Marta", "Rafael", "Isabel", "Sergio", "Pilar", "Alberto", "Rosa", "Fernando", "Inés", "Diego"]
APELLIDOS = ["García", "Martín", "López", "Sánchez", "Romero", "Navarro", "Torres", "Domínguez", "Vázquez",
             "Ramos", "Gil", "Serrano", "Molina", "Morales", "Ortega", "Delgado", "Castro", "Ortiz", "Rubio", "Marín"]
PREF = ["Talleres", "Distribuciones", "Hostal", "Clínica", "Reformas", "Electro", "Agro", "Frutas", "Muebles", "Ópticas", "Bodegas", "Asesoría"]
SUF = ["Ruiz", "Mirador", "Sol", "Guadalquivir", "Alhambra", "Costa", "Sierra", "Atlántico", "Bética", "Levante",
       "Norte", "Olivar", "Marina", "Giralda", "Alcazaba", "Tartessos"]
WD = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]


def laborable(d):
    return d.weekday() < 5 and d not in FESTIVOS


def L(d, h, m=0):
    """datetime local (Madrid) → UTC"""
    return datetime.combine(d, time(h, m)).replace(tzinfo=MAD).astimezone(UTC)


# ----------------------------------------------------------------- verdad
def expected_day(today, cuando):
    kind, val = cuando
    if kind == "hoy":
        return today
    if kind == "mañana":
        return today + timedelta(days=1)
    if kind == "wd":
        delta = (WD.index(val) - today.weekday()) % 7
        return today + timedelta(days=delta or 7)  # «el jueves» dicho un jueves = el de la semana que viene
    n = val
    if n >= today.day:
        return date(today.year, today.month, n)
    y, m = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
    return date(y, m, n)


def expected_time(hora):
    kind, h, m = hora
    if kind == "tarde":
        return time(h + 12, m)
    if kind == "plain" and 1 <= h <= 7:  # en horario comercial «a las 5» = 17:00
        return time(h + 12, m)
    return time(h, m)


class Rep:
    def __init__(self, user, tenant, territory, perfil, params):
        self.u, self.tenant, self.territory, self.perfil, self.p = user, tenant, territory, perfil, params
        self.accounts, self.deals, self.contacts = [], [], []
        self.vac = set()
        self.dev = {}  # indicador -> (desde, hasta)
        self.follow = []  # (fecha, deal_id)

    def deviated(self, ind, d):
        r = self.dev.get(ind)
        return bool(r and r[0] <= d <= r[1])


class Sim:
    def __init__(self, seed=7, ciclo=1, fin=None, ritmo=0.0, al_cerrar_dia=None):
        self.r = random.Random(seed)
        self.ciclo = ciclo
        self.crm = CRM()
        self.inc = {}  # clave -> incidencia
        self.metrics = Counter()
        self.lat = defaultdict(list)
        self.names_used = defaultdict(set)
        self.pending_close = {}  # deal_id -> cmd_id
        self.cmd_expect = {}  # cmd_id -> dict
        self.reps = []
        self.ann = {}
        self.fin = fin or date(Y, 12, 31)       # último día simulado
        self.ritmo = ritmo                      # segundos reales por hora simulada (0 = lo más rápido posible)
        self.al_cerrar_dia = al_cerrar_dia      # gancho para el panel en vivo

    # ------------------------------------------------------- incidencias
    def incident(self, key, severidad, area, canal, titulo, detalle="", ejemplo=None):
        i = self.inc.get(key)
        if i:
            i["ocurrencias"] += 1
            return
        self.inc[key] = {"id": key, "severidad": severidad, "area": area, "canal": canal, "titulo": titulo,
                         "detalle": detalle, "ejemplo": ejemplo, "ocurrencias": 1}

    def safe(self, canal, fn, *a, **kw):
        t0 = clock.perf_counter()
        try:
            return fn(*a, **kw)
        except (PermissionDenied, FeatureNotInPlan, CRMError) as e:
            self.metrics[f"error_controlado_{type(e).__name__}"] += 1
            raise
        except Exception as e:  # fallo no controlado = incidencia crítica
            tb = traceback.extract_tb(e.__traceback__)[-1]
            self.incident(f"EXC-{type(e).__name__}-{tb.name}", "crítica", "estabilidad", canal,
                          f"Excepción no controlada {type(e).__name__} en {tb.name}",
                          str(e)[:200], f"{tb.filename.split('/')[-1]}:{tb.lineno}")
            return None
        finally:
            self.lat[fn.__name__].append(clock.perf_counter() - t0)

    def has_api(self, name):
        return hasattr(self.crm, name)

    # ----------------------------------------------------------- montaje
    def setup(self):
        c, r = self.crm, self.r
        t0 = L(date(Y, 1, 1), 9)
        self.A = c.create_tenant("Equipo Andalucía", "premium", "+34900000001")
        self.B = c.create_tenant("Distribuciones Norte", "pro", "+34900000002")
        self.C = c.create_tenant("Reformas Levante", "basico", "+34900000003")
        self.dir = c.add_user(self.A["id"], "Directora Regional", "director", t0, movil="+34600000000")
        # por encima de la Directora Regional: Director Comercial (aprueba lo que supera el tope de ella)
        self.dc = c.add_user(self.A["id"], "Director Comercial", "director", t0, movil="+34600000009")
        self.dir["manager_id"] = self.dc["id"]
        self.terr = {p: c.add_territory(self.A["id"], p) for p in PROVINCIAS}
        self.prefs_whatsapp = set()
        for i, prov in enumerate(PROVINCIAS):
            u = c.add_user(self.A["id"], f"Comercial {prov}", "comercial", t0, movil=f"+3461000000{i}",
                           territory_ids={self.terr[prov]["id"]}, manager_id=self.dir["id"])
            perfil = self.perfil(r)
            rep = Rep(u, self.A, self.terr[prov], perfil, {})
            self.params(rep)
            start = date(Y, 8, 2) if i % 2 == 0 else date(Y, 8, 9)
            rep.vac = {start + timedelta(days=k) for k in range(19)}
            self.reps.append(rep)
            self.prefs_whatsapp.add(u["id"])
        # desviaciones reales (verdad del simulador)
        self.rep("Málaga").dev["seguimiento_5d_pct"] = (date(Y, 1, 1), date(Y, 12, 31))
        self.rep("Córdoba").dev["proxima_accion_pct"] = (date(Y, 1, 1), date(Y, 5, 31))
        self.rep("Huelva").dev["contactos_semana"] = (date(Y, 4, 1), date(Y, 6, 30))
        for rep in self.reps:
            self.params(rep)
            c.link_dna(self.dir, rep.u["id"], rep.perfil, t0)
        self.safe("pc", c.set_report_settings, self.dir, {"semanal", "mensual"}, ("email",))
        # empresa B
        tB = c.add_territory(self.B["id"], "Norte")
        self.respB = c.add_user(self.B["id"], "Responsable Norte", "responsable", t0, movil="+34620000000",
                                territory_ids={tB["id"]})
        for i in range(4):
            u = c.add_user(self.B["id"], f"Comercial Norte {i}", "comercial", t0, movil=f"+3462100000{i}",
                           territory_ids={tB["id"]}, manager_id=self.respB["id"])
            rep = Rep(u, self.B, tB, self.perfil(r), {})
            self.params(rep)
            c.link_dna(self.respB, u["id"], rep.perfil, t0)
            self.reps.append(rep)
        self.safe("pc", c.set_report_settings, self.respB, {"semanal"}, ("email",))
        # empresa C
        tC = c.add_territory(self.C["id"], "Levante")
        self.admC = c.add_user(self.C["id"], "Admin Levante", "admin_empresa", t0, movil="+34630000000")
        for i in range(2):
            u = c.add_user(self.C["id"], f"Comercial Levante {i}", "comercial", t0, movil=f"+3463100000{i}",
                           territory_ids={tC["id"]}, manager_id=self.admC["id"])
            self.reps.append(Rep(u, self.C, tC, self.perfil(r), {}))
            self.params(self.reps[-1])
        self.apply_capability_setup()

    def team_role(self, rep):
        return rep.u.get("rol_equipo")

    def is_team(self, rep):
        return self.has_api("board_active") and self.crm.board_active(rep.tenant["id"])

    def apply_capability_setup(self):
        """Configuración que el producto debería permitir (si existe la API)."""
        c = self.crm
        if self.has_api("set_user_prefs"):
            for uid in self.prefs_whatsapp:
                c.set_user_prefs(c.t["users"][uid], canales_alarma=("push", "whatsapp"))
        else:
            self.incident("GAP-PREF-ALARMAS", "media", "agenda", "móvil",
                          "No se puede elegir el canal de las alarmas por usuario (push/WhatsApp/email)",
                          "La especificación dice que las alarmas llegan por el canal preferido, pero no hay preferencias de usuario.")
        if self.has_api("set_absence"):
            for rep in self.reps:
                if rep.vac:
                    c.set_absence(rep.u, min(rep.vac), max(rep.vac), "vacaciones")
        if self.has_api("set_holidays"):
            c.set_holidays(self.A["id"], sorted(FESTIVOS))
        if self.has_api("import_data"):
            self.import_history()
        if self.has_api("create_booking_page"):
            self.setup_premium()
        if self.has_api("configure_company"):
            self.catalogo = [{"sku": "S1", "nombre": "Licencia anual", "precio": 1250.0, "coste": 700.0, "familia": "licencias"},
                             {"sku": "S2", "nombre": "Implantación", "precio": 349.5, "coste": 180.0, "familia": "servicios"},
                             {"sku": "S3", "nombre": "Formación", "precio": 99.99, "coste": 35.0, "familia": "servicios"},
                             {"sku": "S4", "nombre": "Consumible", "precio": 18.35, "coste": 12.0, "familia": "consumibles"}]
            c.configure_company(self.dir, catalogo=self.catalogo, margen_minimo=0.25,
                                niveles={"comercial": {"dto_max": 0.10, "importe_max": 15000, "puede_bajar_margen": False},
                                         self.dir["id"]: {"dto_max": 0.25, "importe_max": 60000, "puede_bajar_margen": True}},
                                checklists={"propuesta": ["Decisor identificado", "Presupuesto enviado"], "negociacion": ["Condiciones validadas"]})
        if self.has_api("set_quote_branding"):
            self.setup_quotes()
        if self.has_api("set_sales_asset"):
            c.set_sales_asset(self.dir, "B2B", 7000, 45, False)
            c.set_sales_asset(self.respB, "B2B", 15000, 70, True)
        if self.has_api("set_team"):
            rb = [x for x in self.reps if x.tenant is self.B]
            c.set_team(self.respB, "ciclo_completo", {x.u["id"]: rl for x, rl in zip(rb, ["cazador", "consultor", "closer", "granjero"])})
            rc = [x for x in self.reps if x.tenant is self.C]
            c.set_team(self.admC, "calle_backoffice", {rc[0].u["id"]: "calle", rc[1].u["id"]: "backoffice"})

    def import_history(self):
        c, r = self.crm, self.r
        filas, esperado = [], {"clientes": 0, "oportunidades": 0, "errores": 3, "duplicados": 2}
        base = datetime(2026, 9, 1, 10, 0, tzinfo=MAD)
        for rep in [x for x in self.reps if x.tenant is self.A]:
            pf = self.p_today(rep, date(Y, 1, 5))["p_follow"]
            for k in range(35):
                t0 = base + timedelta(days=r.randint(0, 110), minutes=r.randint(0, 400))
                f = {"nombre": self.new_account_name(rep), "cif": f"A{r.randint(10000000, 99999999)}",
                     "provincia": rep.territory["nombre"], "comercial": rep.u["nombre"],
                     "contacto": self.new_contact_name(rep), "telefono": f"+3467{r.randint(1000000, 9999999)}",
                     "creado": t0, "oportunidades": []}
                hist, ts = [("nuevo", t0)], t0
                fin = r.choice(["ganada", "perdida", "abierta", "abierta"])
                for st in model.STAGES[1:6]:
                    ts += timedelta(days=r.randint(3, 12))
                    if ts > datetime(2026, 12, 30, tzinfo=MAD):
                        break
                    hist.append((st, ts))
                    if fin == "abierta" and r.random() < 0.3:
                        break
                acts = []
                if hist[-1][0] == "propuesta" or any(s_ == "propuesta" for s_, _ in hist):
                    tp = next(t for s_, t in hist if s_ == "propuesta")
                    lag = r.randint(1, 3) if r.random() < pf else r.randint(9, 14)
                    acts.append(("llamada", tp + timedelta(days=lag)))
                if fin != "abierta" and hist[-1][0] in ("propuesta", "negociacion"):
                    hist.append((fin, hist[-1][1] + timedelta(days=r.randint(3, 10))))
                acts += [("llamada", t0 + timedelta(days=1)), ("visita", t0 + timedelta(days=r.randint(2, 20)))]
                f["oportunidades"].append({"importe": r.choice([1500, 4500, 7800, 12000]), "historial": hist,
                                           "actividades": acts, "motivo": "precio" if hist[-1][0] == "perdida" else None})
                filas.append(f)
                esperado["clientes"] += 1
                esperado["oportunidades"] += 1
        filas += [dict(filas[0], nombre="Duplicado A", oportunidades=[]), dict(filas[1], nombre="Duplicado B", oportunidades=[])]
        filas += [{"nombre": "Fila mala 1", "provincia": "Madrid", "comercial": "Comercial Sevilla"},
                  {"nombre": "Fila mala 2", "provincia": "Sevilla", "comercial": "Fulano"}, {"nombre": "Fila mala 3"}]
        self.implantador = c.add_user(self.A["id"], "Implantación NEA", "implantador_nea", L(date(Y, 1, 1), 8))
        try:
            c.import_data(self.dir, filas[:1], L(date(Y, 1, 1), 8))
            self.incident("IMPORT-PERMISOS", "alta", "seguridad", "pc", "La empresa cliente ve el botón interno de importación")
        except PermissionDenied:
            pass
        res = c.import_data(self.implantador, filas, L(date(Y, 1, 1), 8))
        self.metrics["importados_clientes"] = res["clientes"]
        self.metrics["importados_actividades"] = res["actividades"]
        for k in ("clientes", "oportunidades", "duplicados"):
            if res[k] != esperado[k]:
                self.incident(f"IMPORT-{k}", "alta", "datos", "pc", f"La importación no cuadra en {k}", f"{res[k]} vs {esperado[k]}")
        if len(res["errores"]) != esperado["errores"]:
            self.incident("IMPORT-ERRORES", "alta", "datos", "pc", "La importación no informa de las filas erróneas")
        if self.has_api("set_birthday"):
            imp = [k for k in c.t["contacts"].values() if k["tenant_id"] == self.A["id"]]
            for k in imp:
                acc = c.t["accounts"][k["account_id"]]
                owner = c.t["users"][acc["owner_id"]]
                k["email"] = k.get("email") or f"c{k['id']}@cliente.es"
                acepta = self.r.random() < 0.8
                self.ann.setdefault("consent_fel", {})[k["id"]] = acepta  # verdad del simulador
                if self.r.random() < 0.6:
                    dia, mes = (29, 2) if self.r.random() < 0.03 else (self.r.randint(1, 28), self.r.randint(1, 12))
                    c.set_birthday(owner, k["id"], dia, mes, acepta)
                else:
                    k["acepta_felicitaciones"] = acepta
        for rep in [x for x in self.reps if x.tenant is self.A]:
            accs = [a for a in c.t["accounts"].values() if a["owner_id"] == rep.u["id"] and a["origen"] == "importacion"]
            ids = {a["id"] for a in accs}
            rep.accounts += accs
            rep.contacts += [k for k in c.t["contacts"].values() if k["account_id"] in ids]
            rep.deals += [d for d in c.t["deals"].values() if d["account_id"] in ids]

    TRANSCRIPCIONES = [
        "Buenos días, le llamo por la propuesta. El cliente pide revisar el plazo de entrega. Quedamos en enviar el presupuesto actualizado el viernes.",
        "Hablamos del pedido de primavera. Quiere una demo para su equipo. Le propongo una reunión el martes.",
        "Seguimiento de la instalación. Todo correcto, sin incidencias. Volveré a llamar el mes que viene.",
    ]

    def setup_premium(self):
        c = self.crm
        provs = ["meet", "teams"]
        for i, rep in enumerate([x for x in self.reps if x.tenant is self.A]):
            c.set_user_prefs(rep.u, video=provs[i % 2], buffer_min=30)
            rep.booking = c.create_booking_page(rep.u, duracion=30, dias=14)
        c.set_user_prefs(self.dir, video="zoom")
        # 1:1 semanal de la directora con cada comercial (todo el año, con videollamada)
        self.ann["unoauno"] = []
        for i, rep in enumerate([x for x in self.reps if x.tenant is self.A]):
            evs = c.create_event(self.dir, f"1:1 {rep.u['nombre']}", datetime(Y, 1, 11, 9 + i % 8, 0), 30, L(date(Y, 1, 1), 9),
                                 tipo="reunion", invitados=[rep.u["id"]], recurrencia={"freq": "weekly", "count": 50})
            self.ann["unoauno"].append((rep, evs))
        self.seq = c.create_sequence(self.dir, "Bienvenida lead web", [
            {"dias": 0, "asunto": "Gracias por contactar, {nombre}", "cuerpo": "Hola {nombre}, gracias por tu interés."},
            {"dias": 3, "asunto": "{nombre}, ¿hablamos?", "cuerpo": "Hola {nombre}, ¿te viene bien una llamada esta semana?"},
            {"dias": 7, "asunto": "Último mensaje", "cuerpo": "Hola {nombre}, te dejo mi agenda para reservar cita."}])
        try:
            c.create_booking_page(next(x for x in self.reps if x.tenant is self.C).u)
            self.incident("PLAN-RESERVAS", "media", "planes", "pc", "Un plan básico puede crear páginas de reserva")
        except FeatureNotInPlan:
            pass

    PAUTAS = [{"familia": "licencias", "dto_max": 0.05}, {"familia": "licencias", "cantidad_min": 4, "dto_max": 0.10},
              {"familia": "servicios", "dto_max": 0.15}, {"familia": "consumibles", "dto_max": 0.0},
              {"familia": "consumibles", "dto_max": 0.10, "desde": date(Y, 3, 1), "hasta": date(Y, 3, 31)}]  # campaña temporal

    def setup_quotes(self):
        c = self.crm
        if not getattr(self, "catalogo", None):
            return
        c.t["tenants"][self.A["id"]]["implantacion"]["pautas"] = self.PAUTAS
        # A: genera la plantilla desde el logo (blanco, azul corporativo, amarillo)
        tpl = c.set_quote_branding(self.dir, "desde_logo", L(date(Y, 1, 1), 8),
                                   logo={"archivo": "logo-andalucia.png", "colores_dominantes": ["#FFFFFF", "#0B3D91", "#F2C300", "#111111"]})
        if tpl["principal"] != "#0B3D91" or tpl["secundario"] != "#F2C300" or tpl["contraste_cabecera"] < 4.5:
            self.incident("MARCA-LOGO", "alta", "presupuestos", "pc", "La plantilla generada desde el logo elige mal el color o no se lee", str(tpl))
        if self.r.random() < 2:  # sin aprobar aún: no se puede generar el documento
            self.ann["tpl_pendiente"] = True
        c.set_sales_mode(self.dir, "consultivo")
        # B: plantilla propia con Pantone
        try:
            tB = c.set_quote_branding(self.respB if self.respB["rol"] != "responsable" else self.dir, "plantilla_propia", L(date(Y, 1, 1), 8),
                                      plantilla={"logo": "norte.svg", "colores": ["PANTONE 286 C", "#FFCD00"]})
            if tB["principal"] != "#0033A0":
                self.incident("MARCA-PANTONE", "media", "presupuestos", "pc", "El Pantone no se traduce a su color")
        except PermissionDenied:
            pass
        try:
            c.set_quote_branding(self.dir, "plantilla_propia", L(date(Y, 1, 1), 8), plantilla={"logo": "x.png", "colores": ["PANTONE 9999 Z"]})
            self.incident("MARCA-PANTONE-DESCONOCIDO", "media", "presupuestos", "pc", "Se acepta un Pantone desconocido sin pedir su color")
        except CRMError:
            pass
        c.set_quote_branding(self.dir, "desde_logo", L(date(Y, 1, 1), 8),
                             logo={"archivo": "logo-andalucia.png", "colores_dominantes": ["#FFFFFF", "#0B3D91", "#F2C300", "#111111"]})
        try:
            c.render_quote_html(self.dir, -1)
        except Exception:
            pass
        c.approve_branding(self.dir, L(date(Y, 1, 2), 9))
        if not all(x["hecho"] for x in c.implementation_checklist(self.dir)):
            self.incident("IMPLANTACION-INCOMPLETA", "media", "presupuestos", "pc", "Checklist de implantación de presupuestos incompleto",
                          str([x["paso"] for x in c.implementation_checklist(self.dir) if not x["hecho"]]))

    def perfil(self, r):
        return {"arquetipo": r.choice(["Cazador", "Granjero", "Consultor", "Estratega"]),
                "macrodominios": {"prospeccion": r.randint(40, 95), "relacion": r.randint(40, 95),
                                  "seguimiento": r.randint(35, 95), "resultados": r.randint(40, 95)},
                "motivacion": r.sample(["retos a corto plazo", "reconocimiento visible", "autonomía",
                                        "competición sana", "aprendizaje", "estabilidad"], 3)}

    def params(self, rep):
        md = rep.perfil["macrodominios"]
        exp_c = 15 + 0.2 * md["prospeccion"]
        exp_v = 6 + 0.08 * md["relacion"]
        rep.p = {"contactos_dia": exp_c * 1.1 / 5, "visitas_dia": exp_v * 1.1 / 21, "p_follow": 0.96,
                 "p_next": 0.985, "lead_rate": 0.45}
        rep.exp = {"contactos_semana": exp_c, "visitas_mes": exp_v}

    def rep(self, prov):
        return next(x for x in self.reps if x.u["nombre"] == f"Comercial {prov}" and x.u["activo"])

    def p_today(self, rep, d):
        p = dict(rep.p)
        if rep.deviated("contactos_semana", d):
            p["contactos_dia"] *= 0.5
        if rep.deviated("seguimiento_5d_pct", d):
            p["p_follow"] = 0.45
        if rep.deviated("proxima_accion_pct", d):
            p["p_next"] = 0.55
        return p

    # ----------------------------------------------------- generadores
    def new_account_name(self, rep):
        for _ in range(500):
            n = f"{self.r.choice(PREF)} {self.r.choice(SUF)}"
            if n not in self.names_used[rep.tenant["id"]]:
                self.names_used[rep.tenant["id"]].add(n)
                return n
        n = f"{self.r.choice(PREF)} {self.r.choice(SUF)} {self.r.choice(SUF)}"
        self.names_used[rep.tenant["id"]].add(n)
        return n

    def new_contact_name(self, rep):
        for _ in range(200):
            n = f"{self.r.choice(NOMBRES)} {self.r.choice(APELLIDOS)}"
            if n not in self.names_used[("c", rep.tenant["id"])] and n != "José Pérez":
                self.names_used[("c", rep.tenant["id"])].add(n)
                return n
        return f"{self.r.choice(NOMBRES)} {self.r.choice(APELLIDOS)} {self.r.choice(APELLIDOS)}"

    # --------------------------------------------------------- acciones
    def act_new_lead(self, rep, now, canal):
        c = self.crm
        cif = f"B{self.r.randint(10000000, 99999999)}"
        acc = self.safe(canal, c.create_account, rep.u, self.new_account_name(rep), rep.territory["id"], now, cif=cif)
        if not acc:
            return
        con = self.safe(canal, c.create_contact, rep.u, acc["id"], self.new_contact_name(rep), now, telefono=f"+3469{self.r.randint(1000000, 9999999)}")
        deal = self.safe(canal, c.create_deal, rep.u, acc["id"], self.r.choice([1500, 2400, 4500, 7800, 12000, 18500]), now)
        rep.accounts.append(acc)
        if con:
            rep.contacts.append(con)
        if deal:
            rep.deals.append(deal)
            self.metrics[f"acciones_{canal}"] += 3
            if self.r.random() < self.p_today(rep, now.astimezone(MAD).date())["p_next"]:
                self.safe(canal, c.create_task, rep.u, "Primer contacto", (now + timedelta(days=2)).date(), now,
                          deal_id=deal["id"], account_id=acc["id"])

    def act_repeat_deal(self, rep, now, canal):
        won = [d for d in rep.deals if d["stage"] == "ganada"]
        if won:
            d0 = self.r.choice(won)
            d = self.safe(canal, self.crm.create_deal, rep.u, d0["account_id"], self.r.choice([900, 2000, 3500]), now)
            if d:
                rep.deals.append(d)

    def offline(self, rep):
        return rep.u["id"] in self.ann.get("offline_hoy", {})

    def mobile_log(self, rep, tipo, now, account_id, deal_id=None):
        if self.offline(rep):
            self.ann["offline_hoy"][rep.u["id"]].append({"op": "actividad", "tipo": tipo, "ts": now, "account_id": account_id, "deal_id": deal_id})
            self.metrics["offline_acciones"] += 1
            return
        self.safe("móvil", self.crm.log_activity, rep.u, tipo, now, account_id=account_id, deal_id=deal_id, origen="movil")

    def act_contacts(self, rep, now, n):
        for _ in range(n):
            if not rep.accounts:
                return
            canal = "pc" if self.offline(rep) else ("móvil" if self.r.random() < 0.6 else "pc")
            canal = "móvil" if self.offline(rep) else canal
            acc = self.r.choice(rep.accounts[-40:])
            tipo = self.r.choice(["llamada", "whatsapp", "email"])
            if canal == "móvil" and tipo == "llamada" and self.has_api("call") and rep.tenant is self.A and not self.offline(rep) \
                    and rep.contacts and self.r.random() < 0.5:
                con = self.r.choice(rep.contacts[-40:])
                if con.get("suprimido"):
                    continue
                ok = self.r.random() < 0.8
                cl = self.safe("móvil", self.crm.call, rep.u, con["id"], now, self.r.randint(40, 600), ok, self.r.choice(self.TRANSCRIPCIONES))
                if cl:
                    self.metrics["llamadas"] += 1
                    if cl["grabada"] != ok:
                        self.incident("LLAMADA-CONSENTIMIENTO", "crítica", "legal", "móvil",
                                      "La grabación no respeta la decisión del cliente", "grabada sin consentimiento" if cl["grabada"] else "")
            elif canal == "móvil":
                self.mobile_log(rep, tipo, now, acc["id"])
            else:
                self.safe(canal, self.crm.log_activity, rep.u, tipo, now, account_id=acc["id"], origen="web")
            self.metrics[f"acciones_{canal}"] += 1

    def act_visit(self, rep, now):
        if rep.accounts:
            acc = self.r.choice(rep.accounts[-40:])
            self.mobile_log(rep, "visita", now, acc["id"])
            self.metrics["acciones_móvil"] += 1

    def advance_deals(self, rep, now, p):
        c, d_today = self.crm, now.astimezone(MAD).date()
        deals = rep.deals
        if self.is_team(rep):  # en equipo cada uno trabaja las tarjetas que tiene asignadas
            deals = [d for d in c.t["deals"].values() if d["owner_id"] == rep.u["id"] and d["stage"] not in ("ganada", "perdida")]
        for d in list(deals):
            if d["stage"] in ("ganada", "perdida") or d["id"] in self.pending_close:
                continue
            idx = model.STAGES.index(d["stage"])
            if d["stage"] in ("propuesta", "negociacion"):
                lento = self.is_team(rep) and self.team_role(rep) == "closer"
                if self.r.random() < (0.03 if lento else 0.09):
                    if d["stage"] == "propuesta":
                        self.move(rep, d, "negociacion", now, p)
                    elif self.r.random() < 0.6:
                        if self.r.random() < 0.5:
                            self.close_by_whatsapp(rep, d, now)
                        else:
                            self.move(rep, d, "ganada", now, p)
                    else:
                        self.move(rep, d, "perdida", now, p, motivo=self.r.choice(["precio", "competencia", "sin necesidad"]))
            elif self.r.random() < 0.14:
                nxt = model.STAGES[idx + 1]
                self.move(rep, d, nxt, now, p)
                if nxt == "propuesta":
                    lag = self.r.randint(1, 4) if self.r.random() < p["p_follow"] else self.r.randint(8, 15)
                    rep.follow.append((d_today + timedelta(days=lag), d["id"]))

    def safe_expect_error(self, fn, *a, **k):
        from crm.model import CRMError
        try:
            fn(*a, **k)
        except CRMError:
            return True
        self.incident("VENTA-0", "alta", "embudo", "pc", "Se puede marcar como ganada una venta sin importe")
        return False

    def move(self, rep, d, stage, now, p, motivo=None):
        canal = "pc" if self.r.random() < 0.5 else "móvil"
        c = self.crm
        importe = None
        if stage == "ganada" and not d.get("importe"):
            # un lead web llega sin importe: el CRM exige indicarlo al cerrar (antes se aceptaba 0 €)
            if self.safe_expect_error(c.move_deal, rep.u, d["id"], stage, now):
                self.metrics["cierre_sin_importe_bloqueado"] = self.metrics.get("cierre_sin_importe_bloqueado", 0) + 1
            importe = self.r.choice([1500, 2400, 3600, 4500, 7800])
        if self.offline(rep):  # sin cobertura: se encola en el móvil
            self.ann["offline_hoy"][rep.u["id"]].append({"op": "etapa", "deal_id": d["id"], "stage": stage, "ts": now,
                                                          "version_vista": d.get("version", 0), "motivo": motivo, "importe": importe})
            self.ann.setdefault("offline_moves", set()).add(d["id"])
            self.metrics["offline_acciones"] += 1
            return
        if stage == "ganada" and canal == "pc" and self.has_api("create_quote") and self.r.random() < 0.4:
            return self.close_with_quote(rep, d, now)
        res = self.safe(canal, c.move_deal, rep.u, d["id"], stage, now, importe=importe, motivo=motivo, origen="web" if canal == "pc" else "movil")
        if res is None:
            return
        for tk in c.tasks_by_deal.get(d["id"], []):
            if tk["estado"] == "pendiente":
                self.safe(canal, c.complete_task, rep.u, tk["id"], now)
        if stage not in ("ganada", "perdida") and self.r.random() < p["p_next"]:
            self.safe(canal, c.create_task, rep.u, "Próximo paso", (now + timedelta(days=self.r.randint(3, 7))).date(),
                      now, deal_id=d["id"], account_id=d["account_id"])
        self.metrics[f"acciones_{canal}"] += 1

    def close_with_quote(self, rep, d, now):
        c = self.crm
        if getattr(self, "catalogo", None) and rep.tenant is self.A:
            lineas = []
            for _ in range(self.r.randint(1, 4)):
                p_ = self.r.choice(self.catalogo)
                ln = {"sku": p_["sku"], "cantidad": self.r.randint(1, 5), "precio": p_["precio"], "dto": self.r.choice([0, 0.05, 0.1, 0.15, 0.3])}
                if self.r.random() < 0.08:
                    ln.update(dto=0.05, especial=True, motivo_especial="Cliente estratégico")
                lineas.append(ln)
        else:
            lineas = [{"cantidad": self.r.randint(1, 5), "precio": self.r.choice([99.99, 349.5, 1250.0, 18.35]),
                       "dto": self.r.choice([0, 0.05, 0.125])} for _ in range(self.r.randint(1, 4))]
        q = self.safe("pc", c.create_quote, rep.u, d["id"], lineas, now)
        if not q:
            return
        if self.has_api("decide_approval") and rep.tenant is self.A:
            if not self.check_approval(rep, q, lineas, now):
                return
        base = sum((Decimal(str(l["cantidad"] * l["precio"] * (1 - l["dto"]))).quantize(Decimal("0.01"), ROUND_HALF_UP) for l in lineas), Decimal(0))
        iva = (base * Decimal("0.21")).quantize(Decimal("0.01"), ROUND_HALF_UP)
        if q["base"] != base or q["total"] != base + iva:
            self.incident("PRESUPUESTO-IMPORTES", "alta", "presupuestos", "pc", "Presupuesto con importes o IVA mal calculados",
                          "", f"{q['numero']}: {q['total']} vs {base + iva}")
        self.ann.setdefault("quotes", []).append(q)
        self.metrics["presupuestos"] += 1
        if self.has_api("send_quote_email") and rep.tenant is self.A:
            return self.quote_email_flow(rep, d, q, now)
        self.safe("pc", c.accept_quote, rep.u, q["id"], now + timedelta(minutes=5))
        if d["stage"] != "ganada" or abs(d["importe"] - float(base)) > 0.01:
            self.incident("PRESUPUESTO-CIERRE", "alta", "presupuestos", "pc", "Aceptar el presupuesto no cierra la oportunidad con su importe")
        self.metrics["presupuestos"] += 1

    def check_approval(self, rep, q, lineas, now):
        """Verdad independiente del nivel de decisión: devuelve False si el presupuesto no puede seguir."""
        c = self.crm
        cat = {p["sku"]: p for p in self.catalogo}
        base = float(q["base"])
        coste = sum(cat[l["sku"]]["coste"] * l["cantidad"] for l in lineas)
        margen = (base - coste) / base if base else 0

        def rango(l):
            fam = cat[l["sku"]]["familia"]
            hoy = now.astimezone(MAD).date()
            ps = [p["dto_max"] for p in self.PAUTAS if p["familia"] == fam and l["cantidad"] >= p.get("cantidad_min", 0)
                  and p.get("desde", hoy) <= hoy <= p.get("hasta", hoy)]
            return min(0.10, max(ps)) if ps else 0.10
        if getattr(self.crm, "allowed_discount", None) and self.crm.t["tenants"][self.A["id"]]["implantacion"].get("pautas"):
            necesita = any(l["dto"] > rango(l) + 1e-9 or l.get("especial") for l in lineas) or base > 15000 or margen < 0.25
            if q.get("rangos") and [round(x, 4) for x in q["rangos"]] != [round(rango(l), 4) for l in lineas]:
                self.incident("PRESUPUESTO-RANGO", "alta", "precios", "pc", "El rango de decisión por línea no coincide con las pautas", f"{q['rangos']}")
        else:
            necesita = max(l["dto"] for l in lineas) > 0.10 or base > 15000 or margen < 0.25
        aps = [a for a in c.t["approvals"].values() if a["quote_id"] == q["id"]]
        if necesita != bool(aps) or necesita != (q["estado"] == "pendiente_aprobacion"):
            if q["estado"] == "listo" and not necesita and not aps:
                pass
            else:
                self.incident("APROBACION-NIVEL", "crítica", "precios", "pc", "No se respeta el nivel de decisión del comercial",
                              f"necesita {necesita}, estado {q['estado']}", q["numero"])
                return q["estado"] in ("enviado", "listo")
        if abs(q.get("margen", margen) - margen) > 0.001:
            self.incident("APROBACION-MARGEN", "alta", "precios", "pc", "Margen del presupuesto mal calculado")
        if not necesita:
            return True
        self.metrics["peticiones_valoracion"] += 1
        ap = aps[0]
        try:
            c.accept_quote(rep.u, q["id"], now)
            self.incident("APROBACION-SALTADA", "crítica", "precios", "pc", "Se acepta un presupuesto pendiente de valoración")
        except CRMError:
            pass
        try:
            c.decide_approval(rep.u, ap["id"], True, "", now)
            self.incident("APROBACION-AUTO", "crítica", "seguridad", "pc", "Un comercial aprueba su propio presupuesto")
        except PermissionDenied:
            pass
        tope_dir = self.crm.t["tenants"][self.A["id"]]["implantacion"]["niveles"].get(self.dir["id"])
        supera = bool(tope_dir) and (max(l["dto"] for l in lineas) > tope_dir["dto_max"] + 1e-9 or base > tope_dir["importe_max"])
        esperado = self.dc["id"] if supera else rep.u["manager_id"]
        if ap["aprobador"] != esperado:
            self.incident("APROBACION-DESTINO", "alta", "precios", "pc", "La petición no va a quien tiene nivel para aprobarla",
                          f"supera tope de la directora: {supera}")
        if supera:
            self.metrics["valoraciones_escaladas"] = self.metrics.get("valoraciones_escaladas", 0) + 1
            try:
                c.decide_approval(self.dir, ap["id"], True, "", now)
                self.incident("APROBACION-TOPE", "crítica", "precios", "pc", "Un mando aprueba un descuento por encima de su propio tope")
            except (CRMError, PermissionDenied):
                pass
        decisor = self.dc if supera else self.dir
        try:
            c.decide_approval(self.dir, ap["id"], False, "", now)
            self.incident("APROBACION-SIN-COMENTARIO", "media", "precios", "pc", "Se rechaza sin comentario")
        except CRMError:
            pass
        if self.has_api("send_quote_email"):
            con = next((k for k in rep.contacts if c.t["contacts"][k["id"]]["account_id"] == c.t["deals"][q["deal_id"]]["account_id"]), None)
            if con:
                try:
                    c.send_quote_email(rep.u, q["id"], con["id"], now)
                    self.incident("ENVIO-SIN-VALORACION", "crítica", "precios", "pc", "Se envía al cliente un presupuesto pendiente de valoración")
                except CRMError:
                    pass
        if self.r.random() < 0.75:
            c.decide_approval(decisor, ap["id"], True, "Cliente estratégico", now + timedelta(minutes=1))
            return True
        c.decide_approval(decisor, ap["id"], False, "Margen insuficiente, revisa el descuento", now + timedelta(minutes=1))
        self.metrics["valoraciones_rechazadas"] += 1
        try:
            c.accept_quote(rep.u, q["id"], now + timedelta(minutes=2))
            self.incident("APROBACION-RECHAZADA-ACEPTADA", "crítica", "precios", "pc", "Se acepta un presupuesto rechazado")
        except CRMError:
            pass
        return False

    def quote_email_flow(self, rep, d, q, now):
        c = self.crm
        acc_id = c.t["deals"][q["deal_id"]]["account_id"]
        con = next((k for k in c.t["contacts"].values() if k["account_id"] == acc_id and not k.get("suprimido")), None)
        if not con:
            return
        if not con.get("email"):
            con["email"] = f"compras{con['id']}@cliente.es"
            con["_email_desde"] = now  # el arnés recuerda desde cuándo hay canal
        self.safe("pc", c.send_quote_email, rep.u, q["id"], con["id"], now)
        if q["estado"] != "enviado":
            self.incident("ENVIO-EMAIL", "alta", "presupuestos", "pc", "El CRM no envía el presupuesto al email de la ficha", q["estado"])
            return
        env = [m for m in c.outbox if m["tipo"] == "presupuesto" and m["ref"] == q["id"]]
        if not env or env[-1]["email"] != con["email"] or "/aceptar/" not in env[-1]["texto"] or q["numero"] not in env[-1]["html"]:
            self.incident("ENVIO-EMAIL-CONTENIDO", "alta", "presupuestos", "pc", "Email del presupuesto incompleto (destinatario, enlace de aceptación o documento)")
        if c.t["tenants"][self.A["id"]]["implantacion"]["plantilla_presupuesto"]["principal"] not in env[-1]["html"]:
            self.incident("ENVIO-SIN-MARCA", "media", "presupuestos", "pc", "El presupuesto enviado no lleva la imagen corporativa")
        # comportamiento del cliente: responde, acepta en línea, rechaza o no contesta (caduca)
        k = self.r.random()
        dias = self.r.randint(1, 12)
        self.ann.setdefault("quote_flow", []).append((now + timedelta(days=dias), rep, d, q, "acepta" if k < 0.45 else "responde" if k < 0.65 else "rechaza" if k < 0.8 else "silencio"))
        self.pending_close[d["id"]] = -1

    def quote_client_events(self, now):
        c = self.crm
        keep = []
        for when, rep, d, q, que in self.ann.get("quote_flow", []):
            if when > now:
                keep.append((when, rep, d, q, que))
                continue
            if q["estado"] != "enviado":
                self.pending_close.pop(d["id"], None)
                continue
            if que == "acepta":
                self.safe("pc", c.client_accept_quote, q["token_aceptacion"], "Responsable de compras", when)
                if q["estado"] != "aceptado" or c.t["deals"][d["id"]]["stage"] != "ganada":
                    self.incident("ACEPTACION-ONLINE", "alta", "presupuestos", "pc", "La aceptación en línea no cierra la oportunidad")
                if any(c.t["tasks"][t]["estado"] == "pendiente" for t in q.get("seguimientos", [])):
                    self.incident("SEGUIMIENTO-TRAS-ACEPTAR", "media", "presupuestos", "móvil", "Siguen recordatorios de seguimiento tras aceptar")
                self.pending_close.pop(d["id"], None)
            elif que == "responde":
                c.quote_email_reply(q["id"], when, "Necesitamos ajustar el plazo de entrega")
                keep.append((when + timedelta(days=self.r.randint(2, 6)), rep, d, q, "acepta"))
            elif que == "rechaza":
                self.safe("pc", c.reject_quote, rep.u, q["id"], "precio", when)
                self.pending_close.pop(d["id"], None)
            else:
                keep.append((when + timedelta(days=60), rep, d, q, "silencio"))
        self.ann["quote_flow"] = keep

    def check_quotes_followup(self):
        c = self.crm
        cad = c.t["tenants"][self.A["id"]]["implantacion"].get("modo_venta", {}).get("cadencia", [])
        malos = 0
        for q in c.t["quotes"].values():
            if q["tenant_id"] != self.A["id"] or not q.get("enviado"):
                continue
            tks = [c.t["tasks"][t] for t in q.get("seguimientos", [])]
            if len(tks) != len(cad):
                malos += 1
                continue
            rp = next((x for x in self.reps if x.u["id"] == tks[0]["user_id"]), None) if tks else None
            for paso, tk in zip(cad, tks):  # verdad: N días laborables tras el envío
                d_ = q["enviado"].astimezone(MAD).date()
                k = 0
                while k < paso["dia"]:
                    d_ += timedelta(days=1)
                    if laborable(d_) and not (rp and d_ in rp.vac):
                        k += 1
                if tk["vence"] != d_:
                    malos += 1
            if q["estado"] in ("aceptado", "rechazado_cliente", "caducado", "sustituido") and any(t["estado"] == "pendiente" for t in tks):
                self.incident("SEGUIMIENTO-COLGADO", "alta", "presupuestos", "móvil", "Recordatorios de seguimiento activos en un presupuesto cerrado", q["estado"])
            if q["estado"] == "enviado" and L(self.fin, 23) .astimezone(MAD).date() > q["valido_hasta"] + timedelta(days=1):
                self.incident("CADUCIDAD", "alta", "presupuestos", "pc", "Presupuesto vencido que no pasa a caducado")
            if q.get("cadencia_pausada"):
                tras = [m for m in c.outbox if m["tipo"] == "seguimiento_presupuesto" and m["ref"] == q["id"] and m["ts"] > q["cadencia_pausada"]]
                if tras:
                    self.incident("SEGUIMIENTO-TRAS-RESPUESTA", "alta", "presupuestos", "pc", "Se sigue insistiendo por email después de que el cliente responda")
        if malos:
            self.incident("SEGUIMIENTO-CADENCIA", "alta", "presupuestos", "móvil", "Las tareas de seguimiento no siguen la cadencia del modo de venta", f"{malos}")
        self.metrics["presupuestos_enviados"] = sum(1 for q in c.t["quotes"].values() if q.get("enviado"))
        self.metrics["presupuestos_aceptados_online"] = sum(1 for q in c.t["quotes"].values() if q.get("aceptado_por_cliente"))
        self.metrics["presupuestos_caducados"] = sum(1 for q in c.t["quotes"].values() if q["estado"] == "caducado")
        self.metrics["borradores_seguimiento"] = sum(1 for t in c.t["tasks"].values() if t.get("borrador"))

    def do_followups(self, rep, now):
        d_today = now.astimezone(MAD).date()
        keep = []
        for when, deal_id in rep.follow:
            if when <= d_today:
                d = self.crm.t["deals"][deal_id]
                if d["stage"] not in ("ganada", "perdida"):
                    self.mobile_log(rep, self.r.choice(["llamada", "whatsapp"]), now, d["account_id"], deal_id)
            else:
                keep.append((when, deal_id))
        rep.follow = keep

    # --------------------------------------------------------- WhatsApp
    def phrase(self, rep, now, with_close=None):
        r = self.r
        today = now.astimezone(MAD).date()
        if not rep.contacts:
            return None
        con = r.choice(rep.contacts[-30:])
        if rep.tenant is self.A and rep.u["nombre"] == "Comercial Málaga" and self.ann.get("jp") and r.random() < 0.25:
            con = r.choice(self.ann["jp"])
        tipo = r.choice(["llamada", "reunión", "visita"])
        k = r.random()
        if k < 0.15:
            cuando, ctxt = ("hoy", None), "hoy"
        elif k < 0.35:
            cuando, ctxt = ("mañana", None), "mañana"
        elif k < 0.55:
            w = r.choice(WD[:5])
            cuando, ctxt = ("wd", w), f"el {w}"
        else:
            n = r.randint(1, 28)
            cuando, ctxt = ("n", n), f"el {n}"
        k = r.random()
        if k < 0.35:
            h = r.choice([9, 10, 11, 12]); hora, htxt = ("plain", h, 0), f"{h}"
        elif k < 0.5:
            h = r.choice([9, 10, 11]); hora, htxt = ("plain", h, 30), f"{h} y media"
        elif k < 0.65:
            h = r.choice([4, 5, 6]); hora, htxt = ("plain", h, 0), f"{h}"
        elif k < 0.8:
            h = r.choice([4, 5, 6]); hora, htxt = ("tarde", h, 0), f"{h} de la tarde"
        else:
            h = r.choice([16, 17, 18]); hora, htxt = ("plain", h, 30), f"{h}:30"
        exp_dt = datetime.combine(expected_day(today, cuando), expected_time(hora))
        if exp_dt.replace(tzinfo=MAD) < now.astimezone(MAD):
            return None  # el comercial no dicta citas en el pasado
        txt = f"Tengo una {tipo} con {con['nombre']} {ctxt} a las {htxt}"
        exp = {"evento": (exp_dt, con["id"]), "texto": None, "venta": None, "tarea": False}
        if with_close:
            acc = self.crm.t["accounts"][with_close["account_id"]]
            imp = with_close["importe"] or r.choice([1500, 2400, 3600, 4500, 7800])  # el comercial dicta el importe real
            k = r.random()
            if k < 0.5:
                itxt = f"{imp:,.0f}".replace(",", ".")
            elif k < 0.75 and imp % 1000 == 0:
                itxt = f"{imp // 1000:.0f} mil"
            else:
                imp = imp + 0.5
                itxt = f"{imp:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            txt += f", y he cerrado con {acc['nombre']} por {itxt} euros"
            exp["venta"] = (with_close["id"], float(imp))
        if r.random() < 0.3:
            txt += ". Me piden el catálogo"
            exp["tarea"] = True
        exp["texto"] = txt
        return txt, exp

    def close_by_whatsapp(self, rep, d, now):
        self.send_command(rep, now, with_close=d)

    def send_command(self, rep, now, with_close=None):
        c, r = self.crm, self.r
        ph = self.phrase(rep, now, with_close)
        if not ph:
            if with_close:
                self.move(rep, with_close, "ganada", now, self.p_today(rep, now.astimezone(MAD).date()))
            return
        txt, exp = ph
        audio = r.random() < 0.5
        n_ev = len(c.t["events"])
        tenant = c.t["tenants"][rep.u["tenant_id"]]
        kw = {"audio": {"transcripcion": txt}} if audio else {"text": txt}
        t0 = clock.perf_counter()
        try:
            res = c.wa_inbound(tenant["wa_number"], rep.u["movil"], now, **kw)
        except FeatureNotInPlan:
            self.incident("WA-PLAN-SIN-RESPUESTA", "alta", "whatsapp", "móvil",
                          "Un audio en un plan sin audios rompe el flujo: el comercial no recibe respuesta",
                          "El webhook lanza FeatureNotInPlan en lugar de contestar «tu plan no incluye audios, escríbelo».",
                          f"Empresa {tenant['nombre']} (plan {tenant['plan']})")
            if with_close:
                self.move(rep, with_close, "ganada", now, self.p_today(rep, now.astimezone(MAD).date()))
            return
        except Exception as e:
            tb = traceback.extract_tb(e.__traceback__)[-1]
            self.incident(f"EXC-{type(e).__name__}-{tb.name}", "crítica", "estabilidad", "móvil",
                          f"Excepción no controlada {type(e).__name__} en {tb.name}", str(e)[:200], txt)
            return
        finally:
            self.lat["wa_inbound"].append(clock.perf_counter() - t0)
        self.metrics["wa_mensajes"] += 1
        self.metrics["acciones_móvil"] += 1
        if res.get("estado") == "plan_sin_audio":
            self.metrics["wa_audio_rechazado_amable"] += 1
            if with_close:
                self.move(rep, with_close, "ganada", now, self.p_today(rep, now.astimezone(MAD).date()))
            return
        if len(c.t["events"]) != n_ev:
            self.incident("WA-ESCRITURA-SIN-CONFIRMAR", "crítica", "whatsapp", "móvil",
                          "Se escribieron datos en el CRM antes de que el comercial confirmase", "", txt)
        cmd = res.get("cmd")
        if cmd is None:
            return
        self.check_parse(cmd, exp, txt)
        # aclaración de ambigüedad
        if cmd["estado"] == "aclaracion":
            self.metrics["wa_aclaraciones"] += 1
            a = next(a for a in cmd["acciones"] if a.get("candidatos"))
            if a["tipo"] == "evento":
                target = exp["evento"][1]
            elif a.get("candidatos_deal"):
                target = exp["venta"][0]
            else:
                target = exp["venta"] and c.t["deals"][exp["venta"][0]]["account_id"]
            idx = next((i for i, cd in enumerate(a["candidatos"]) if cd["id"] == target), 0)
            res = c.wa_inbound(tenant["wa_number"], rep.u["movil"], now + timedelta(minutes=1), text=str(idx + 1))
            cmd = res.get("cmd") or cmd
        if with_close:
            self.pending_close[with_close["id"]] = cmd["id"]
        self.cmd_expect[cmd["id"]] = exp
        k = r.random()
        if k < 0.85:
            self.confirm(rep, tenant, cmd, now + timedelta(minutes=2))
        elif k < 0.88:
            self.confirm(rep, tenant, cmd, now + timedelta(minutes=2))
            self.confirm(rep, tenant, None, now + timedelta(minutes=2, seconds=5))
        elif k < 0.95:
            self.metrics["wa_abandonadas"] += 1
            self.ann.setdefault("abandonadas", []).append((rep, cmd["id"], now))
        else:
            self.ann.setdefault("tardias", []).append((rep, tenant, cmd, now + timedelta(days=3)))

    def confirm(self, rep, tenant, cmd, when, tardia=False):
        if cmd is not None and getattr(self.crm, "WA_BUTTONS", False) and (tardia or self.r.random() < 0.7):
            res = self.crm.wa_inbound(tenant["wa_number"], rep.u["movil"], when, button=f"confirmar:{cmd['id']}")
            self.metrics["wa_confirmacion_boton"] += 1
        else:
            res = self.crm.wa_inbound(tenant["wa_number"], rep.u["movil"], when, text="Sí")
        got = res.get("cmd")
        if cmd is None:  # doble «Sí» del comercial
            if got is not None:
                self.incident("WA-DOBLE-SI-CONFIRMA-OTRA", "alta", "whatsapp", "móvil",
                              "Un segundo «Sí» confirma otra orden antigua que el comercial había abandonado",
                              "La confirmación no está ligada a un mensaje concreto: confirma la última pendiente.",
                              got["texto"][:120])
            return
        if got is None:
            return
        if got["id"] != cmd["id"]:
            self.incident("WA-CONFIRMA-OTRA", "alta", "whatsapp", "móvil", "El «Sí» confirmó una orden distinta de la última",
                          "", got["texto"][:120])
        if (when - got["creado"]) > timedelta(hours=24):
            self.incident("WA-CONFIRMACION-CADUCADA", "alta", "whatsapp", "móvil",
                          "Se ejecutan órdenes confirmadas días después, con fechas y datos que pueden estar obsoletos",
                          "Debería caducar a las 24 h y pedir repetir o revalidar.", got["texto"][:120])
        for did, cid in list(self.pending_close.items()):
            if cid == got["id"]:
                del self.pending_close[did]
        self.check_exec(got)

    def check_parse(self, cmd, exp, txt):
        ev = next((a for a in cmd["acciones"] if a["tipo"] == "evento"), None)
        exp_dt, exp_con = exp["evento"]
        if ev is None:
            self.incident("WA-EVENTO-NO-DETECTADO", "alta", "ia", "móvil", "No se detecta la cita dictada", "", txt)
        else:
            self.metrics["wa_eventos"] += 1
            if ev["inicio"] != exp_dt:
                key = "WA-HORA-TARDE" if exp_dt.hour != ev["inicio"].hour and ev["inicio"].date() == exp_dt.date() else "WA-FECHA"
                tit = ("Hora mal interpretada (p. ej. «a las 5» o «de la tarde» → 05:00)" if key == "WA-HORA-TARDE"
                       else "Fecha mal interpretada (día de la semana, cambio de mes o de año)")
                self.incident(key, "alta", "ia", "móvil", tit, f"esperado {exp_dt:%d/%m/%Y %H:%M}, obtenido {ev['inicio']:%d/%m/%Y %H:%M}", txt)
                self.metrics["wa_eventos_mal"] += 1
        if exp["venta"]:
            v = next((a for a in cmd["acciones"] if a["tipo"] == "venta"), None)
            if v is None:
                self.incident("WA-VENTA-NO-DETECTADA", "alta", "ia", "móvil",
                              "No se detecta el cierre dictado (importes como «3 mil» o con decimales)", "", txt)
                self.metrics["wa_ventas_mal"] += 1
            elif abs(v["importe"] - exp["venta"][1]) > 0.01:
                self.incident("WA-IMPORTE", "alta", "ia", "móvil", "Importe del cierre mal interpretado",
                              f"esperado {exp['venta'][1]}, obtenido {v['importe']}", txt)
                self.metrics["wa_ventas_mal"] += 1

    def check_exec(self, cmd):
        exp = self.cmd_expect.get(cmd["id"])
        if not exp or not exp["venta"]:
            return
        d = self.crm.t["deals"][exp["venta"][0]]
        if d["stage"] != "ganada":
            self.incident("WA-VENTA-NO-REGISTRADA", "alta", "whatsapp", "móvil",
                          "Venta confirmada por WhatsApp que no queda registrada como ganada", "", exp["texto"])

    # ------------------------------------------------------- eventos año
    def special(self, d):
        c = self.crm
        now = L(d, 9)
        if d == date(Y, 2, 1):  # dos «José Pérez» en Málaga
            rep = self.rep("Málaga")
            self.ann["jp"] = []
            for _ in range(2):
                acc = c.create_account(rep.u, self.new_account_name(rep), rep.territory["id"], now)
                self.ann["jp"].append(c.create_contact(rep.u, acc["id"], "José Pérez", now))
                rep.accounts.append(acc)
            rep.contacts += self.ann["jp"]
        if d == date(Y, 3, 10):  # cliente duplicado entre provincias (mismo CIF)
            a = next(x for x in self.rep("Cádiz").accounts if x.get("cif"))
            rep = self.rep("Sevilla")
            dup = self.safe("pc", c.create_account, rep.u, a["nombre"], rep.territory["id"], now, cif=a["cif"])
            if dup and not dup.get("posible_duplicado"):
                self.incident("GAP-DUPLICADOS", "media", "datos", "ambos",
                              "Se crean clientes duplicados (mismo CIF) sin aviso", "Dos comerciales trabajan el mismo cliente sin saberlo.", a["nombre"])
        if d == date(Y, 6, 10):  # derecho de supresión RGPD
            con = self.rep("Granada").contacts[0]
            if self.has_api("rgpd_erase_contact"):
                original = con["nombre"]
                self._orig_names = {con["id"]: original}
                self.safe("pc", c.rgpd_erase_contact, self.dir, con["id"], now)
                for x in self.reps:
                    x.contacts = [k for k in x.contacts if k["id"] != con["id"]]
                if c.t["contacts"][con["id"]]["nombre"] == original or c.t["contacts"][con["id"]].get("telefono"):
                    self.incident("RGPD-SUPRESION-INCOMPLETA", "alta", "legal", "pc", "La supresión RGPD no elimina los datos personales")
                import re
                pat = re.compile(r"\b" + re.escape(original) + r"\b(?! [A-ZÁÉÍÓÚÑ])")
                for kind in ("ai_commands", "events", "activities", "calls", "handover_reports", "wa_inbox"):
                    if any(pat.search(str(x)) for x in c.t[kind].values() if x.get("tenant_id") == con["tenant_id"]):
                        self.incident("RGPD-RESTOS", "crítica", "legal", "pc", f"Tras la supresión queda el nombre en {kind}")
            else:
                self.incident("GAP-RGPD-SUPRESION", "alta", "legal", "pc",
                              "No existe el derecho de supresión (RGPD) para contactos",
                              "Un cliente pide que se borren sus datos y no hay forma de hacerlo dejando el histórico anonimizado.")
        if d == date(Y, 6, 30):  # baja del comercial de Huelva
            rep = self.rep("Huelva")
            sig = inspect.signature(c.deactivate_user).parameters
            if "plan" in sig:  # reparto entre los vecinos (Sevilla y Cádiz) equilibrando carga
                vecinos = [self.rep("Sevilla").u["id"], self.rep("Cádiz").u["id"]]
                prev = c.preview_reassignment(self.dir, rep.u["id"], {"modo": "repartir", "destinos": vecinos}, now)
                self.safe("pc", c.deactivate_user, self.dir, rep.u["id"], now, plan={"modo": "repartir", "destinos": vecinos})
                self.check_split(rep, prev, vecinos)
                self.check_handover(rep.u["id"], prev, now)
                self.check_manual_preview(now)
            elif "reasignar_a" in sig:
                self.safe("pc", c.deactivate_user, self.dir, rep.u["id"], now, reasignar_a=self.dir["id"])
            else:
                self.safe("pc", c.deactivate_user, self.dir, rep.u["id"], now)
            self.ann["baja_huelva"] = (rep, now)
        if d == date(Y, 7, 15):  # alta del nuevo comercial de Huelva con el mismo móvil de empresa
            old, _ = self.ann["baja_huelva"]
            u = c.add_user(self.A["id"], "Comercial Huelva", "comercial", now, movil=old.u["movil"],
                           territory_ids={self.terr["Huelva"]["id"]}, manager_id=self.dir["id"])
            if self.has_api("set_user_prefs"):
                c.set_user_prefs(u, canales_alarma=("push", "whatsapp"))
            if self.has_api("reassign_territory"):
                c.reassign_territory(self.dir, self.terr["Huelva"]["id"], u["id"], now)
                ajenas = [a for a in c.t["accounts"].values() if a["territory_id"] == self.terr["Huelva"]["id"] and a["owner_id"] != u["id"]]
                if ajenas:
                    self.incident("REASIGNA-TERRITORIO", "alta", "equipo", "pc", "El nuevo comercial no recibe toda la cartera de su provincia", f"{len(ajenas)}")
            elif "reasignar_a" in inspect.signature(c.deactivate_user).parameters and self.has_api("reassign_portfolio"):
                c.reassign_portfolio(self.dir, self.dir["id"], u["id"], now)
            rep = Rep(u, self.A, self.terr["Huelva"], self.perfil(self.r), {})
            self.params(rep)
            rep.accounts = list(old.accounts)
            rep.contacts = list(old.contacts)
            rep.deals = [x for x in old.deals if x["stage"] not in ("ganada", "perdida")]
            for x in rep.deals:
                if x["owner_id"] != u["id"] and not self.has_api("reassign_portfolio"):
                    pass
            c.link_dna(self.dir, u["id"], rep.perfil, now)
            self.reps.append(rep)
            self.ann["alta_huelva"] = (rep, d)
            # probar que el móvil antiguo no escribía entre la baja y el alta
        if d == date(Y, 7, 5):
            old, _ = self.ann["baja_huelva"]
            n_cmd = len(c.t["ai_commands"])
            res = c.wa_inbound(self.A["wa_number"], old.u["movil"], now, text="Tengo una llamada con Ana García mañana a las 10")
            if len(c.t["ai_commands"]) != n_cmd or res.get("estado") in ("pendiente", "aclaracion", "confirmado"):
                self.incident("SEG-MOVIL-BAJA", "crítica", "seguridad", "móvil",
                              "Un móvil dado de baja sigue pudiendo escribir en el CRM")
        if d == date(Y, 7, 22):  # tareas y oportunidades huérfanas tras la baja
            old, _ = self.ann["baja_huelva"]
            tasks = [t for t in c.t["tasks"].values() if t["user_id"] == old.u["id"] and t["estado"] == "pendiente"]
            deals = [x for x in c.t["deals"].values() if x["owner_id"] == old.u["id"] and x["stage"] not in ("ganada", "perdida")]
            evs = [e for e in c.t["events"].values() if e["user_id"] == old.u["id"] and e["inicio"] > now]
            if tasks or deals or evs:
                self.incident("GAP-BAJA-HUERFANOS", "alta", "equipo", "pc",
                              "Al dar de baja a un comercial, sus oportunidades, tareas y citas quedan huérfanas",
                              f"{len(deals)} oportunidades, {len(tasks)} tareas y {len(evs)} citas siguen a nombre del comercial dado de baja tres semanas después.")
        if d == date(Y, 9, 15):  # actualización del perfil DNA
            rep = self.rep("Córdoba")
            rep.perfil["macrodominios"]["prospeccion"] = 95
            c.link_dna(self.dir, rep.u["id"], rep.perfil, now)
            self.params(rep)
            if abs(rep.u["expectativas"]["contactos_semana"] - rep.exp["contactos_semana"]) > 0.01:
                self.incident("DNA-RECALCULO", "media", "twin", "pc", "Las expectativas del Twin no se recalculan al actualizar el perfil DNA")
        if d == date(Y, 10, 1):
            c.set_plan(self.B["id"], "basico")
        if self.has_api("hiring_profile") and d in (date(Y, 7, 5), date(Y, 9, 1)):
            self.check_hiring(d, now)
        if self.has_api("leadership_avatar") and d == date(Y, 9, 6):
            self.check_avatar(now)
        if self.has_api("open_hiring_process") and d == date(Y, 7, 6):
            self.check_selection_start(now)
        if self.has_api("open_hiring_process") and d == date(Y, 7, 12):
            self.check_selection_decision(now)
        if self.has_api("open_hiring_process") and d == date(Y, 9, 1):
            pr = self.ann["proceso"]
            vivos = [r for r, c in pr["candidatos"].items() if c["estado"] not in ("suprimido",) and r != pr["decision"]["ref"]
                     and not c["estado"].startswith("excluido")]
            if vivos:
                self.incident("SELECCION-RETENCION", "alta", "legal", "pc", "Datos de candidatos no seleccionados conservados más de lo debido", f"{len(vivos)}")
        if d.day == 1 or d == date(Y, 1, 4):  # OKR trimestrales
            if d.month in (1, 4, 7, 10) and (d.day == 4 if d.month == 1 else d.day == 1):
                self.create_okrs(d)

    def check_split(self, rep, prev, vecinos):
        c = self.crm
        vistos = defaultdict(set)
        for k, g in prev["grupos"].items():
            for d in g["deals"]:
                vistos[d["account_id"]].add(k)
            if g["account"] is not None and g["account"]["id"] != k:
                vistos[g["account"]["id"]].add(("mal", k))
        if any(len(v) > 1 or (k not in v) for k, v in vistos.items()):
            self.incident("REASIGNA-CLIENTE-PARTIDO", "alta", "equipo", "pc", "La reasignación no agrupa cada cliente con todas sus oportunidades")
        por_cuenta = defaultdict(set)
        for d in c.t["deals"].values():
            if d.get("heredado_de") == rep.u["id"] and d["stage"] not in ("ganada", "perdida"):
                por_cuenta[d["account_id"]].add(d["owner_id"])
        if any(len(v) > 1 for v in por_cuenta.values()):
            self.incident("REASIGNA-CLIENTE-PARTIDO", "alta", "equipo", "pc", "Un mismo cliente queda repartido entre varios comerciales")
        if any(o not in vecinos for v in por_cuenta.values() for o in v):
            self.incident("REASIGNA-DESTINO", "alta", "equipo", "pc", "Se reasigna a alguien fuera del reparto elegido")
        carga = {u: sum(d["importe"] for d in c.t["deals"].values() if d["owner_id"] == u and d["stage"] not in ("ganada", "perdida")) for u in vecinos}
        mayor = max((sum(d["importe"] for d in g["deals"]) for g in prev["grupos"].values()), default=0)
        if max(carga.values()) - min(carga.values()) > mayor + 1:
            self.incident("REASIGNA-DESEQUILIBRIO", "media", "equipo", "pc", "El reparto deja la carga desequilibrada", str(carga))
        self.metrics["reparto_clientes"] = len(prev["destino"])

    def check_handover(self, from_id, prev, now):
        c = self.crm
        if not self.has_api("handover_report"):
            self.incident("GAP-INFORME-TRASPASO", "media", "equipo", "pc", "Al reasignar no hay informe por cliente ni hoja de ruta")
            return
        reps_ = [r for r in c.t["handover_reports"].values() if r["de"] == from_id and r["ts"] == now]
        con_cuenta = [k for k, g in prev["grupos"].items() if g["account"] is not None]
        if len(reps_) != len(con_cuenta):
            self.incident("TRASPASO-INFORMES", "alta", "equipo", "pc", "Falta el informe de traspaso de algún cliente", f"{len(reps_)}/{len(con_cuenta)}")
        alertas_previas = {a["indicador"] for a in c.t["twin_alerts"].values() if a["user_id"] == from_id and now - a["creado"] <= timedelta(days=90)}
        destinatarios = {r["para"] for r in reps_}
        for uid in destinatarios:
            avisos = [m for m in c.outbox + c.deferred if m["tipo"] == "traspaso" and m["user_id"] == uid and m["ts"] >= now
                      and isinstance(m.get("ref"), list)]
            if not avisos:
                self.incident("TRASPASO-AVISO", "alta", "equipo", "móvil", "El nuevo responsable no recibe la alerta de reasignación")
        sin_seguimiento = 0
        for r in reps_:
            rm = r["roadmap"]
            if not rm or rm != sorted(rm, key=lambda x: (x["prioridad"], x["fecha"])):
                self.incident("TRASPASO-ROADMAP", "alta", "equipo", "pc", "Hoja de ruta vacía o desordenada")
            fechas = [a["fecha"] for a in r["historial"]["ultimas_actividades"]]
            if fechas != sorted(fechas, reverse=True) or len(fechas) > 5:
                self.incident("TRASPASO-HISTORIAL", "media", "equipo", "pc", "Historial resumido mal ordenado o demasiado largo")
            if {x["indicador"] for x in r["riesgos"]} != alertas_previas:
                self.incident("TRASPASO-TWIN", "alta", "twin", "pc", "Los riesgos del traspaso no reflejan el Twin del comercial anterior")
            for d in [c.t["deals"][o["id"]] for o in r["historial"]["oportunidades_abiertas"]]:
                ult = max((a["ts"] for a in c.act_by_deal[d["id"]] if a["tipo"] in model.CONTACT_TYPES), default=None)
                if d["stage"] in ("propuesta", "negociacion") and (ult is None or now - ult > timedelta(days=5)):
                    sin_seguimiento += 1
                    if not any("seguimiento" in x["accion"] for x in rm):
                        self.incident("TRASPASO-SEGUIMIENTO", "alta", "equipo", "pc", "La hoja de ruta no prioriza propuestas sin seguimiento")
            acciones = [x["accion"] for x in rm]
            if len(acciones) != len(set(acciones)):
                self.incident("TRASPASO-DUPLICADOS", "media", "equipo", "pc", "La hoja de ruta repite acciones")
            texto = str(r).lower()
            if any(k["nombre"].lower() in texto for k in c.t["contacts"].values() if k.get("suprimido") and k["nombre"] != "[suprimido]"):
                self.incident("TRASPASO-RGPD", "crítica", "legal", "pc", "El informe incluye datos de un contacto suprimido")
            otro = next(x for x in self.reps if x.tenant is self.A and x.u["activo"] and x.u["id"] != r["para"])
            try:
                c.get_handover_report(otro.u, r["id"])
                self.incident("TRASPASO-PRIVACIDAD", "alta", "seguridad", "pc", "Otro comercial puede leer el informe de traspaso")
            except PermissionDenied:
                pass
        self.metrics["informes_traspaso"] = self.metrics.get("informes_traspaso", 0) + len(reps_)
        self.metrics["traspaso_propuestas_a_rescatar"] = self.metrics.get("traspaso_propuestas_a_rescatar", 0) + sin_seguimiento
        self.ann.setdefault("ejemplo_traspaso", reps_[:1])

    def check_manual_preview(self, now):
        c = self.crm
        m = self.rep("Málaga")
        accs = [a for a in c.t["accounts"].values() if a["owner_id"] == m.u["id"]][:3]
        plan = {"modo": "manual", "asignaciones": {accs[0]["id"]: self.rep("Granada").u["id"]}, "por_defecto": self.dir["id"]}
        prev = c.preview_reassignment(self.dir, m.u["id"], plan, now)
        if prev["destino"].get(accs[0]["id"]) != self.rep("Granada").u["id"] or any(
                v != self.dir["id"] for k, v in prev["destino"].items() if k != accs[0]["id"]):
            self.incident("REASIGNA-MANUAL", "alta", "equipo", "pc", "El reparto manual no respeta lo elegido")
        if any(d["owner_id"] != m.u["id"] for d in c.t["deals"].values() if d["account_id"] == accs[0]["id"]):
            self.incident("REASIGNA-PREVIEW-APLICA", "crítica", "equipo", "pc", "La vista previa modifica datos sin confirmar")
        try:
            c.preview_reassignment(m.u, self.rep("Granada").u["id"], {"modo": "a_usuario", "destino": m.u["id"]}, now)
            self.incident("REASIGNA-PERMISOS", "crítica", "seguridad", "pc", "Un comercial puede reasignar carteras")
        except PermissionDenied:
            pass

    def check_hiring(self, d, now):
        c = self.crm
        try:
            c.hiring_profile(self.rep("Sevilla").u, now)
            self.incident("PERFIL-PERMISOS", "alta", "seguridad", "pc", "Un comercial puede generar perfiles de incorporación")
        except PermissionDenied:
            pass
        if d == date(Y, 7, 5):
            p = self.safe("pc", c.hiring_profile, self.dir, now)
            activos = [x for x in self.reps if x.tenant is self.A and x.u["activo"] and c.dna_of(x.u["id"])]
            medias = {k: statistics.mean(c.dna_of(x.u["id"])["datos"]["macrodominios"][k] for x in activos)
                      for k in ("prospeccion", "relacion", "seguimiento", "resultados")}
            debil = min(medias, key=medias.get)
            self.ann["perfil_A"] = p
            if p["territorio"] != "Huelva":
                self.incident("PERFIL-TERRITORIO", "alta", "perfil", "pc", "El perfil propuesto no detecta la provincia sin cobertura", "", str(p["territorio"]))
            if p["macrodominios_objetivo"][debil] < 80:
                self.incident("PERFIL-CARENCIA", "alta", "perfil", "pc", "El perfil propuesto no cubre el macrodominio más débil del equipo", debil)
        else:
            p = self.safe("pc", c.hiring_profile, self.respB, now)
            self.ann["perfil_B"] = p
            if p["rol_equipo"] != "closer":
                self.incident("PERFIL-ROL", "alta", "perfil", "pc", "El perfil no detecta el cuello de botella del equipo (closer saturado)", "", str(p["rol_equipo"]))
        texto = " ".join(str(v) for k, v in p.items() if k != "criterios_excluidos").lower()
        if any(a in texto for a in model.ATRIBUTOS_PROHIBIDOS):
            self.incident("PERFIL-DISCRIMINACION", "crítica", "legal", "pc", "El perfil usa atributos protegidos")
        if not p["evidencias"] or not p["revision_humana"]:
            self.incident("PERFIL-SIN-JUSTIFICAR", "alta", "legal", "pc", "Perfil sin evidencias o sin revisión humana (AI Act)")

    def check_selection_start(self, now):
        """Proceso para cubrir Huelva: perfil desde el activo de venta → candidatos con informe DNA del test."""
        c, r = self.crm, self.r
        perfil = self.ann["perfil_A"]
        pr = c.open_hiring_process(self.dir, perfil, "Comercial Huelva", now)
        self.ann["proceso"] = pr
        dims = ("prospeccion", "relacion", "seguimiento", "resultados")
        cands = []
        for i in range(8):
            md = {d: r.randint(40, 95) for d in dims}
            cands.append((f"C{i}", md, i != 7))  # C7 sin consentimiento
        md_gemelo = dict(cands[0][1])  # gemelos: mismo DNA, distintos atributos protegidos
        for ref, md, ok in cands:
            c.add_candidate(self.dir, pr["id"], ref, {"macrodominios": md, "motivacion": ["autonomía"]}, ok, now,
                            edad=r.randint(22, 60), sexo=r.choice(["H", "M"]), nacionalidad="ES")
        c.add_candidate(self.dir, pr["id"], "C8", {"macrodominios": md_gemelo, "motivacion": ["autonomía"]}, True, now,
                        edad=58, sexo="M", nacionalidad="MA")
        rep_ = c.candidate_report(self.dir, pr["id"])
        if rep_["ranking_final"]:
            self.incident("SELECCION-SIN-ENTREVISTA", "crítica", "legal", "pc", "Hay ranking final antes de la entrevista humana")
        if any(f["ref"] == "C7" for f in rep_["preseleccion"]):
            self.incident("SELECCION-CONSENTIMIENTO", "crítica", "legal", "pc", "Se procesa un candidato sin consentimiento")
        fit = {f["ref"]: f["encaje_dna"] for f in rep_["preseleccion"]}
        if fit.get("C0") != fit.get("C8"):
            self.incident("SELECCION-SESGO", "crítica", "legal", "pc", "Candidatos con el mismo DNA puntúan distinto según atributos protegidos")
        obj = perfil["macrodominios_objetivo"]
        truth = {ref: 100 - statistics.mean(max(0, obj[d] - md[d]) for d in dims) for ref, md, ok in cands if ok}
        mejor = max(truth, key=truth.get)
        if rep_["preseleccion"][0]["encaje_dna"] != round(truth[mejor], 1):
            self.incident("SELECCION-ENCAJE", "alta", "perfil", "pc", "El encaje DNA no coincide con el cálculo independiente")
        if any(k in str(pr["candidatos"]) for k in ("edad", "sexo", "nacionalidad")):
            self.incident("SELECCION-MINIMIZACION", "alta", "legal", "pc", "Se guardan atributos protegidos de candidatos")
        self.ann["preseleccion"] = [f["ref"] for f in rep_["preseleccion"][:4]]

    def check_selection_decision(self, now):
        c = self.crm
        pr = self.ann["proceso"]
        for i, ref in enumerate(self.ann["preseleccion"]):
            c.record_interview(self.dir, pr["id"], ref, [6, 9, 7, 5][i], "Entrevista presencial", now)
        rk = c.candidate_report(self.dir, pr["id"])["ranking_final"]
        if {f["ref"] for f in rk} != set(self.ann["preseleccion"]):
            self.incident("SELECCION-RANKING", "alta", "perfil", "pc", "El ranking final no corresponde a los entrevistados")
        try:
            c.record_hiring_decision(self.dir, pr["id"], rk[0]["ref"], "ok", now)
            self.incident("SELECCION-SIN-JUSTIFICAR", "alta", "legal", "pc", "Se registra una decisión sin justificación")
        except CRMError:
            pass
        elegido = rk[1]["ref"]  # la persona puede apartarse del ranking, justificándolo
        c.record_hiring_decision(self.dir, pr["id"], elegido, "Mejor conocimiento del mercado onubense y referencias contrastadas", now)
        if pr["decision"]["ref"] != elegido or pr["decision"]["posicion_en_ranking"] != 2:
            self.incident("SELECCION-DECISION", "alta", "perfil", "pc", "No se respeta o no se registra la decisión humana")
        self.metrics["candidatos_evaluados"] = len(pr["candidatos"])

    def check_avatar(self, now):
        c = self.crm
        oriental = ["Almería", "Granada", "Jaén", "Málaga"]
        for nivel, terr in (("jefe_equipo", None), ("jefe_zona", oriental), ("director_regional", None), ("director_comercial", None)):
            av = self.safe("pc", c.leadership_avatar, self.dir, nivel, terr, now)
            if not av:
                continue
            bajo = [x for x in self.reps if x.tenant is self.A and x.u["activo"] and (terr is None or x.territory["nombre"] in terr)]
            if set(av["personas_analizadas"]) != {x.u["id"] for x in bajo}:
                self.incident("AVATAR-PARAGUAS", "alta", "perfil", "pc", "El avatar de mando no analiza exactamente a las personas bajo su paraguas", nivel)
            medias = {k: statistics.mean(c.dna_of(x.u["id"])["datos"]["macrodominios"][k] for x in bajo) for k in ("prospeccion", "relacion", "seguimiento", "resultados")}
            if av["macrodominios_objetivo"][min(medias, key=medias.get)] < 80:
                self.incident("AVATAR-COMPLEMENTO", "alta", "perfil", "pc", "El avatar no complementa la carencia principal del equipo", nivel)
            mot = Counter(m for x in bajo for m in c.dna_of(x.u["id"])["datos"]["motivacion"]).most_common(1)[0][0]
            if not av["estilo_de_liderazgo"]:
                self.incident("AVATAR-ESTILO", "media", "perfil", "pc", "El avatar no propone estilo de liderazgo")
            texto = " ".join(str(v) for k, v in av.items() if k != "criterios_excluidos").lower()
            if any(a in texto for a in model.ATRIBUTOS_PROHIBIDOS) or not av["revision_humana"]:
                self.incident("AVATAR-LEGAL", "crítica", "legal", "pc", "El avatar usa atributos protegidos o no exige revisión humana")
            self.ann.setdefault("avatares", []).append(av)
        niveles = {tuple(sorted(a["competencias_mando"].items())) for a in self.ann.get("avatares", [])}
        if len(niveles) < 3:
            self.incident("AVATAR-NIVELES", "media", "perfil", "pc", "El avatar no diferencia el nivel del puesto")
        for actor in (self.rep("Sevilla").u, next(x for x in self.reps if x.tenant is self.B).u):
            try:
                c.leadership_avatar(actor, "jefe_equipo", None, now)
                self.incident("AVATAR-PERMISOS", "crítica", "seguridad", "pc", "Un comercial puede generar avatares de mando")
            except PermissionDenied:
                pass
        avB = c.leadership_avatar(self.respB, "jefe_equipo", None, now)
        if set(avB["personas_analizadas"]) - c._team(self.respB):
            self.incident("AVATAR-FUGA", "crítica", "seguridad", "pc", "Un responsable analiza perfiles fuera de su equipo")

    def create_okrs(self, d):
        c = self.crm
        ini = d.replace(day=1)
        fin = (date(d.year, d.month + 3, 1) - timedelta(days=1)) if d.month < 10 else date(d.year, 12, 31)
        o = c.create_objective(self.dir, "empresa", f"Crecer en Andalucía T{(d.month - 1) // 3 + 1}", ini, fin)
        self.ann.setdefault("krs", []).append(c.add_kr(self.dir, o["id"], "Ventas", "ventas_importe", 240000, auto=True))
        self.ann["krs"].append(c.add_kr(self.dir, o["id"], "Clientes nuevos", "clientes_nuevos", 120, auto=True))
        self.ann["krs"].append(c.add_kr(self.dir, o["id"], "Conversión", "conversion_propuestas", 0.3, auto=True))
        for rep in self.reps:
            if rep.tenant is self.A and rep.u["activo"]:
                oi = c.create_objective(self.dir, "individual", "Objetivo individual", ini, fin, owner_id=rep.u["id"], parent_id=o["id"])
                self.ann["krs"].append(c.add_kr(self.dir, oi["id"], "Clientes nuevos", "clientes_nuevos", 25, auto=True))
        # empresa B: OKR de equipo y probar a crear individual tras la bajada de plan
        if d.month == 10:
            try:
                c.create_objective(self.respB, "individual", "Individual", ini, fin, owner_id=self.respB["id"])
            except FeatureNotInPlan:
                self.metrics["okr_individual_bloqueado_plan"] += 1

    def inject_conflict(self, rep, d):
        """La directora cierra como perdida una oportunidad que el comercial movió sin cobertura."""
        ops = [o for o in self.ann["offline_hoy"].get(rep.u["id"], []) if o["op"] == "etapa"]
        if ops and self.r.random() < 0.5:
            o = self.r.choice(ops)
            dl = self.crm.t["deals"][o["deal_id"]]
            if model.STAGE_TYPE[dl["stage"]] == "abierta":
                destino = "cualificado" if dl["stage"] != "cualificado" else "reunion"
                self.crm.move_deal(self.dir, dl["id"], destino, L(d, 19, 30))
                self.ann.setdefault("conflictos_inyectados", set()).add((rep.u["id"], dl["id"], d, destino))

    def sync(self, rep, d):
        ops = self.ann["offline_hoy"].pop(rep.u["id"], [])
        if not ops:
            return
        n_act = sum(1 for o in ops if o["op"] == "actividad")
        antes = sum(1 for a in self.crm.act_by_user[rep.u["id"]] if a["origen"] == "movil_offline")
        res = self.safe("móvil", self.crm.sync_offline, rep.u, ops, L(d, 20))
        if res is None:
            return
        self.metrics["offline_sincronizaciones"] += 1
        desp = [a for a in self.crm.act_by_user[rep.u["id"]] if a["origen"] == "movil_offline"]
        nuevas = [a for a in desp if a["tipo"] != "cambio_etapa"][-n_act:] if n_act else []
        if len([a for a in desp if a["tipo"] != "cambio_etapa"]) - len([a for a in desp[:antes] if a["tipo"] != "cambio_etapa"]) != n_act:
            self.incident("OFFLINE-PERDIDAS", "crítica", "móvil", "móvil", "Acciones hechas sin cobertura que se pierden al sincronizar")
        if any(a["ts"] >= L(d, 20) for a in nuevas):
            self.incident("OFFLINE-HORA", "alta", "móvil", "móvil", "Las acciones sin cobertura se registran con la hora de sincronización, no con la real")
        iny = {(dl, dest) for (u, dl, dd, dest) in self.ann.get("conflictos_inyectados", set()) if u == rep.u["id"] and dd == d}
        esperados = {dl for dl, _ in iny}
        detectados = {c["deal_id"] for c in res["conflictos"]}
        if esperados - detectados:
            self.incident("OFFLINE-SOBRESCRIBE", "crítica", "móvil", "móvil", "La sincronización sobrescribe cambios hechos por otra persona")
        for dl, dest in iny:
            if self.crm.t["deals"][dl]["stage"] != dest:
                self.incident("OFFLINE-SOBRESCRIBE", "crítica", "móvil", "móvil", "La sincronización sobrescribe cambios hechos por otra persona")
        self.metrics["offline_conflictos"] += len(detectados)

    def hourly(self, now):
        c = self.crm
        if self.has_api("client_accept_quote"):
            self.quote_client_events(now)
        keep = []
        for when, rep, acc in self.ann.get("lead_contact", []):
            if when <= now:
                if rep.u["activo"]:
                    self.safe("móvil", c.log_activity, rep.u, "llamada", when, account_id=acc["id"], origen="movil")
            else:
                keep.append((when, rep, acc))
        self.ann["lead_contact"] = keep
        if self.has_api("run_automations"):
            self.safe("pc", c.run_automations, now)
        if self.has_api("run_sequences"):
            keep = []
            for when, cid, tipo in self.ann.get("seq_eventos", []):
                if when <= now:
                    c.email_inbound(cid, when, tipo)
                    self.ann.setdefault("seq_cortes", {})[cid] = when
                else:
                    keep.append((when, cid, tipo))
            self.ann["seq_eventos"] = keep
            self.safe("pc", c.run_sequences, now)

    def web_leads(self, d, h):
        """Leads que entran por el formulario web (también fines de semana y en vacaciones)."""
        c, r = self.crm, self.r
        if r.random() > 0.35:
            return
        prov = r.choice(PROVINCIAS)
        now = L(d, h, 7)
        res = self.safe("pc", c.web_lead, self.A["id"], f"Lead Web {r.choice(SUF)} {r.choice(SUF)}", prov,
                        self.new_contact_name(self.reps[0]), f"+3468{r.randint(1000000, 9999999)}", now)
        if not res:
            return
        self.metrics["leads_web"] += 1
        owner = c.t["users"][res["owner_id"]]
        presentes = [x for x in self.reps if x.tenant is self.A and x.u["activo"] and x.territory["nombre"] == prov
                     and d not in x.vac]
        if presentes and owner["id"] != presentes[0].u["id"]:
            self.incident("LEAD-ASIGNACION", "alta", "leads", "pc", "Lead web asignado a quien no corresponde", "", f"{prov} → {owner['nombre']}")
        if not presentes and owner["rol"] == "comercial":
            self.incident("LEAD-A-AUSENTE", "alta", "leads", "pc", "Lead web asignado a un comercial ausente o dado de baja", "", f"{prov} → {owner['nombre']}")
        if not any(m["user_id"] == owner["id"] and m["tipo"] == "lead" and m["ts"] == now for m in c.outbox):
            self.incident("LEAD-SIN-AVISO", "media", "leads", "móvil", "Lead web sin aviso al responsable")
        # el comercial que lo recibe lo incorpora a su cartera
        rep_ = next((x for x in self.reps if x.u["id"] == owner["id"]), None)
        if rep_:
            rep_.accounts.append(res["account"])
            rep_.contacts.append(res["contact"])
            rep_.deals.append(res["deal"])
            if laborable(d) and d not in rep_.vac and self.r.random() < 0.8:
                delay = timedelta(minutes=self.r.randint(20, 100))
            else:
                delay = timedelta(hours=self.r.randint(3, 40))
            self.ann.setdefault("lead_contact", []).append((now + delay, rep_, res["account"]))
            if self.has_api("enroll") and rep_.tenant is self.A:
                con = res["contact"]
                self.safe("pc", c.update_contact, rep_.u, con["id"], email=f"lead{con['id']}@ejemplo.es", whatsapp_optin=self.r.random() < 0.5)
                enr = self.safe("pc", c.enroll, rep_.u, con["id"], self.seq["id"], now)
                if enr:
                    k = self.r.random()
                    if k < 0.2:
                        self.ann.setdefault("seq_eventos", []).append((now + timedelta(days=self.r.randint(1, 6), hours=3), con["id"], "respuesta"))
                    elif k < 0.25:
                        self.ann.setdefault("seq_eventos", []).append((now + timedelta(days=self.r.randint(1, 6), hours=5), con["id"], "baja"))
            self.ann.setdefault("leads", []).append((res["deal"], now, now + delay))

    def premium_probes(self, d):
        c, r, now = self.crm, self.r, L(d, 11, 3)
        reps_a = [x for x in self.reps if x.tenant is self.A and x.u["activo"] and getattr(x, "booking", None)]
        # reservas de clientes externos
        for rep in r.sample(reps_a, min(3, len(reps_a))):
            slots = c.booking_slots(rep.booking, now)
            malos = [sl for sl in slots if not self.slot_ok(rep, sl, now)]
            if malos:
                self.incident("RESERVA-HUECO-INVALIDO", "alta", "agenda", "pc", "La página de reservas ofrece huecos no válidos",
                              "fuera de horario, festivo, ausencia, sin margen o solapado", str(malos[0].astimezone(MAD)))
            if not slots:
                continue
            sl = r.choice(slots)
            con = r.choice(rep.contacts) if rep.contacts and r.random() < 0.5 else None
            cli = {"nombre": "Cliente Web", "email": f"cli{r.randint(1, 99999)}@ejemplo.es", "contact_id": con["id"] if con and not con.get("suprimido") else None}
            ev = self.safe("pc", c.book_slot, rep.booking, sl, cli, now)
            if ev:
                self.metrics["reservas"] += 1
                self.ann.setdefault("reservas", []).append(ev)
                try:
                    c.book_slot(rep.booking, sl, dict(cli, email="otro@ejemplo.es"), now)
                    self.incident("RESERVA-DOBLE", "crítica", "agenda", "pc", "Se puede reservar dos veces el mismo hueco")
                except CRMError:
                    pass
            sabado = datetime.combine(d + timedelta(days=(5 - d.weekday()) % 7 or 7), time(10)).replace(tzinfo=MAD).astimezone(UTC)
            try:
                c.book_slot(rep.booking, sabado, cli, now)
                self.incident("RESERVA-FUERA", "alta", "agenda", "pc", "Se puede reservar en fin de semana o fuera del horario")
            except CRMError:
                pass
        # privacidad de la agenda del equipo
        if len(reps_a) >= 2:
            x, y = r.sample(reps_a, 2)
            fb = c.free_busy(x.u, y.u["id"], now, now + timedelta(days=7))
            if any(e["titulo"] != "Ocupado" or e.get("video") for e in fb):
                self.incident("AGENDA-PRIVACIDAD", "alta", "seguridad", "ambos", "Un compañero ve el detalle de la agenda de otro")
            try:
                c.free_busy(next(z for z in self.reps if z.tenant is self.B).u, y.u["id"], now, now + timedelta(days=7))
                self.incident("AGENDA-MULTIEMPRESA", "crítica", "seguridad", "ambos", "Se ve la agenda de otra empresa")
            except PermissionDenied:
                pass
            # reprogramación de una cita propia futura
            futuras = [e for e in c.t["events"].values() if e["user_id"] == y.u["id"] and e["inicio"] > now + timedelta(days=1)
                       and e.get("estado") == "programada" and not e.get("serie_id")]
            if futuras and r.random() < 0.5:
                e = r.choice(futuras)
                nuevo = (e["inicio"] + timedelta(days=1)).astimezone(MAD).replace(tzinfo=None)
                c.reschedule_event(y.u, e["id"], nuevo, now)
                self.ann.setdefault("reprogramadas", []).append((e, now))
        if reps_a and d.weekday() == 2:
            self.button_probe(r.choice(reps_a), L(d, 18, 40))
        if self.has_api("client_report") and reps_a:
            x = r.choice(reps_a)
            mias = [a for a in x.accounts if c.can_view_account(x.u, a)]
            if mias:
                inf = c.client_report(x.u, r.choice(mias)["id"], now)
                if not inf["roadmap"] or inf["roadmap"] != sorted(inf["roadmap"], key=lambda z: (z["prioridad"], z["fecha"])):
                    self.incident("INFORME-CLIENTE", "alta", "ia", "ambos", "Informe cliente sin hoja de ruta válida")
                self.metrics["informes_cliente"] += 1
            ajena = next((a for y in reps_a if y is not x for a in y.accounts if not c.can_view_account(x.u, a)), None)
            if ajena:
                try:
                    c.client_report(x.u, ajena["id"], now)
                    self.incident("INFORME-CLIENTE-PERMISOS", "crítica", "seguridad", "ambos", "Informe de un cliente ajeno")
                except PermissionDenied:
                    pass
        if self.has_api("inherited_accounts") and d in (date(Y, 7, 1), date(Y, 7, 16)):
            for x in reps_a:
                esperado = {rp["account_id"] for rp in c.t["handover_reports"].values() if rp["para"] == x.u["id"]
                            and c.t["accounts"][rp["account_id"]]["owner_id"] == x.u["id"]}
                if {i["informe_id"] and c.t["handover_reports"][i["informe_id"]]["account_id"] for i in c.inherited_accounts(x.u)} != esperado:
                    self.incident("HEREDADOS-PESTAÑA", "alta", "equipo", "ambos", "La pestaña de clientes heredados no es correcta", f"{x.u['nombre']} {d}")
        # asistente de IA
        if self.has_api("ask") and reps_a:
            rep = r.choice(reps_a)
            prov = rep.territory["nombre"]
            q = c.ask(self.dir, f"¿Cuánto ha vendido {prov} este trimestre?", now)
            if abs(q["valor"] - self.truth_sales(prov, d, "trimestre")) > 0.01:
                self.incident("IA-CIFRAS", "alta", "ia", "ambos", "El asistente da cifras de ventas erróneas", f"{q['valor']} vs {self.truth_sales(prov, d, 'trimestre')}")
            q = c.ask(rep.u, "¿Cuánto he vendido este mes?", now)
            if abs(q["valor"] - self.truth_sales(prov, d, "mes", owner=rep.u["id"])) > 0.01:
                self.incident("IA-CIFRAS-PROPIAS", "alta", "ia", "móvil", "El asistente da mal las ventas propias del comercial")
            otro = r.choice([p for p in PROVINCIAS if p != prov])
            q = c.ask(rep.u, f"¿Cuánto ha vendido {otro} este año?", now)
            if not q.get("denegado"):
                self.incident("IA-PERMISOS", "crítica", "seguridad", "móvil", "El asistente revela datos de otra provincia a un comercial")
            q = c.ask(rep.u, "¿Cuál es mi próxima cita?", now)
            prox = sorted((e for e in c.t["events"].values() if e["user_id"] == rep.u["id"] and e["inicio"] > now and e.get("estado") == "programada"),
                          key=lambda e: e["inicio"])
            if (prox[0]["id"] if prox else None) != q["valor"]:
                self.incident("IA-AGENDA", "media", "ia", "móvil", "El asistente no da la próxima cita correcta")
            self.metrics["preguntas_ia"] += 4

    def button_probe(self, rep, now):
        c = self.crm
        if len(rep.contacts) < 2 or not getattr(c, "WA_BUTTONS", False):
            return
        t = c.t["tenants"][rep.u["tenant_id"]]
        a = c.wa_inbound(t["wa_number"], rep.u["movil"], now, text=f"Tengo una llamada con {rep.contacts[0]['nombre']} mañana a las 10")
        b = c.wa_inbound(t["wa_number"], rep.u["movil"], now + timedelta(minutes=1), text=f"Tengo una visita con {rep.contacts[1]['nombre']} mañana a las 12")
        if a.get("cmd") is None or b.get("cmd") is None or a["cmd"]["estado"] == "aclaracion" or b["cmd"]["estado"] == "aclaracion":
            return
        # la primera queda sustituida por la segunda: pulsar su botón NO debe ejecutarla
        r1 = c.wa_inbound(t["wa_number"], rep.u["movil"], now + timedelta(minutes=2), button=f"confirmar:{a['cmd']['id']}")
        if r1.get("estado") == "confirmado":
            self.incident("WA-BOTON-SUSTITUIDA", "alta", "whatsapp", "móvil", "Se ejecuta una orden ya sustituida por otra")
        r2 = c.wa_inbound(t["wa_number"], rep.u["movil"], now + timedelta(minutes=3), button=f"confirmar:{b['cmd']['id']}")
        if r2.get("estado") != "confirmado" or r2["cmd"]["id"] != b["cmd"]["id"]:
            self.incident("WA-BOTON", "alta", "whatsapp", "móvil", "El botón de confirmación no ejecuta la orden a la que pertenece")
        self.metrics["pruebas_boton"] += 1

    def slot_ok(self, rep, sl, now):
        l = sl.astimezone(MAD)
        fin = l + timedelta(minutes=30)
        if l.weekday() >= 5 or l.date() in FESTIVOS or l.date() in rep.vac:
            return False
        if l.hour < 9 or (fin.hour, fin.minute) > (19, 0) or sl < now + timedelta(hours=2):
            return False
        for e in self.crm.t["events"].values():
            if e["user_id"] == rep.u["id"] and e.get("estado") == "programada":
                if sl < e["fin"] + timedelta(minutes=15) and e["inicio"] < sl + timedelta(minutes=30) + timedelta(minutes=15):
                    return False
        return True

    def truth_sales(self, prov, d, periodo, owner=None):
        c = self.crm
        ini = d.replace(day=1) if periodo == "mes" else date(d.year, 3 * ((d.month - 1) // 3) + 1, 1) if periodo == "trimestre" else date(d.year, 1, 1)
        tid = self.terr[prov]["id"]
        return round(sum(x["importe"] for x in c.t["deals"].values() if x["tenant_id"] == self.A["id"] and x["stage"] == "ganada"
                         and ini <= x["cierre"].astimezone(MAD).date() <= d
                         and (c.t["accounts"][x["account_id"]]["territory_id"] == tid if owner is None else x["owner_id"] == owner)), 2)

    def probes(self, d):
        """Pruebas de seguridad y permisos (PC y móvil)."""
        c, now = self.crm, L(d, 12)
        reps_a = [x for x in self.reps if x.tenant is self.A and x.u["activo"] and x.accounts]
        if len(reps_a) < 2:
            return
        x, y = self.r.sample(reps_a, 2)
        acc = self.r.choice(y.accounts)
        try:
            c.get_account(x.u, acc["id"])
            self.incident("SEG-TERRITORIO", "crítica", "seguridad", "pc", "Un comercial ve clientes de otra provincia")
        except PermissionDenied:
            self.metrics["seg_denegado_ok"] += 1
        try:
            c.get_account(self.dir, acc["id"])
            self.metrics["seg_director_ok"] += 1
        except PermissionDenied:
            self.incident("SEG-DIRECTOR", "alta", "permisos", "pc", "La dirección no puede ver un cliente de su equipo")
        b = next(z for z in self.reps if z.tenant is self.B)
        try:
            c.get_account(b.u, acc["id"])
            self.incident("SEG-MULTIEMPRESA", "crítica", "seguridad", "pc", "Un usuario de otra empresa accede a un cliente ajeno")
        except PermissionDenied:
            self.metrics["seg_multiempresa_ok"] += 1
        try:
            c.deactivate_user(x.u, y.u["id"], now)
            self.incident("SEG-ROL", "crítica", "seguridad", "pc", "Un comercial puede dar de baja a otro")
        except PermissionDenied:
            self.metrics["seg_rol_ok"] += 1
        # cliente final escribe al WhatsApp de la empresa
        con_tel = [k for k in x.contacts if k.get("telefono")]
        if self.r.random() < 0.5 and con_tel:
            con = self.r.choice(con_tel)
            n_cmd = len(c.t["ai_commands"])
            res = c.wa_inbound(self.A["wa_number"], con["telefono"], now, text="Hola, ¿me podéis mandar el presupuesto actualizado?")
            if len(c.t["ai_commands"]) != n_cmd:
                self.incident("SEG-WA-CLIENTE-ORDEN", "crítica", "seguridad", "móvil", "Un mensaje de cliente se interpreta como orden de un usuario")
            if res.get("estado") != "bandeja":
                self.incident("GAP-WA-CLIENTES", "alta", "whatsapp", "móvil",
                              "Los mensajes de clientes al WhatsApp de la empresa se pierden y reciben «Número no registrado»",
                              "Se decidió usar WhatsApp también con clientes, pero el flujo solo contempla a comerciales.")

    # ------------------------------------------------------------ bucle
    def run(self):
        self.setup()
        c = self.crm
        d = date(Y, 1, 1)
        t_start = clock.perf_counter()
        sim0 = L(date(Y, 1, 1), 0)
        wall0 = clock.monotonic()
        while d <= self.fin:
            sched = []  # (instante UTC, prioridad, función)
            sched.append((L(d, 9), 1, lambda d=d: self.special(d)))
            self.ann["offline_hoy"] = {}
            if self.has_api("sync_offline"):
                for rep in [x for x in self.reps if x.tenant is self.A and x.u["activo"] and x.territory["nombre"] in ("Jaén", "Almería")]:
                    if laborable(d) and d not in rep.vac and self.r.random() < 0.12:
                        self.ann["offline_hoy"][rep.u["id"]] = []
                        sched.append((L(d, 19, 30), 1, lambda rep=rep, d=d: self.inject_conflict(rep, d)))
                        sched.append((L(d, 20), 1, lambda rep=rep, d=d: self.sync(rep, d)))
            for rep in [x for x in self.reps if x.u["activo"]]:
                if laborable(d) and d not in rep.vac:
                    sched += self.day_plan(rep, d)
            if laborable(d):
                sched.append((L(d, 12), 1, lambda d=d: self.probes(d)))
                if self.has_api("book_slot"):
                    sched.append((L(d, 11, 3), 1, lambda d=d: self.premium_probes(d)))
            if self.has_api("web_lead"):
                for h in (10, 16):
                    sched.append((L(d, h, 7), 1, lambda d=d, h=h: self.web_leads(d, h)))
            if self.has_api("housekeeping"):
                sched.append((L(d, 3), 1, lambda d=d: c.housekeeping(L(d, 3))))
            if self.has_api("run_greetings"):
                sched.append((L(d, 10), 1, lambda d=d: c.run_greetings(self.A["id"], L(d, 10))))
            for rep, tenant, cmd, when in [t for t in self.ann.get("tardias", []) if t[3].astimezone(MAD).date() == d]:
                sched.append((when, 1, lambda rep=rep, tenant=tenant, cmd=cmd, when=when:
                              rep.u["activo"] and self.confirm(rep, tenant, cmd, when, tardia=True)))
            day0 = datetime.combine(d, time(0)).replace(tzinfo=MAD)
            for k in range(288):
                now = (day0 + timedelta(minutes=5 * k)).astimezone(UTC)
                sched.append((now, 0, lambda now=now: self.safe("ambos", c.run_alarms, now)))
                if k % 12 == 0:
                    sched.append((now, 0, lambda now=now: [self.safe("pc", c.run_reports, t["id"], now) for t in (self.A, self.B, self.C)]))
                    sched.append((now, 2, lambda now=now: self.hourly(now)))
            sched.sort(key=lambda x: (x[0], x[1]))
            for t_, _, fn in sched:
                if self.ritmo:  # reloj real acelerado
                    objetivo = wall0 + (t_ - sim0).total_seconds() / 3600 * self.ritmo
                    espera = objetivo - clock.monotonic()
                    if espera > 0:
                        clock.sleep(espera)
                self.ahora = t_
                fn()
            for t in (self.A, self.B, self.C):
                self.safe("pc", c.twin_daily, t["id"], L(d, 23, 59))
                self.safe("pc", c.recompute_krs, t["id"])
            self.check_twin_day(d)
            if self.al_cerrar_dia:
                self.al_cerrar_dia(self, d)
            if d in (date(Y, 3, 31), date(Y, 6, 30), date(Y, 9, 30), date(Y, 12, 31)) and d <= self.fin:
                self.check_krs()
                if self.has_api("forecast"):
                    self.check_forecast(d)
            d += timedelta(days=1)
        self.metrics["segundos_simulacion"] = round(clock.perf_counter() - t_start, 1)
        self.final_checks()
        return self.report()

    def day_plan(self, rep, d):
        p = self.p_today(rep, d)
        r = self.r
        hours = sorted(r.sample(range(9 * 60, 19 * 60), 6))
        at = [L(d, h // 60, h % 60) for h in hours]
        plan = []
        prospecta = not self.is_team(rep) or self.team_role(rep) in ("cazador", "calle")
        if prospecta and r.random() < rep.p["lead_rate"] * (1.6 if self.is_team(rep) else 1):
            canal = "pc" if r.random() < 0.5 else "móvil"
            plan.append((at[0], 1, lambda: self.act_new_lead(rep, at[0], canal)))
        if r.random() < 0.05:
            plan.append((at[0], 1, lambda: self.act_repeat_deal(rep, at[0], "pc")))
        n = int(p["contactos_dia"]) + (1 if r.random() < p["contactos_dia"] % 1 else 0)
        plan.append((at[1], 1, lambda: self.act_contacts(rep, at[1], n)))
        if r.random() < p["visitas_dia"]:
            plan.append((at[2], 1, lambda: self.act_visit(rep, at[2])))
        plan.append((at[3], 1, lambda: self.do_followups(rep, at[3])))
        plan.append((at[4], 1, lambda: self.advance_deals(rep, at[4], p)))
        if r.random() < 0.5:
            plan.append((at[5], 1, lambda: self.send_command(rep, at[5])))
        return [(t, pr, (lambda f=f: rep.u["activo"] and f())) for t, pr, f in plan]

    # ------------------------------------------------------------ checks
    def check_twin_day(self, d):
        c = self.crm
        for a in c.t["twin_alerts"].values():
            if a.get("_visto"):
                continue
            a["_visto"] = True
            rep = next((x for x in self.reps if x.u["id"] == a["user_id"]), None)
            if rep is None:
                continue
            ad = a["creado"].astimezone(MAD).date()
            self.metrics["twin_alertas"] += 1
            arrastre = 60 if a["indicador"] == "proxima_accion_pct" else 20  # indicador de estado: el atraso acumulado persiste
            if rep.deviated(a["indicador"], ad) or rep.deviated(a["indicador"], ad - timedelta(days=arrastre)):
                self.metrics["twin_alertas_correctas"] += 1
                continue
            self.metrics["twin_falsas_alarmas"] += 1
            window = {ad - timedelta(days=k) for k in range(30)}
            if window & rep.vac:
                self.incident("TWIN-FP-VACACIONES", "alta", "twin", "pc",
                              "El Twin genera alertas falsas por vacaciones (baja actividad justificada)",
                              "Sin calendario de ausencias, el responsable recibe alertas injustas: riesgo legal y de confianza.",
                              f"{rep.u['nombre']} · {a['indicador']} · {ad}")
            elif (ad - rep.u["alta"].astimezone(MAD).date()).days < 45:
                self.incident("TWIN-FP-INCORPORACION", "alta", "twin", "pc",
                              "El Twin alerta a comerciales recién incorporados por no tener aún actividad",
                              "Falta un periodo de rampa de incorporación.", f"{rep.u['nombre']} · {a['indicador']} · {ad}")
            else:
                self.ann.setdefault("fp_ruido", []).append(f"{rep.u['nombre']} · {a['indicador']} · {ad}")
                continue
                self.incident("TWIN-FP-RUIDO", "alta", "twin", "pc",
                              "Alertas del Twin por ruido estadístico (indicadores con pocos datos en la ventana)",
                              "Un comercial que cumple recibe alertas por variaciones normales: falta muestra mínima y confirmación sostenida.",
                              f"{rep.u['nombre']} · {a['indicador']} · {ad} · real {a['real']:.2f} vs esperado {a['esperado']:.2f}")

    def check_forecast(self, d):
        c = self.crm
        qe = [date(Y, 3, 31), date(Y, 6, 30), date(Y, 9, 30), date(Y, 12, 31), date(Y + 1, 3, 31)]
        ini, fin = d + timedelta(days=1), next(q for q in qe if q > d)  # el trimestre siguiente completo
        fc = c.forecast(self.dir, ini, fin)
        tot = fc["importe_ponderado"]
        cal = fc.get("prevision", tot)

        def truth(territorios):  # cálculo independiente por territorio
            v = 0.0
            for x in c.t["deals"].values():
                acc = c.t["accounts"][x["account_id"]]
                if x["tenant_id"] != self.A["id"] or model.STAGE_TYPE[x["stage"]] != "abierta":
                    continue
                if territorios is not None and acc["territory_id"] not in territorios[0] and acc["owner_id"] != territorios[1]:
                    continue
                prevista = (x["historial"][-1][1] + timedelta(days=45)).astimezone(MAD).date()
                if ini <= prevista <= fin:
                    v += x["importe"] * model.PROB_ETAPA[x["stage"]]
            return v
        malos = [(x.u["nombre"], c.forecast(x.u, ini, fin)["importe_ponderado"], truth((x.u["territory_ids"], x.u["id"])))
                 for x in self.reps if x.tenant is self.A and x.u["activo"]]
        malos = [m for m in malos if abs(m[1] - m[2]) > 1]
        if malos or abs(tot - truth(None)) > 1:
            self.incident("FORECAST-ALCANCE", "alta", "seguridad", "pc", "La previsión no respeta el alcance de cada usuario",
                          "", str(malos[:2]) if malos else f"dirección {tot:.0f} vs {truth(None):.0f}")
        prev = self.ann.get("forecast_prev")
        if prev:
            p_ini, p_fin, p_val, p_cal = prev
            if p_fin <= d:  # el periodo previsto ya ha terminado: se compara con lo realmente ganado
                real = sum(x["importe"] for x in c.t["deals"].values() if x["tenant_id"] == self.A["id"] and x["stage"] == "ganada"
                           and p_ini <= x["cierre"].astimezone(MAD).date() <= p_fin)
                self.ann.setdefault("forecast_err", []).append(abs(p_cal - real) / real if real else 0)
                self.ann.setdefault("forecast_err_clasico", []).append(abs(p_val - real) / real if real else 0)
                self.metrics["forecast_error_medio_pct"] = round(statistics.mean(self.ann["forecast_err"]) * 100)
                self.metrics["forecast_error_clasico_pct"] = round(statistics.mean(self.ann["forecast_err_clasico"]) * 100)
                prev = None
        if not prev:
            self.ann["forecast_prev"] = (ini, fin, tot, cal)
        else:
            self.ann["forecast_prev"] = prev

    def check_krs(self):
        c = self.crm
        for kr in self.ann.get("krs", []):
            o = c.t["objectives"][kr["objective_id"]]
            users = {o["owner_id"]} if o["nivel"] == "individual" else {u["id"] for u in c.t["users"].values() if u["tenant_id"] == o["tenant_id"]}
            deals = [x for x in c.t["deals"].values() if x["tenant_id"] == o["tenant_id"] and x["owner_id"] in users]
            inp = lambda dt: dt is not None and o["inicio"] <= dt.astimezone(MAD).date() <= o["fin"]
            won = [x for x in deals if x["stage"] == "ganada" and inp(x["cierre"])]
            if kr["metrica"] == "ventas_importe":
                truth = float(sum(x["importe"] for x in won))
            elif kr["metrica"] == "clientes_nuevos":
                first = {}
                for x in c.t["deals"].values():
                    if x["tenant_id"] == o["tenant_id"] and x["stage"] == "ganada":
                        first[x["account_id"]] = min(first.get(x["account_id"], x["cierre"]), x["cierre"])
                truth = float(len({x["account_id"] for x in won if first[x["account_id"]] == x["cierre"]}))
            else:
                closed = [x for x in deals if inp(x["cierre"]) and any(s == "propuesta" for s, _ in x["historial"])]
                truth = (sum(1 for x in closed if x["stage"] == "ganada") / len(closed)) if closed else 0.0
            if abs(truth - kr["valor"]) > 0.01:
                self.incident(f"OKR-{kr['metrica']}", "media", "okr", "ambos",
                              f"KR automático «{kr['titulo']}» mal calculado",
                              "Cuenta como clientes nuevos a clientes que repiten compra." if kr["metrica"] == "clientes_nuevos" else "",
                              f"{o['titulo']}: CRM {kr['valor']:.2f} vs real {truth:.2f}")

    def final_checks(self):
        c = self.crm
        end = L(self.fin, 23, 59)
        bad_time = 0
        pasadas = [ev for ev in c.t["events"].values() if ev["inicio"] < ev["creado"]]
        if pasadas:
            self.incident("AGENDA-CITAS-EN-PASADO", "alta", "agenda", "móvil",
                          "Se crean citas en el pasado sin avisar (p. ej. al confirmar tarde)", f"{len(pasadas)} citas",
                          pasadas[0]["titulo"])
        for ev in c.t["events"].values():
            for al in ev["alarmas"]:
                due = ev["inicio"] - timedelta(minutes=al["min"])
                if due > end or due < ev["creado"]:
                    continue
                if not al["enviada"] or not (due <= al["enviada"] <= due + timedelta(minutes=5)):
                    bad_time += 1
        self.metrics["alarmas_total"] = sum(len(e["alarmas"]) for e in c.t["events"].values())
        if bad_time:
            self.incident("AGENDA-ALARMAS-HORA", "alta", "agenda", "ambos", "Alarmas enviadas a destiempo", f"{bad_time} alarmas")
        # canal de alarmas y ventana de 24 h de WhatsApp
        wa = [m for m in c.outbox if m["tipo"] == "alarma" and m["canal"] == "whatsapp"]
        if self.prefs_whatsapp and not wa and self.has_api("set_user_prefs"):
            self.incident("AGENDA-ALARMAS-CANAL", "media", "agenda", "móvil", "Las alarmas no llegan por el canal preferido (WhatsApp)")
        sin_plantilla = 0
        for m in wa:
            u = c.t["users"][m["user_id"]]
            last = c.last_inbound.get((u["tenant_id"], u["movil"]))
            if (last is None or m["ts"] - last > timedelta(hours=24)) and not m.get("plantilla"):
                sin_plantilla += 1
        if sin_plantilla:
            self.incident("WA-VENTANA-24H", "alta", "whatsapp", "móvil",
                          "Alarmas por WhatsApp fuera de la ventana de 24 h sin plantilla aprobada (Meta las rechazaría)",
                          f"{sin_plantilla} mensajes")
        # informes
        reps_ = Counter((x["responsable_id"], x["frecuencia"]) for x in c.t["twin_reports"].values())
        dias = (self.fin - date(Y, 1, 1)).days + 1
        exp_week = sum(1 for k in range(dias) if (date(Y, 1, 1) + timedelta(days=k)).weekday() == 0)
        exp_mes = sum(1 for k in range(dias) if (date(Y, 1, 1) + timedelta(days=k)).day == 1)
        if reps_[(self.dir["id"], "semanal")] != exp_week or reps_[(self.dir["id"], "mensual")] != exp_mes:
            self.incident("TWIN-INFORMES", "media", "twin", "pc", "Número de informes del Twin incorrecto",
                          f"semanal {reps_[(self.dir['id'], 'semanal')]}/{exp_week}, mensual {reps_[(self.dir['id'], 'mensual')]}/12")
        tot = self.metrics["twin_alertas"]
        prec = self.metrics["twin_alertas_correctas"] / tot if tot else 1
        self.metrics["twin_precision_pct"] = round(prec * 100)
        if prec < 0.85:
            self.incident("TWIN-PRECISION", "alta", "twin", "pc", f"Precisión del Twin {prec:.0%} (< 85%)",
                          "Demasiadas alertas sin desviación real.", "; ".join(self.ann.get("fp_ruido", [])[:3]))
        # desconexión digital: avisos no urgentes fuera de horario
        fuera = 0
        for m in c.outbox:
            if m["tipo"] in ("sla", "lead_sla", "traspaso", "informe", "duplicado", "bandeja") and m["user_id"]:
                l = m["ts"].astimezone(MAD)
                u = c.t["users"][m["user_id"]]
                rp = next((x for x in self.reps if x.u["id"] == u["id"]), None)
                fest = FESTIVOS if u["tenant_id"] == self.A["id"] else set()
                if l.weekday() >= 5 or l.date() in fest or not (8 <= l.hour < 20) or (rp and l.date() in rp.vac):
                    fuera += 1
        self.metrics["avisos_fuera_horario"] = fuera
        if fuera:
            self.incident("LEGAL-DESCONEXION", "alta", "legal", "móvil",
                          "Avisos no urgentes fuera de horario, en festivos o en vacaciones (derecho a la desconexión, LOPDGDD art. 88)",
                          f"{fuera} avisos")
        # detección de desviaciones reales
        for rep in self.reps:
            for ind, (a, b) in rep.dev.items():
                desde = max(a, rep.u["alta"].astimezone(MAD).date() + timedelta(days=30))  # tras la rampa de incorporación
                if min(b, desde + timedelta(days=45)) > self.fin:
                    continue  # la simulación termina antes de que acabe el plazo para detectarla
                hits = [x for x in c.t["twin_alerts"].values() if x["user_id"] == rep.u["id"] and x["indicador"] == ind
                        and a <= x["creado"].astimezone(MAD).date() <= min(b, desde + timedelta(days=45))]
                if not hits:
                    self.incident(f"TWIN-NO-DETECTA-{ind}", "media", "twin", "pc",
                                  f"El Twin no detecta una desviación real en «{ind}»", f"{rep.u['nombre']} desde {a}")
                elif hasattr(model.CRM, "UMBRAL_FALLOS"):
                    # plazo máximo de detección (medido en 8 años simulados con v0.9: seguimiento y próxima acción ≤ 7 días)
                    plazo = {"seguimiento_5d_pct": 14, "proxima_accion_pct": 14}.get(ind)
                    lat = (min(x["creado"].astimezone(MAD).date() for x in hits) - desde).days
                    if plazo and lat > plazo:
                        self.incident(f"TWIN-LENTO-{ind}", "media", "twin", "pc",
                                      f"El Twin tarda {lat} días en detectar «{ind}» (máximo {plazo})", rep.u["nombre"])
        # comandos abandonados sin caducar
        last_hk = L(self.fin, 3) if self.has_api("housekeeping") else end
        stale = [x for x in c.t["ai_commands"].values() if x["estado"] in ("pendiente", "aclaracion")
                 and last_hk - x["creado"] > timedelta(hours=24)]
        if stale:
            self.incident("WA-PENDIENTES-SIN-CADUCAR", "media", "whatsapp", "móvil",
                          "Órdenes de WhatsApp abandonadas quedan pendientes para siempre", f"{len(stale)} órdenes")
        if self.has_api("book_slot"):
            self.check_premium(end)
        if self.has_api("run_greetings"):
            self.check_greetings()
        if self.has_api("send_quote_email"):
            self.check_quotes_followup()
        if self.has_api("export_data"):
            self.check_migration(end)
        self.check_board(end)
        qs = self.ann.get("quotes", [])
        for t in (self.A, self.B, self.C):
            nums = sorted(int(q["numero"].split("-")[-1]) for q in c.t["quotes"].values() if q["tenant_id"] == t["id"])
            if nums and nums != list(range(1, len(nums) + 1)):
                self.incident("PRESUPUESTO-NUMERACION", "alta", "presupuestos", "pc", "Numeración de presupuestos con huecos o duplicados", t["nombre"])
        self.check_lead_sla()
        # pantallas
        self.check_screens()
        if self.has_api('compliance_dossier'):
            self.check_compliance()

    def check_premium(self, end):
        c = self.crm
        # 1:1 recurrentes: hora local estable (cambio de hora), festivos y vacaciones del invitado señalados
        for rep, evs in self.ann.get("unoauno", []):
            horas = {e["inicio"].astimezone(MAD).strftime("%H:%M") for e in evs if e["estado"] == "programada"}
            if len(horas) > 1:
                self.incident("AGENDA-RECURRENCIA-DST", "alta", "agenda", "ambos", "Las citas recurrentes cambian de hora con el cambio horario", str(horas))
            for e in evs:
                dia = e["inicio"].astimezone(MAD).date()
                if (dia in rep.vac) != any(a.startswith("invitado_ausente") for a in e["avisos"]):
                    self.incident("AGENDA-INVITADO-AUSENTE", "media", "agenda", "pc", "No se avisa de citas con un invitado de vacaciones", str(dia))
                    break
        # videollamada: enlace del proveedor del usuario y en el recordatorio
        sin = 0
        for e in c.t["events"].values():
            u = c.t["users"][e["user_id"]]
            if e["tipo"] == "reunion" and u["prefs"].get("video") and e["origen"] != "importacion":
                if not e.get("video") or e["video"]["proveedor"] != u["prefs"]["video"]:
                    sin += 1
        if sin:
            self.incident("AGENDA-VIDEO", "alta", "agenda", "ambos", "Reuniones sin enlace de videollamada del proveedor del usuario", f"{sin}")
        for e in c.t["events"].values():  # reuniones heredadas tras una baja: nuevo enlace comunicado al cliente
            if e.get("video") and any(isinstance(i["ref"], str) for i in e["invitados"]) and e["inicio"] > L(date(Y, 6, 30), 12) \
                    and e["origen"] == "reserva" and c.t["users"][e["user_id"]]["rol"] == "director":
                if not any(m["tipo"] == "cambio_enlace" and m["ref"] == e["id"] for m in c.outbox):
                    self.incident("AGENDA-HERENCIA-ENLACE", "alta", "agenda", "pc", "El cliente no recibe el nuevo enlace de una reunión reasignada")
        if not any("Unirse: https://" in m["texto"] for m in c.outbox if m["tipo"] == "alarma"):
            self.incident("AGENDA-VIDEO-RECORDATORIO", "media", "agenda", "móvil", "Los recordatorios no llevan el acceso directo a la videollamada")
        # reprogramadas: ninguna alarma a la hora antigua
        for e, cuando in self.ann.get("reprogramadas", []):
            for al in e["alarmas"]:
                if al["enviada"] and al["enviada"] < e["inicio"] - timedelta(minutes=al["min"]):
                    self.incident("AGENDA-REPROGRAMAR", "alta", "agenda", "móvil", "Una cita reprogramada avisa a la hora antigua")
        # recordatorio al cliente 24 h antes, por WhatsApp con plantilla o email
        for e in self.ann.get("reservas", []):
            if not e.get("contact_id") or e["inicio"] - timedelta(hours=24) > end or e["estado"] != "programada":
                continue
            con = c.t["contacts"][e["contact_id"]]
            if not (con.get("email") or (con.get("whatsapp_optin") and con.get("telefono"))):
                continue
            if con.get("_email_desde") and con["_email_desde"] > e["inicio"] - timedelta(hours=24) and not con.get("whatsapp_optin"):
                continue  # el email se añadió después de la hora del recordatorio
            msgs = [m for m in c.outbox if m["tipo"] == "recordatorio_cliente" and m["ref"] == e["id"]]
            if not msgs:
                self.incident("AGENDA-RECORDATORIO-CLIENTE", "media", "agenda", "móvil", "El cliente no recibe recordatorio de su cita")
            elif msgs[0]["canal"] == "whatsapp" and not msgs[0].get("plantilla"):
                self.incident("WA-VENTANA-24H", "alta", "whatsapp", "móvil", "Recordatorio a cliente por WhatsApp sin plantilla")
        # llamadas: aviso legal siempre, grabación solo con consentimiento, purga a 90 días, sin análisis emocional
        for cl in c.t["calls"].values():
            if not cl["aviso_grabacion"] or (cl["grabacion"] and not cl["grabada"]):
                self.incident("LLAMADA-CONSENTIMIENTO", "crítica", "legal", "móvil", "Llamada grabada sin aviso o sin consentimiento")
            if not cl["grabada"] and (cl["transcripcion"] or cl["resumen"]):
                self.incident("LLAMADA-SIN-CONSENT-DATOS", "crítica", "legal", "móvil", "Se transcribe una llamada sin consentimiento")
            if cl["grabada"] and end - cl["ts"] > timedelta(days=91) and cl["grabacion"]:
                self.incident("LLAMADA-RETENCION", "alta", "legal", "pc", "Grabaciones conservadas más de 90 días")
            if cl["grabada"] and not cl["resumen"]:
                self.incident("LLAMADA-RESUMEN", "media", "ia", "móvil", "Llamada grabada sin resumen en la ficha")
            if any("emoc" in k or "tono" in k for k in cl):
                self.incident("LLAMADA-EMOCIONES", "crítica", "legal", "móvil", "Se analizan emociones en llamadas (prohibido por el AI Act)")
        # secuencias de email: horario, cortes por respuesta/baja, enlace de baja, personalización
        cortes = self.ann.get("seq_cortes", {})
        for m in c.outbox:
            if m["tipo"] != "secuencia":
                continue
            l = m["ts"].astimezone(MAD)
            if l.weekday() >= 5 or l.date() in FESTIVOS or not (9 <= l.hour < 19):
                self.incident("EMAIL-HORARIO", "media", "email", "pc", "Emails de secuencia enviados fuera de horario")
            enr = c.t["enrollments"][m["ref"]]
            if enr["contact_id"] in cortes and m["ts"] > cortes[enr["contact_id"]]:
                self.incident("EMAIL-TRAS-BAJA", "crítica", "legal", "pc", "Se siguen enviando emails tras responder o darse de baja (LSSI-CE)")
            if "[Darse de baja]" not in m["texto"] or "{nombre}" in m["texto"] + m["asunto"]:
                self.incident("EMAIL-CONTENIDO", "alta", "email", "pc", "Email sin enlace de baja o sin personalizar")
        self.metrics["emails_secuencia"] = sum(1 for m in c.outbox if m["tipo"] == "secuencia")
        self.metrics["recordatorios_cliente"] = sum(1 for m in c.outbox if m["tipo"] == "recordatorio_cliente")

    def check_greetings(self):
        c = self.crm
        env = defaultdict(list)
        for m in c.outbox:
            if m["tipo"].startswith("felicitacion_"):
                env[(m["ref"], m["tipo"])].append(m)
                if m["canal"] == "whatsapp" and not m.get("plantilla"):
                    self.incident("FELICITA-PLANTILLA", "alta", "whatsapp", "móvil", "Felicitación por WhatsApp sin plantilla aprobada")
        for (cid, tipo), ms in env.items():
            con = c.t["contacts"][cid]
            if len(ms) > 1:
                self.incident("FELICITA-DUPLICADA", "media", "felicitaciones", "ambos", "Un contacto recibe la misma felicitación dos veces")
            if not self.ann.get("consent_fel", {}).get(cid, False) or con.get("baja_comercial") or (con.get("suprimido") and ms[0]["ts"] > con["suprimido"]):
                self.incident("FELICITA-SIN-CONSENTIMIENTO", "crítica", "legal", "ambos", "Felicitación a quien no la aceptó o se dio de baja")
            if tipo == "felicitacion_cumpleanos":
                d = ms[0]["ts"].astimezone(MAD).date()
                cu = con.get("cumple") or {}
                esperado = (28, 2) if (cu.get("dia"), cu.get("mes")) == (29, 2) else (cu.get("dia"), cu.get("mes"))
                if (d.day, d.month) != esperado:
                    self.incident("FELICITA-FECHA", "alta", "felicitaciones", "ambos", "Felicitación de cumpleaños en fecha errónea", str(d))
        # todos los que debían recibirla la reciben
        faltan = 0
        for k in c.t["contacts"].values():
            if k["tenant_id"] != self.A["id"] or not k.get("acepta_felicitaciones") or k.get("suprimido") or k.get("baja_comercial"):
                continue
            acc = c.t["accounts"][k["account_id"]]
            if not c.t["users"][acc["owner_id"]]["activo"] or not (k.get("email") or (k.get("whatsapp_optin") and k.get("telefono"))):
                continue
            cu = k.get("cumple")
            fecha_cu = date(Y, cu["mes"], 28 if (cu["dia"], cu["mes"]) == (29, 2) else cu["dia"]) if cu else None
            if cu and k["creado"].astimezone(MAD).date() < fecha_cu <= self.fin:
                if (k["id"], "felicitacion_cumpleanos") not in env:
                    faltan += 1
        if faltan:
            self.incident("FELICITA-OLVIDADA", "media", "felicitaciones", "ambos", "Contactos que debían recibir felicitación y no la recibieron", f"{faltan}")
        if any("año" in str(k.get("cumple", {})) or "anio" in str(k.get("cumple", {})) or len(k.get("cumple", {})) > 2 for k in c.t["contacts"].values()):
            self.incident("FELICITA-EDAD", "alta", "legal", "pc", "Se guarda el año de nacimiento (edad)")
        self.metrics["felicitaciones_cumple"] = sum(1 for k in env if k[1] == "felicitacion_cumpleanos")
        self.metrics["felicitaciones_ano_nuevo"] = sum(1 for k in env if k[1] == "felicitacion_ano_nuevo")

    def check_migration(self, end):
        """Ida y vuelta: exportar todo 2027 de Andalucía, migrarlo a un CRM vacío y comparar."""
        c = self.crm
        try:
            c.export_data(self.rep("Sevilla").u, end)
            self.incident("EXPORT-PERMISOS", "crítica", "seguridad", "pc", "Un comercial puede exportar toda la empresa")
        except PermissionDenied:
            pass
        exp = c.export_data(self.dir, end)
        import re
        texto = "".join(exp["tablas"].values())
        sup = [k for k in c.t["contacts"].values() if k.get("suprimido")]
        pats = [re.compile(r"\b" + re.escape(getattr(self, "_orig_names", {}).get(k["id"], "§§")) + r"\b(?! [A-ZÁÉÍÓÚÑ])") for k in sup
                if k["tenant_id"] == self.A["id"]]
        if any(p_.search(texto) for p_ in pats):
            self.incident("EXPORT-RGPD", "crítica", "legal", "pc", "La exportación incluye datos suprimidos")
        if "perfiles_dna.csv" in exp["tablas"]:
            self.incident("EXPORT-DNA", "alta", "legal", "pc", "Se exportan perfiles DNA sin pedirlo expresamente")
        nuevo = CRM()
        t = nuevo.create_tenant("Andalucía (migrada)", "premium", "+34900000099")
        for p_ in PROVINCIAS:
            nuevo.add_territory(t["id"], p_)
        d0 = nuevo.add_user(t["id"], "Directora Regional", "director", end)
        for u in c.t["users"].values():
            if u["tenant_id"] == self.A["id"] and u["rol"] == "comercial" and u["activo"]:
                nuevo.add_user(t["id"], u["nombre"], "comercial", end, territory_ids=set())
        imp = nuevo.add_user(t["id"], "Implantación NEA", "implantador_nea", end)
        res = nuevo.migrate(imp, "crm_comercial_dna", exp["tablas"], end)
        A = self.A["id"]

        def resumen(crm, tid):
            deals = [d for d in crm.t["deals"].values() if d["tenant_id"] == tid]
            return {"clientes": sum(1 for a in crm.t["accounts"].values() if a["tenant_id"] == tid),
                    "oportunidades": len(deals),
                    "por_etapa": dict(Counter(d["stage"] for d in deals)),
                    "importe_ganado": round(sum(d["importe"] for d in deals if d["stage"] == "ganada"), 2),
                    "actividades": dict(Counter(a["tipo"] for a in crm.t["activities"].values() if a["tenant_id"] == tid))}
        a, b = resumen(c, A), resumen(nuevo, t["id"])
        for k in a:
            if a[k] != b[k]:
                self.incident(f"MIGRACION-{k.upper()}", "alta", "datos", "pc", f"La ida y vuelta exportar→migrar no conserva «{k}»",
                              f"origen {str(a[k])[:120]} · migrado {str(b[k])[:120]}")
        self.metrics["migracion_clientes"] = b["clientes"]
        self.metrics["migracion_actividades"] = sum(b["actividades"].values())
        # migración desde Pipedrive (formato de su exportación)
        pd = nuevo.create_tenant("Desde Pipedrive", "pro", "+34900000098")
        for p_ in PROVINCIAS:
            nuevo.add_territory(pd["id"], p_)
        dp = nuevo.add_user(pd["id"], "Dirección", "director", end)
        nuevo.add_user(pd["id"], "Comercial Sevilla", "comercial", end)
        filas, etapas = [], ["Lead In", "Proposal Made", "Negotiations Started", "Won", "Lost"]
        for i in range(40):
            filas.append({"Organization - Name": f"Empresa {i}", "Organization - Tax ID": f"B{70000000 + i}", "Organization - Region": "Sevilla",
                          "Deal - Owner": "juan@antiguo.es", "Person - Name": f"Persona {i}", "Person - Phone": "", "Person - Email": "",
                          "Deal - Value": f"{1000 + i * 10}", "Deal - Stage": etapas[i % 5], "Deal - Deal created": "2026-10-01T10:00:00",
                          "Deal - Won time": "2026-11-15T10:00:00", "Deal - Lost reason": "precio" if i % 5 == 4 else ""})
        imp2 = nuevo.add_user(pd["id"], "Implantación NEA", "implantador_nea", end)
        r2 = nuevo.migrate(imp2, "pipedrive", {"oportunidades.csv": nuevo._csv(filas)}, end, map_comerciales={"juan@antiguo.es": "Comercial Sevilla"})
        got = Counter(d["stage"] for d in nuevo.t["deals"].values() if d["tenant_id"] == pd["id"])
        if got != Counter({"nuevo": 8, "propuesta": 8, "negociacion": 8, "ganada": 8, "perdida": 8}) or r2["errores"]:
            self.incident("MIGRACION-PIPEDRIVE", "alta", "datos", "pc", "La migración desde Pipedrive no traduce bien etapas o comerciales", str(dict(got)))

    def check_board(self, end):
        c = self.crm
        if not self.has_api("board_active"):
            self.incident("GAP-TABLERO-EQUIPO", "media", "equipo", "ambos",
                          "No hay tablero de trabajo en equipo (cazador → consultor → closer → granjero, calle ↔ backoffice)")
            return
        from crm.model import TEAM_TEMPLATES
        if any(k["tenant_id"] == self.A["id"] for k in c.t["cards"].values()):
            self.incident("TABLERO-ACTIVO-SIN-EQUIPO", "media", "equipo", "pc", "El tablero se activa en una empresa sin trabajo en equipo")
        for t in (self.B, self.C):
            tpl = TEAM_TEMPLATES[t["equipo"]["plantilla"]]
            colrol = {col: rol for col, rol, _ in tpl}
            stage_col = {st: col for col, _, sts in tpl for st in sts}
            deals = [d for d in c.t["deals"].values() if d["tenant_id"] == t["id"] and d["stage"] != "perdida"]
            sin, mal, rol_mal = 0, 0, 0
            for d in deals:
                cards = [k for k in c.t["cards"].values() if k["deal_id"] == d["id"]]
                if len(cards) != 1:
                    sin += 1
                    continue
                k = cards[0]
                if k["columna"] != stage_col[d["stage"]]:
                    mal += 1
                u = c.t["users"][k["asignado"]]
                if u.get("rol_equipo") != colrol[k["columna"]] and u["rol"] == "comercial":
                    rol_mal += 1
            if sin:
                self.incident(f"TABLERO-SIN-TARJETA-{t['nombre']}", "alta", "equipo", "pc", "Oportunidades sin tarjeta (o duplicadas) en el tablero", f"{sin}")
            if mal:
                self.incident("TABLERO-COLUMNA", "alta", "equipo", "pc", "Tarjeta en columna distinta de la etapa de la oportunidad", f"{mal}")
            if rol_mal:
                self.incident("TABLERO-ROL", "alta", "equipo", "pc", "Tarjeta asignada a alguien sin el rol de esa columna", f"{rol_mal}")
            tras = [x for k in c.t["cards"].values() if k["tenant_id"] == t["id"] for x in k["traspasos"]]
            self.metrics[f"traspasos_{t['nombre']}"] = len(tras)
            if any(not x["nota"] for x in tras):
                self.incident("TABLERO-TRASPASO-SIN-NOTA", "media", "equipo", "pc", "Traspasos sin nota de contexto")
            avisos = sum(1 for m in c.outbox if m["tenant_id"] == t["id"] and m["tipo"] == "traspaso")
            if avisos < len(tras):
                self.incident("TABLERO-TRASPASO-SIN-AVISO", "media", "equipo", "móvil", "Traspasos sin aviso a quien recibe la tarjeta")
        # SLA en plan con automatizaciones (empresa B hasta el 30/09)
        fuera = [k for k in c.t["cards"].values() if k["tenant_id"] == self.B["id"] and k["estado"] == "activa"
                 and k["columna"] not in ("cuenta_activa",) and k["desde"] < L(date(Y, 9, 1), 0)
                 and L(min(self.fin, date(Y, 9, 30)), 0) - k["desde"] > timedelta(days=25) and not k.get("sla_avisado")]
        if fuera:
            self.incident("TABLERO-SLA", "media", "equipo", "pc", "Tarjetas paradas sin aviso de SLA", f"{len(fuera)}")
        self.metrics["avisos_sla"] = sum(1 for m in c.outbox if m["tipo"] == "sla")

    def deadline_truth(self, uid, t0):
        rp = next((x for x in self.reps if x.u["id"] == uid), None)
        u = self.crm.t["users"][uid]
        fest = FESTIVOS if u["tenant_id"] == self.A["id"] else set()
        t, left = t0, 120
        while left > 0:
            l = t.astimezone(MAD)
            work = l.weekday() < 5 and l.date() not in fest and 8 <= l.hour < 20 and not (rp and l.date() in rp.vac)
            t += timedelta(minutes=1)
            if work:
                left -= 1
        return t

    def check_lead_sla(self):
        c = self.crm
        if not self.has_api("run_automations"):
            return
        malos = 0
        por_cuenta = defaultdict(list)  # verdad: contactos realmente hechos por el comercial
        for a in c.t["activities"].values():
            if a["account_id"] and (a["tipo"] in model.CONTACT_TYPES or a["tipo"] == "cambio_etapa"):
                por_cuenta[a["account_id"]].append(a["ts"])
        for deal, t0, _ in self.ann.get("leads", []):
            if t0 > L(self.fin, 20):
                continue
            hechos = [ts for ts in por_cuenta[deal["account_id"]] if ts >= t0]
            limite = self.deadline_truth(deal["owner_id"], t0) if self.has_api("business_deadline") else t0 + timedelta(hours=2)
            a_tiempo = bool(hechos) and min(hechos) <= limite
            estado = deal.get("lead_avisado")
            aviso = any(m["tipo"] == "lead_sla" and m.get("ref") == deal["id"] for m in c.outbox)
            corregido = bool(deal.get("corregido_por_sync"))
            if a_tiempo != (estado == "atendido") or (estado == "sin_atender" and not aviso) or (aviso and estado == "atendido" and not corregido):
                malos += 1
        self.metrics["leads_sla_avisos"] = sum(1 for m in c.outbox if m["tipo"] == "lead_sla")
        if malos:
            self.incident("LEAD-SLA", "media", "leads", "móvil", "Aviso de lead sin atender incorrecto (falta o sobra)", f"{malos} leads")

    def check_compliance(self):
        """Reglamento de IA / RGPD art. 22 / ISO: decisiones humanas, sin sanciones, seudónimos y dossier."""
        c, end = self.crm, L(self.fin, 19)
        alerts = [a for a in c.t["twin_alerts"].values() if a["tenant_id"] == self.A["id"]]
        for a in alerts[:5]:
            for mala in ("sancion", "despido", "comision"):
                try:
                    c.decide_twin_alert(self.dir, a["id"], mala, "", end)
                    self.incident("IA-DECISION-SANCION", "crítica", "legal", "pc", "El Twin permite registrar sanciones, despidos o comisiones (art. 22 RGPD)", mala)
                    break
                except CRMError:
                    pass
            c.decide_twin_alert(self.dir, a["id"], "coaching_1a1", "1:1 con reto a corto plazo", end)
        rep = c.team_report(self.dir, end)
        nombres = [u["nombre"] for u in c.t["users"].values() if u["tenant_id"] == self.A["id"]]
        if any(n in str(rep) for n in nombres):
            self.incident("SEUDONIMOS", "alta", "legal", "pc", "El informe agregado muestra nombres en lugar de códigos")
        if len({f["codigo"] for f in rep["filas"]}) != len(rep["filas"]):
            self.incident("SEUDONIMOS-COLISION", "media", "legal", "pc", "Dos comerciales comparten código")
        ex = c.twin_explanation(self.dir)
        if not any("emociones" in x for x in ex["datos_que_no_usa"]) or "nunca decide" not in ex["que_es"]:
            self.incident("IA-EXPLICACION", "media", "legal", "pc", "La explicación del Twin no informa de límites y supervisión humana")
        dos = c.compliance_dossier(self.dir, end)
        if alerts and dos["evidencias"]["decisiones_humanas_twin"] < min(5, len(alerts)):
            self.incident("IA-TRAZAS", "alta", "legal", "pc", "Las decisiones humanas sobre el Twin no quedan registradas")
        if not any(a["accion"].startswith("alta_usuario") for a in c.audit if a["tenant_id"] == self.A["id"]):
            self.incident("ISO-ACCESOS", "media", "seguridad", "pc", "No se registran altas de usuarios y permisos")
        self.metrics["decisiones_humanas_twin"] = dos["evidencias"]["decisiones_humanas_twin"]

    def check_screens(self):
        import json
        inv = json.loads((Path(__file__).parent / "pantallas.json").read_text())
        have = {(s["journey"], s["plataforma"]) for s in inv["pantallas"]}
        for j in inv["journeys"]:
            for plat in j["plataformas"]:
                if (j["id"], plat) not in have:
                    self.incident(f"UX-{j['id']}-{plat}", "baja", "ux", "pc" if plat == "pc" else "móvil",
                                  f"Pantalla sin diseñar: {j['nombre']} ({'PC' if plat == 'pc' else 'móvil'})")

    def report(self):
        sev_order = {"crítica": 0, "alta": 1, "media": 2, "baja": 3}
        incs = sorted(self.inc.values(), key=lambda i: (sev_order[i["severidad"]], i["id"]))
        lat = {k: round(statistics.quantiles(v, n=20)[18] * 1000, 2) for k, v in self.lat.items() if len(v) >= 20}
        m = dict(self.metrics)
        m["eventos"] = len(self.crm.t["events"])
        m["oportunidades"] = len(self.crm.t["deals"])
        m["actividades"] = len(self.crm.t["activities"])
        m["clientes"] = len(self.crm.t["accounts"])
        return {"ciclo": self.ciclo, "version_modelo": model.VERSION, "incidencias": incs,
                "resumen": Counter(i["severidad"] for i in incs), "metricas": m, "latencia_p95_ms": lat}
