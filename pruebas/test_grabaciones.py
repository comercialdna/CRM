"""Pruebas de «Grabar reunión» y «Grabar videollamada» (python3 pruebas/test_grabaciones.py)."""
import os, sys, json
from datetime import datetime, timedelta, timezone, date
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
from crm.model import CRM, CRMError, PermissionDenied

UTC = timezone.utc
ok = 0
def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1

c = CRM(); now = datetime(2027, 3, 3, 8, tzinfo=UTC)   # miércoles
t = c.create_tenant("Equipo Andalucía", "premium", "+3490"); tid = t["id"]
d = c.add_user(tid, "Directora", "director", now, movil="+3461")
ter = c.add_territory(tid, "Cádiz")
u = c.add_user(tid, "Comercial Cádiz", "comercial", now, movil="+3462", manager_id=d["id"], territory_ids={ter["id"]})
otro = c.add_user(tid, "Comercial Sevilla", "comercial", now, movil="+3463", manager_id=d["id"], territory_ids={ter["id"]})
acc = c.create_account(u, "Ópticas Alcazaba", ter["id"], now)
con = c.create_contact(u, acc["id"], "Ana Romero", now)
deal = c.create_deal(u, acc["id"], 5000, now)
ev = c.create_event(u, "Visita Ópticas Alcazaba", datetime(2027, 3, 3, 10), 60, now, contact_id=con["id"], tipo="visita")

# 1. sin aviso no se graba; modos y fuentes válidos
for args in (("presencial", "microfono", False), ("presencial", "pestana", True), ("videollamada", "microfono", True)):
    try:
        c.start_recording(u, args[0], args[1], now, args[2], event_id=ev["id"]); check(False, f"graba con {args}")
    except CRMError:
        check(True, "")
r = c.start_recording(u, "presencial", "microfono", now + timedelta(hours=1), True, event_id=ev["id"])
check(r["account_id"] == acc["id"] and r["contact_id"] == con["id"], "no toma el cliente de la cita")
try:
    c.start_recording(u, "presencial", "microfono", now, True); check(False, "dos grabaciones a la vez")
except CRMError:
    check(True, "")
try:
    c.stop_recording(otro, r["id"], now, "x"); check(False, "otro para la grabación")
except PermissionDenied:
    check(True, "")
c.stop_recording(u, r["id"], now + timedelta(hours=6), "s3://eu/audio1")
check(r["duracion_s"] == 3 * 3600, "no respeta la duración máxima")
segs = [
    {"hablante": "cliente", "texto": "Necesitamos 6 licencias anuales y la formación para el equipo. El presupuesto máximo son 7.500 euros.", "emocion": "tenso"},
    {"hablante": "comercial", "texto": "Perfecto. Te envío la propuesta el viernes con las 6 licencias. Acordamos empezar en abril si la dirección lo aprueba."},
    {"hablante": "cliente", "texto": "Lo hablo con el director financiero y os decimos algo. Nos vemos el jueves a las 12 para cerrarlo.", "sentiment": "positivo"},
]
c.transcription_done(r["id"], segs, now + timedelta(hours=7))
check(r["audio"] is None and r["audio_borrado"], "el audio no se borra tras transcribir")
check(r["estado"] == "pendiente_revision", "no queda pendiente de revisión")
check(not any(k in json.dumps(r["transcripcion"] + [r["extraccion"]], default=str).lower() for k in ("emocion", "sentiment")), "guarda emociones")
ex = r["extraccion"]
check(any("Acordamos" in x for x in ex["conclusiones"]), "no saca conclusiones")
check(any(p["responsable"] == "comercial" and p["fecha"] == date(2027, 3, 5) for p in ex["pendientes"]), "pendiente del comercial sin fecha correcta")
check(any(p["responsable"] == "cliente" for p in ex["pendientes"]), "no detecta pendientes del cliente")
check(7500.0 in ex["importes"], "no detecta el importe")
check(any(x["fecha"] == date(2027, 3, 4) and x["hora"] == 12 for x in ex["proximas_citas"]), "no detecta la próxima cita")
check(not any(a["origen"] == "grabacion" for a in c.t["activities"].values()), "escribe antes de revisar")
try:
    c.confirm_recording(otro, r["id"], now); check(False, "otro revisa")
except PermissionDenied:
    check(True, "")
res = c.confirm_recording(u, r["id"], now + timedelta(hours=8), aplicar_importe={"deal_id": deal["id"], "importe": 7500})
check(res["estado"] == "incorporada" and len(res["tareas"]) == len(ex["pendientes"]) and len(res["citas"]) == 1, "no crea tareas y citas")
check(c.t["deals"][deal["id"]]["importe"] == 7500, "no aplica el importe elegido")
check(any(a["origen"] == "grabacion" and "Conclusiones" in a["resumen"] for a in c.t["activities"].values()), "actividad sin conclusiones")

# 2. videollamada con transcripción oficial de la plataforma (sin audio en el CRM)
ev2 = c.create_event(u, "Demo Teams", datetime(2027, 3, 8, 16), 45, now, contact_id=con["id"], tipo="reunion")
r2 = c.import_platform_transcript(u, "teams", ev2["id"], [{"hablante": "comercial", "texto": "Me comprometo a preparar la demo el lunes."}], now)
check(r2["modo"] == "videollamada" and r2["audio"] is None and r2["aviso"]["chat"], "videollamada sin aviso en el chat o con audio")
try:
    c.start_recording(u, "videollamada", "plataforma", now, True, plataforma="skype"); check(False, "plataforma no soportada")
except CRMError:
    check(True, "")
c.discard_recording(u, r2["id"], now)
check(r2["transcripcion"] is None and r2["estado"] == "descartada", "descartar no borra")

# 3. retención y supresión
c.housekeeping(now + timedelta(days=95))
check(r["transcripcion"] is None, "no purga la transcripción a 90 días")
r3 = c.start_recording(u, "videollamada", "pestana", now + timedelta(days=96), True, event_id=ev2["id"])
c.stop_recording(u, r3["id"], now + timedelta(days=96, hours=1), "s3://eu/a3")
c.transcription_done(r3["id"], [{"hablante": "cliente", "texto": "Os enviaremos los datos el lunes."}], now + timedelta(days=96, hours=2))
c.rgpd_erase_contact(d, con["id"], now + timedelta(days=97))
check(r3["transcripcion"] is None and r3["extraccion"] is None, "la supresión RGPD no alcanza a las grabaciones")
print(f"Grabaciones: {ok} comprobaciones superadas")

# 4. recordatorio de la agenda: recuerda grabar
c2 = CRM(); n0 = datetime(2027, 3, 1, 8, tzinfo=UTC)
t2 = c2.create_tenant("T2", "premium", "+3499"); ter2 = c2.add_territory(t2["id"], "Málaga")
dir2 = c2.add_user(t2["id"], "Dir", "director", n0, movil="+3471")
v = c2.add_user(t2["id"], "Comercial Málaga", "comercial", n0, movil="+3472", manager_id=dir2["id"], territory_ids={ter2["id"]})
a2 = c2.create_account(v, "Clínica Ruiz", ter2["id"], n0)
k1 = c2.create_contact(v, a2["id"], "Luis Ruiz", n0); k1["email"] = "luis@clinica.example"
k2 = c2.create_contact(v, a2["id"], "Marta Gil", n0); k2["email"] = "marta@clinica.example"
k3 = c2.create_contact(v, a2["id"], "Pedro Sanz", n0); k3["email"] = "pedro@clinica.example"
e = c2.create_event(v, "Visita Clínica Ruiz", datetime(2027, 3, 2, 10), 60, n0, contact_id=k1["id"], tipo="visita",
                    invitados=["director.medico@clinica.example"])
c2.run_alarms(datetime(2027, 3, 2, 9, 50, tzinfo=UTC))
check(any("grabar" in m["texto"] for m in c2.outbox if m["tipo"] == "alarma"), "el recordatorio no recuerda grabar")
tk = c2.create_event(v, "Preparar catálogo", datetime(2027, 3, 2, 12), 15, n0, tipo="tarea")
c2.run_alarms(datetime(2027, 3, 2, 11, 50, tzinfo=UTC))
check(not any("grabar" in m["texto"] and "catálogo" in m["texto"] for m in c2.outbox), "recuerda grabar en una tarea")

# 5. resumen a todos los asistentes del cliente
g = c2.start_recording(v, "presencial", "microfono", datetime(2027, 3, 2, 9, tzinfo=UTC), True, event_id=e["id"], asistentes_ids=[k2["id"], k3["id"]])
check(len(g["asistentes"]) == 4, "no recoge a todos los asistentes (contacto, añadidos e invitado externo)")
c2.stop_recording(v, g["id"], datetime(2027, 3, 2, 10, tzinfo=UTC), "s3://eu/g")
c2.transcription_done(g["id"], [{"hablante": "comercial", "texto": "Acordamos una prueba de 30 días. Te envío el contrato el viernes."},
                                {"hablante": "cliente", "texto": "Lo hablo con gerencia. El presupuesto interno es de 9.000 euros."}], datetime(2027, 3, 2, 11, tzinfo=UTC))
k3["suprimido"] = datetime(2027, 3, 2, tzinfo=UTC)  # ejerció la supresión: no se le envía
res = c2.confirm_recording(v, g["id"], datetime(2027, 3, 2, 12, tzinfo=UTC), destinatarios=None)
mails = [m for m in c2.outbox if m["tipo"] == "resumen_reunion"]
check(sorted(m["email"] for m in mails) == sorted(["luis@clinica.example", "marta@clinica.example", "director.medico@clinica.example"]),
      f"destinatarios del resumen incorrectos: {[m['email'] for m in mails]}")
cuerpo = mails[0]["texto"]
check("Acuerdos" in cuerpo and "Próximos pasos" in cuerpo and "prueba de 30 días" in cuerpo, "el resumen al cliente no lleva acuerdos y próximos pasos")
check("9.000" not in cuerpo and "presupuesto interno" not in cuerpo, "el resumen al cliente incluye frases que no son acuerdos ni pasos")
check(any(a["origen"] == "grabacion" and a["tipo"] == "email" for a in c2.t["activities"].values()), "el envío no queda en el historial")
# el comercial puede quitar destinatarios
g2 = c2.start_recording(v, "presencial", "microfono", datetime(2027, 3, 3, 9, tzinfo=UTC), True, event_id=e["id"], asistentes_ids=[k2["id"]])
c2.stop_recording(v, g2["id"], datetime(2027, 3, 3, 10, tzinfo=UTC), "x")
c2.transcription_done(g2["id"], [{"hablante": "comercial", "texto": "Acordamos seguir."}], datetime(2027, 3, 3, 10, tzinfo=UTC))
antes = len([m for m in c2.outbox if m["tipo"] == "resumen_reunion"])
c2.confirm_recording(v, g2["id"], datetime(2027, 3, 3, 11, tzinfo=UTC), destinatarios=[k2["id"]])
check(len([m for m in c2.outbox if m["tipo"] == "resumen_reunion"]) - antes == 1, "no respeta los destinatarios elegidos")
print(f"Grabaciones con recordatorio y resumen al cliente: {ok} comprobaciones superadas")

# 6. el resumen queda como documento del cliente, adjunto a su tarjeta del tablero de equipo
c3 = CRM(); n3 = datetime(2027, 3, 1, 8, tzinfo=UTC)
t3 = c3.create_tenant("Distribuciones Norte", "premium", "+3488"); ter3 = c3.add_territory(t3["id"], "Bizkaia")
jefe = c3.add_user(t3["id"], "Jefa", "director", n3, movil="+3481")
caz = c3.add_user(t3["id"], "Cazador", "comercial", n3, movil="+3482", manager_id=jefe["id"], territory_ids={ter3["id"]})
clo = c3.add_user(t3["id"], "Closer", "comercial", n3, movil="+3483", manager_id=jefe["id"], territory_ids={ter3["id"]})
c3.set_team(jefe, "ciclo_completo", {caz["id"]: "cazador", clo["id"]: "closer"})
a3 = c3.create_account(caz, "Ferretería Ibaia", ter3["id"], n3)
k = c3.create_contact(caz, a3["id"], "Iker", n3); k["email"] = "iker@ibaia.example"
dl3 = c3.create_deal(caz, a3["id"], 6000, n3)
c3.move_deal(caz, dl3["id"], "contactado", n3)
card = next(x for x in c3.t["cards"].values() if x["deal_id"] == dl3["id"])
e3 = c3.create_event(caz, "Visita Ibaia", datetime(2027, 3, 2, 10), 60, n3, contact_id=k["id"], tipo="visita")
g3 = c3.start_recording(caz, "presencial", "microfono", datetime(2027, 3, 2, 9, tzinfo=UTC), True, event_id=e3["id"])
c3.stop_recording(caz, g3["id"], datetime(2027, 3, 2, 10, tzinfo=UTC), "x")
c3.transcription_done(g3["id"], [{"hablante": "comercial", "texto": "Acordamos una demo. Te envío el dossier el viernes."}], datetime(2027, 3, 2, 10, tzinfo=UTC))
c3.confirm_recording(caz, g3["id"], datetime(2027, 3, 2, 11, tzinfo=UTC))
docs = c3.client_documents(caz, a3["id"])
check(len(docs) == 1 and "Próximos pasos" in docs[0]["contenido"], "el resumen no queda como documento del cliente")
check(docs[0]["id"] in card.get("adjuntos", []), "el resumen no se adjunta a la tarjeta del tablero")
c3.move_deal(caz, dl3["id"], "propuesta", datetime(2027, 3, 3, 9, tzinfo=UTC))
check(card["asignado"] == clo["id"] and docs[0]["id"] in card["adjuntos"], "el closer no recibe la tarjeta con el resumen")
check(len(c3.client_documents(clo, a3["id"])) == 1, "el closer no puede leer el resumen del cliente")
print(f"Grabaciones + tablero: {ok} comprobaciones superadas")
