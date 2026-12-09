"""Pruebas de la integración con Plaud (ejecutar: python3 pruebas/test_plaud.py desde la raíz)."""
import hashlib, hmac, json, os, sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
from crm.model import CRM, CRMError, PermissionDenied

UTC = timezone.utc
ok = 0
def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1

c = CRM(); now = datetime(2027, 3, 3, 9, tzinfo=UTC)
t = c.create_tenant("Equipo Andalucía", "premium", "+3490"); tid = t["id"]
d = c.add_user(tid, "Directora", "director", now, movil="+3461")
ter = c.add_territory(tid, "Cádiz")
u = c.add_user(tid, "Comercial Cádiz", "comercial", now, movil="+3462", manager_id=d["id"], territory_ids={ter["id"]})
otro = c.add_user(tid, "Comercial Sevilla", "comercial", now, movil="+3463", manager_id=d["id"], territory_ids={ter["id"]})
acc = c.create_account(u, "Ópticas Alcazaba", ter["id"], now)
con = c.create_contact(u, acc["id"], "Ana Romero", now) if hasattr(c, "create_contact") else None
ev = c.create_event(u, "Visita Ópticas Alcazaba", datetime(2027, 3, 3, 10), 60, now, contact_id=con["id"], tipo="visita")
SECRETO = "s3creto"
c.plaud_connect(d, SECRETO, {"plaud-ana-123": u["id"]})

def enviar(datos, secreto=SECRETO):
    cuerpo = json.dumps({"event": "audio_transcribe.completed", "data": datos}).encode()
    firma = hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return c.plaud_webhook(tid, cuerpo, "sha256=" + firma, now + timedelta(hours=3))

base = {"id": "rec-1", "owner": "plaud-ana-123", "start_time": "2027-03-03T09:05:00Z", "duration": 1800,
        "transcript": "Cliente: necesitamos 6 licencias…",
        "summary": {"text": "Quieren 6 licencias anuales; piden propuesta antes del viernes.",
                    "action_items": ["Enviar propuesta de 6 licencias", "Llamar el lunes"],
                    "sentiment": "positivo", "speaker_emotions": {"comercial": "nervioso"}, "tone_analysis": "tenso"}}
# 1. firma
try:
    enviar(base, secreto="otro"); check(False, "acepta firma falsa")
except CRMError:
    check(True, "")
n = enviar(base)
check(n is not None and n["estado"] == "pendiente_revision", "la nota queda pendiente de revisión")
check(enviar(base) is None, "reintento idempotente")
# 2. emociones fuera
check(not any(k in json.dumps(n["resumen"]).lower() for k in ("sentiment", "emotion", "tone")), "se guardan emociones o tono")
# 3. cliente por la cita de la agenda
check(n["account_id"] == acc["id"] and n["contact_id"] == con["id"], "no asocia el cliente de la cita")
# 4. nada en la ficha antes de revisar
check(not any(a["origen"] == "plaud" for a in c.t["activities"].values()), "escribe en la ficha sin revisión")
check(any(m["tipo"] == "plaud" and m["user_id"] == u["id"] for m in c.outbox), "no avisa al comercial")
# 5. solo el propio comercial revisa
try:
    c.confirm_plaud_note(otro, n["id"], now, True); check(False, "otro comercial revisa la nota")
except PermissionDenied:
    check(True, "")
r = c.confirm_plaud_note(u, n["id"], now + timedelta(hours=4), cliente_informado=True)
check(r["estado"] == "incorporada" and len(r["tareas"]) == 2, "no crea actividad y tareas")
check(any(a["origen"] == "plaud" and a["account_id"] == acc["id"] for a in c.t["activities"].values()), "actividad no registrada")
# 6. sin aviso al cliente: se descarta el contenido
n2 = enviar(dict(base, id="rec-2", start_time="2027-03-03T15:00:00Z"))
check(n2["account_id"] is None, "asocia cliente sin cita")
r2 = c.confirm_plaud_note(u, n2["id"], now, cliente_informado=False)
check(r2["estado"] == "descartada" and r2["transcripcion"] is None and r2["resumen"] is None, "guarda grabación sin aviso al cliente")
# 7. purga de la transcripción a 90 días
c.housekeeping(now + timedelta(days=91))
check(c.t["plaud_notes"][n["id"]]["transcripcion"] is None, "no purga la transcripción")
# 8. supresión RGPD
n3 = enviar(dict(base, id="rec-3"))
c.rgpd_erase_contact(d, con["id"], now + timedelta(days=1))
check(c.t["plaud_notes"][n3["id"]]["transcripcion"] is None, "la supresión RGPD no alcanza a Plaud")
# 9. cuenta Plaud sin usuario
try:
    enviar(dict(base, id="rec-4", owner="desconocido")); check(False, "acepta cuenta sin usuario")
except CRMError:
    check(True, "")
print(f"Plaud: {ok} comprobaciones superadas")
