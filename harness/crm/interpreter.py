"""Intérprete de mensajes de WhatsApp (texto o transcripción de audio).

En producción esta pieza la hace un LLM con salida estructurada; aquí es un
intérprete determinista que produce exactamente la misma estructura de acciones
para poder probar el resto del flujo (resolución de fechas, ambigüedades,
confirmación, ejecución, permisos).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
NAME = r"([A-ZÁÉÍÓÚÑ][\wáéíóúñ]+(?: (?:de |del )?[A-ZÁÉÍÓÚÑ][\wáéíóúñ]+)*)"

RE_EVENT = re.compile(
    r"(llamada|reuni[oó]n|visita) (?:con|a) " + NAME +
    r" (hoy|mañana|el (\d{1,2})|el (lunes|martes|miércoles|jueves|viernes|sábado|domingo))"
    r" a las (\d{1,2})(?::(\d{2})| y (media|cuarto))?(?: de la (mañana|tarde|noche))?", re.I)
RE_WON = re.compile(r"cerrado con " + NAME + r" por ([\d\.,]+)(?: ?(mil))? ?(?:euros|€)", re.I)
RE_WON_SIN = re.compile(r"cerrado con " + NAME + r"(?! por [\d\.,]+)", re.I)  # cierre dictado sin importe
RE_ASK = re.compile(r"me piden? (?:el |la |los |las |un |una )?([\wáéíóúñ ]+)", re.I)


def resolve_day(today: date, word: str, n: str | None, wd: str | None) -> date:
    word = word.lower()
    if word == "hoy":
        return today
    if word == "mañana":
        return today + timedelta(days=1)
    if wd:
        delta = (DIAS.index(wd.lower()) - today.weekday()) % 7
        return today + timedelta(days=delta or 7)  # «el jueves» dicho en jueves = el de la próxima semana
    d = int(n)
    y, m = today.year, today.month
    if d < today.day:
        m += 1
        if m > 12:
            y, m = y + 1, 1
    while True:
        try:
            return date(y, m, d)
        except ValueError:
            m += 1
            if m > 12:
                y, m = y + 1, 1


def parse_amount(s: str, mil: str | None = None) -> float:
    s = s.strip(".,")
    if "," in s:  # formato español: 1.250,50
        s = s.replace(".", "").replace(",", ".")
    else:
        s = s.replace(".", "")
    v = float(s)
    return v * 1000 if mil else v


def resolve_hour(h: int, franja: str | None) -> int:
    """Convención comercial: «a las 5» = 17:00 salvo que se diga «de la mañana»."""
    if franja in ("tarde", "noche"):
        return h + 12 if h < 12 else h
    if franja == "mañana":
        return h
    return h + 12 if 1 <= h <= 7 else h


def _match_contacts(crm, user, nombre):
    return [c for c in crm.visible_contacts(user) if c["nombre"].casefold() == nombre.casefold()]


def _match_accounts(crm, user, nombre):
    return [a for a in crm.visible_accounts(user) if a["nombre"].casefold() == nombre.strip().casefold()]


def interpret(crm, user, text, now):
    tz = crm.tz(user["tenant_id"])
    today = now.astimezone(tz).date()
    acciones, ultima_cuenta = [], None
    for m in RE_EVENT.finditer(text):
        tipo, nombre, word, n, wd, hh, mm, frac, franja = m.groups()
        dia = resolve_day(today, word, n, wd)
        minute = int(mm) if mm else (30 if frac == "media" else 15 if frac == "cuarto" else 0)
        inicio = datetime.combine(dia, time(resolve_hour(int(hh), franja and franja.lower()), minute))
        cands = _match_contacts(crm, user, nombre)
        a = {"tipo": "evento", "subtipo": tipo.lower().replace("ó", "o"), "nombre": nombre, "inicio": inicio,
             "contact_id": cands[0]["id"] if len(cands) == 1 else None}
        if len(cands) > 1:
            a["candidatos"] = [{"id": c["id"], "etiqueta": f"{c['nombre']} ({crm.t['accounts'][c['account_id']]['nombre']})"}
                               for c in cands]
        if len(cands) == 1:
            ultima_cuenta = cands[0]["account_id"]
        if inicio.replace(tzinfo=tz) < now.astimezone(tz):
            a["en_pasado"] = True
        acciones.append(a)
    for m in RE_WON.finditer(text):
        nombre, importe = m.group(1), parse_amount(m.group(2), m.group(3))
        if not importe or importe <= 0:  # sin importe no se cierra: se pregunta (antes quedaba ganada a 0 €)
            acciones.append({"tipo": "pregunta", "nombre": nombre,
                             "texto": f"Para cerrar la venta con {nombre} necesito el importe. Dímelo y la registro."})
            continue
        accs = _match_accounts(crm, user, nombre)
        a = {"tipo": "venta", "nombre": nombre, "importe": importe,
             "account_id": accs[0]["id"] if len(accs) == 1 else None, "deal_id": None}
        if len(accs) > 1:
            a["candidatos"] = [{"id": x["id"], "etiqueta": x["nombre"]} for x in accs]
        if len(accs) == 1:
            ultima_cuenta = accs[0]["id"]
            abiertas = [d for d in crm.t["deals"].values() if d["account_id"] == accs[0]["id"]
                        and d["stage"] not in ("ganada", "perdida")]
            if len(abiertas) == 1:
                a["deal_id"] = abiertas[0]["id"]
            elif len(abiertas) > 1:  # varias oportunidades abiertas: la del importe dictado, o preguntar
                exact = [d for d in abiertas if abs(d["importe"] - importe) <= max(1.0, 0.02 * importe)]
                if len(exact) == 1:
                    a["deal_id"] = exact[0]["id"]
                else:
                    a["candidatos_deal"] = True
                    a["candidatos"] = [{"id": d["id"], "etiqueta": f"{nombre} · {d['stage']} · {d['importe']:.0f} €", "deal": True}
                                       for d in sorted(abiertas, key=lambda d: d["id"])]
        acciones.append(a)
    con_importe = {m.start() for m in RE_WON.finditer(text)}
    for m in RE_WON_SIN.finditer(text):
        if m.start() not in con_importe:
            acciones.append({"tipo": "pregunta", "nombre": m.group(1),
                             "texto": f"Para cerrar la venta con {m.group(1)} necesito el importe. Dímelo y la registro."})
    for m in RE_ASK.finditer(text):
        acciones.append({"tipo": "tarea", "titulo": "Enviar " + m.group(1).strip(), "account_id": ultima_cuenta})
    return acciones


def apply_choice(a, cand):
    key = "contact_id" if a["tipo"] == "evento" else "deal_id" if cand.get("deal") else "account_id"
    a[key] = cand["id"]
    a.pop("candidatos", None)


def describe(a):
    if a["tipo"] == "evento":
        return f"{a['subtipo']} con {a['nombre']} el {a['inicio']:%d/%m %H:%M}"
    if a["tipo"] == "venta":
        return f"{a['nombre']} → ganada por {a['importe']:.2f} €"
    if a["tipo"] == "pregunta":
        return a["texto"]
    return f"tarea: {a['titulo']}"


def execute(crm, user, a, now, origen):
    if a["tipo"] == "evento":
        crm.create_event(user, f"{a['subtipo'].capitalize()} con {a['nombre']}", a["inicio"], 30, now,
                         contact_id=a["contact_id"], origen=origen, canales=None, tipo=a["subtipo"])
    elif a["tipo"] == "venta":
        if a["account_id"] is None:
            return
        if a.get("deal_id"):
            d = crm.t["deals"][a["deal_id"]]
        else:
            deals = [d for d in crm.t["deals"].values() if d["account_id"] == a["account_id"] and d["stage"] not in ("ganada", "perdida")]
            d = deals[0] if len(deals) == 1 else crm.create_deal(user, a["account_id"], a["importe"], now)
        crm.move_deal(user, d["id"], "ganada", now, importe=a["importe"], origen=origen)
    elif a["tipo"] == "tarea":
        crm.create_task(user, a["titulo"], (now + timedelta(days=1)).date(), now, account_id=a["account_id"], origen=origen)
