# Ciclo 2 · Modelo v0.2

**Simulación:** año 2027 · mismas 3 empresas + **261 leads web** (también en fines de semana y vacaciones) · 39.686 acciones (23.788 móvil · 15.898 PC) · 1.863 mensajes de WhatsApp (1.068 confirmados con botón)

## Incidencias (0 críticas · 3 altas · 2 medias · 14 bajas)

| Sev. | Área | Incidencia | Diagnóstico |
|---|---|---|---|
| Alta | WhatsApp | Venta dictada aplicada a **otra oportunidad** de la misma cuenta | Real: con varias oportunidades abiertas se cerraba la más reciente |
| Alta | Twin | Falsas alarmas por vacaciones (4) | Real: seguimiento medido en días naturales, no laborables |
| Alta | Twin | Ruido estadístico (8) | Real: umbral fijo sin prueba de significación |
| Media | Datos | Duplicados sin aviso | **Artefacto del arnés** (probaba con un cliente sin CIF) → arnés corregido |
| Media | WhatsApp | 1 orden pendiente sin caducar | **Artefacto del arnés** (miraba antes del mantenimiento nocturno) → arnés corregido |

**Resuelto respecto al ciclo 1:** 12 de 15 altas. Interpretación de fechas y horas: **0 errores** en 1.642 citas dictadas (antes 588). Supresión RGPD, bajas, bandeja de clientes, duplicados, plantillas de WhatsApp y alarmas por canal preferido: OK.

## Correcciones → v0.3
- Venta por WhatsApp: si la cuenta tiene varias oportunidades abiertas, se elige la del importe dictado y, si hay duda, **se pregunta**.
- Twin: seguimiento a **5 días laborables efectivos**; el avance de etapa cuenta como seguimiento; alerta solo si la caída supera el umbral **y es estadísticamente significativa** (Poisson para conteos, binomial para porcentajes, p < 0,05) durante 5 días seguidos.
- Resultado en 4 años simulados: **precisión del Twin del 14% → 92%**, con detección de las desviaciones reales.

## Auditoría
- Seguridad: OK · RGPD: OK (supresión con anonimización) · WhatsApp/Meta: OK (plantillas fuera de 24 h) · AI Act: mejora clara (alertas justas y explicables).

## Comparativa con otros CRM
Cobertura: **33% → 56%**. Siguen faltando: importación, automatizaciones, secuencias de email, previsión de ventas, presupuestos, asistente IA, llamadas, app sin conexión.

## Mejoras propuestas e incorporadas en v0.3
1. **Tablero de equipo tipo Trello** (petición de dirección): plantillas *cazador → consultor → closer → granjero* y *calle ↔ backoffice*; solo se activa si la empresa trabaja en equipo; traspasos con nota de contexto y aviso; tarjeta sincronizada con la etapa.
2. **Automatizaciones** (7/7 CRM): SLA por columna con aviso al responsable y **lead web sin contactar en 2 h** (atendido / atendido tarde / sin atender).
