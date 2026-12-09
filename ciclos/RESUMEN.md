# Resumen de los 5 ciclos de uso anual · CRM Comercial DNA

Cada ciclo simula **un año completo (2027)** de uso en **PC y móvil** (web, PWA, WhatsApp texto/audio, sin conexión) de 3 empresas: Andalucía (premium, 1 directora + 8 comerciales), Distribuciones Norte (equipo cazador → consultor → closer → granjero) y Reformas Levante (calle ↔ backoffice).

| Ciclo | Versión | Críticas | Altas | Medias | Precisión Twin | Errores IA WhatsApp | Cobertura vs mercado |
|---|---|---|---|---|---|---|---|
| 1 | v0.1 | 0 | 15 | 4 | 14% | 35% de citas mal interpretadas | 33% |
| 2 | v0.2 | 0 | 3 | 2* | 52% → 92% | 0% | 56% |
| 3 | v0.3 | 0 | 1 | 2 + 1 legal | 86% | 0% | 61% |
| 4 | v0.4 | 0 | 1* | 1 | 100% | 0% | 72% |
| 5 | v0.5.1 | 0 | 0 | 0 | 100% (54/54 en 7 años) | 0% | 83% |
| 6 | v0.6.5 | **0** | **0** | **0** | **100%** | 0% | **100%** |

\* incluye artefactos del arnés detectados y corregidos (documentados en cada informe).

**Pruebas de mutación finales:** 16/16 fallos inyectados detectados (restando la línea base).
**Pendiente (severidad baja):** 26 pantallas por diseñar en el prototipo.

## Qué se ha incorporado en los 5 ciclos
- **v0.2:** intérprete de horas/fechas/importes, confirmación con botón y caducidad, bandeja de WhatsApp con clientes, bajas con reasignación de cartera, supresión RGPD, ausencias y festivos en el Twin, plantillas de WhatsApp fuera de 24 h, leads web con asignación, duplicados.
- **v0.3:** tablero de equipo tipo Trello (se activa solo con trabajo en equipo), automatizaciones (SLA por columna, leads en 2 h), Twin estadístico (significación + persistencia).
- **v0.4:** desconexión digital (LOPDGDD art. 88), SLA en horario laboral, importación con informe, previsión de ventas.
- **v0.5:** presupuestos con IVA, móvil sin conexión con conflictos, perfil de nueva incorporación desde el activo de venta, avatar para nuevo mando (equipo, zona, región, dirección comercial), selección de candidatos con informe DNA + entrevista humana.

- **v0.6:** paridad 100% (secuencias de email, asistente de IA, llamadas con grabación y resumen) + **agenda premium** (videollamada Meet/Teams/Zoom con «Unirse», recurrencias, reservas online, agenda de equipo con privacidad, conflictos, reprogramación, recordatorio al cliente) + **reasignación flexible** (a una persona, reparto equilibrado, manual, en espera, provincia al nuevo comercial) + **informe de traspaso** por cliente con hoja de ruta guiada por el Twin.

## Posicionamiento (decisión de dirección)
100% de las funciones del mercado. Diferenciales: **Twin digital**, **informes de conducta al responsable** y **avatar recomendado para selección**.

## Cómo reproducirlo
```
cd harness
python3 run.py <ciclo> [semilla]   # simula un año y escribe ciclos/ciclo-N/resultados.json
python3 bench.py                   # comparativa con otros CRM
python3 mutaciones.py              # pruebas de mutación
```
Las versiones del modelo de cada ciclo están en `harness/versiones/`.

- **v0.8–0.9 (ciclos 7–8):** presupuestos con marca blanca, rango por línea y valoración del superior, envío por email y seguimiento por modo de venta; prueba en vivo de 6 meses; auditoría: venta sin importe bloqueada (WhatsApp pregunta la cifra), Twin más rápido en desviaciones moderadas sin falsas alarmas (44/44 en 8 años), tope por mando con escalado, previsión aprendida. Primer CRM funcional para PC y móvil.
