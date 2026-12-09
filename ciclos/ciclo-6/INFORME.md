# Ciclo 6 · Modelo v0.6.5 (paridad 100% + agenda premium + reasignación flexible + informe de traspaso)

**Simulación:** año 2027 · 30.230 acciones (18.323 móvil · 11.907 PC) · **2.328 citas** (1:1 semanales con videollamada todo el año, 739 reservas de clientes) · 1.171 llamadas con aviso legal · 639 emails de secuencia · 1.004 preguntas al asistente de IA · 50 pruebas de botón de WhatsApp · baja de Huelva repartida entre Sevilla y Cádiz con **informe de traspaso por cliente**

## Incidencias encontradas durante el ciclo y resueltas (v0.6 → v0.6.5)

| Sev. | Área | Incidencia | Diagnóstico y corrección |
|---|---|---|---|
| Alta | Agenda | Reuniones heredadas conservaban la **sala de Meet del empleado dado de baja** | Real (seguridad y continuidad): al reasignar se regenera la videollamada con la cuenta del nuevo responsable y se envía el nuevo enlace al cliente |
| Media | Agenda | Cliente dado de baja del marketing **sin recordatorio de su cita** | Real: el recordatorio es **transaccional** (LSSI-CE) y se envía igualmente |
| Alta | Twin | Alertas al nuevo comercial por **oportunidades heredadas o importadas** sin próxima acción | Real (justicia): 30 días de gracia para lo heredado + **tarea de revisión** automática en cada oportunidad importada |
| — | Arnés | 3 mutaciones no detectadas (botón ignorado, grabar sin consentimiento, reparto que parte clientes) | Huecos del arnés **cerrados**: prueba explícita de botón, verdad del consentimiento y comprobación de la agrupación por cliente |
| — | Arnés | La puntuación de mutaciones no restaba la línea base | Corregido: ahora solo cuenta lo nuevo que aparece al mutar |
| Media | Calidad | Hoja de ruta con compromisos repetidos | Revisión manual: compromisos únicos y solo de los últimos 60 días |

## Resultado final (v0.6.5)
**0 críticas · 0 altas · 0 medias** · 26 pantallas pendientes de diseño (baja) · **Mutaciones: 16/16** · **Cobertura de mercado: 100%**

- Agenda premium: 1:1 recurrentes con la misma hora local todo el año (cambio de hora incluido) y aviso cuando el invitado está de vacaciones. Videollamada de Meet, Teams o Zoom según el usuario, con **«Unirse» en cada recordatorio**. 739 reservas sin un solo hueco inválido ni dobles reservas. La agenda del equipo muestra solo ocupado/libre a los compañeros. Las reprogramaciones avisan solo a la hora nueva, y el recordatorio al cliente sale 24 h antes por WhatsApp con plantilla o por email.
- Llamadas: aviso legal siempre, grabación solo con consentimiento, resumen y compromisos en la ficha, purga a los 90 días y sin análisis de emociones.
- Secuencias de email: solo en horario laboral, se cortan al responder o darse de baja, con enlace de baja y personalizadas.
- Asistente de IA: cifras idénticas a las reales y **nunca revela datos de otra provincia**.
- Reasignación: reparto equilibrado sin partir clientes, reparto manual con vista previa que no toca datos, cartera en espera, provincia completa al nuevo comercial e **informe de traspaso** por cliente (historial resumido + hoja de ruta según el Twin del comercial anterior), privado para quien lo recibe y la dirección.

## Limitación conocida (decisión pendiente)
Con el criterio conservador del Twin (p < 0,01), una desviación **moderada** (~15%) puede tardar hasta 4 meses en confirmarse (1 de cada 5 años simulados). A cambio, **0 alertas injustas**. Opción: sensibilidad configurable por empresa (conservadora / equilibrada).
