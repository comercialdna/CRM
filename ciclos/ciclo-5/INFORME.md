# Ciclo 5 · Modelo v0.5.1 (presupuestos, sin conexión, perfil de incorporación, avatar de mando, selección)

**Simulación:** año 2027 · 29.365 acciones (17.743 móvil · 11.622 PC) · **744 acciones sin cobertura** en Jaén y Almería, 71 sincronizaciones, 30 conflictos inyectados · 100 presupuestos · 244 leads web · 1.324 mensajes de WhatsApp · 810 traspasos de equipo · proceso de selección para Huelva con 9 candidatos

## Incidencias encontradas durante el ciclo y resueltas (→ v0.5.1)

| Sev. | Área | Incidencia | Diagnóstico |
|---|---|---|---|
| Media | Leads + móvil | Lead atendido sin cobertura a las 9:46 marcado «sin atender» a las 10:00 y nunca rectificado | Real, **interacción entre dos funciones nuevas** → al sincronizar se reevalúa el SLA con la hora real y se rectifica el aviso |
| Alta | Twin | Precisión del 78% en 1 de 5 semillas | 1 alerta legítima por arrastre de un indicador de estado (ajustada la verdad del arnés) + 1 por azar → significación endurecida a **p < 0,01** (se evalúan 4 indicadores a diario) |
| — | Arnés | Una mutación (sobrescritura sin control de versiones) no se detectaba | **Debilidad del arnés**: el conflicto inyectado cerraba la oportunidad y lo frenaba otra regla → ahora se mueve a una etapa abierta y solo la versión lo detecta |
| — | Arnés | «Sí» escrito 3 días después confirmaba la orden más reciente | Comportamiento correcto del CRM; quien confirma algo antiguo usa el botón de ese mensaje → arnés ajustado |

## Resultado final del ciclo (v0.5.1)
**0 críticas · 0 altas · 0 medias** · 20 pantallas pendientes de diseño (baja)

- Twin: **54/54 alertas correctas en 7 años simulados** (semillas 12–18), ninguna desviación real sin detectar.
- Sin conexión: 0 acciones perdidas, todas con su hora real, **30/30 conflictos detectados** sin sobrescribir.
- Presupuestos: importes e IVA exactos al céntimo y numeración sin huecos.
- Perfil de incorporación: detecta Huelva vacante y la carencia del equipo (seguimiento → Consultor). En el equipo de Norte detecta el **closer saturado** (41 tarjetas fuera de SLA por persona).
- Avatar de mando: analiza exactamente a las personas bajo su paraguas (equipo, zona oriental, región), diferencia los 4 niveles y un responsable no ve perfiles fuera de su equipo.
- Selección: candidato sin consentimiento excluido, **gemelos de DNA con distinto sexo, edad y nacionalidad obtienen la misma puntuación**, atributos protegidos descartados, sin ranking final antes de la entrevista, decisión humana justificada (puede elegir al 2.º del ranking) y datos de no seleccionados suprimidos a los 30 días.
- **Pruebas de mutación: 10/10** fallos inyectados detectados.

## Auditoría final
Seguridad OK · RGPD OK (minimización, supresión, retención) · **AI Act OK** (Twin y selección con supervisión humana, explicabilidad y sin atributos protegidos) · LOPDGDD art. 88 OK · WhatsApp/Meta OK.

## Comparativa: 72% → 83%
Faltan: secuencias de email (5/7), asistente IA sobre datos (4/7) y llamadas con grabación (3/7, Fase 2).
**Diferenciales propios (11):** perfil DNA, Twin, OKR, KR automáticos, WhatsApp por audio con confirmación, tablero de equipo, perfil de incorporación, avatar de mando, selección con DNA, desconexión digital.
