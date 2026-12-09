# Ciclo 3 · Modelo v0.3 (con tablero de equipo y automatizaciones)

**Simulación:** año 2027 · Andalucía sin equipo · **Distribuciones Norte en equipo** (cazador → consultor → closer → granjero) · **Reformas Levante** (calle ↔ backoffice) · 276 leads web · 29.326 acciones (17.340 móvil · 11.986 PC) · **885 traspasos** entre roles · 414 avisos de SLA

> Antes de cerrar el ciclo se corrigieron 2 defectos **del arnés**: nombres de lead repetidos al emparejar avisos y la «verdad» de atención basada en el contacto planificado en lugar del real.

## Incidencias (0 críticas · 1 alta · 2 medias + 1 hallazgo de auditoría)

| Sev. | Área | Incidencia | Diagnóstico |
|---|---|---|---|
| Alta | Twin | 1 alerta sin desviación prevista (visitas de Málaga) | En mayo hizo 7 visitas de 12,6 esperadas: bajada real por azar. Toda alerta estadística tiene falsos positivos → se pasa a medir **precisión ≥ 85%** |
| Media | Leads | 4 leads sin evaluar | Real: si el lead avanzaba de etapa antes de la comprobación horaria, la automatización lo ignoraba |
| Media | Twin | Desviación de seguimiento detectada 8 días tarde | Real: **arranque en frío**, el 1 de enero no hay propuestas en el embudo |
| **Auditoría** | Legal | **262 avisos** fuera de horario, en fin de semana o en vacaciones | Real: incumple el **derecho a la desconexión digital** (LOPDGDD art. 88) |

**Tablero de equipo:** 0 errores. No se activa en Andalucía, cada oportunidad tiene una única tarjeta en su columna, siempre asignada al rol correcto, y todos los traspasos llevan nota de contexto y aviso.

## Correcciones → v0.4
- **Política de desconexión:** los avisos no urgentes (SLA, leads, traspasos, informes, duplicados, bandeja) se retienen hasta el siguiente momento laborable del usuario. Las alarmas de citas propias siguen siendo inmediatas.
- **SLA en horario laboral:** las 2 h de un lead cuentan en horario laboral del comercial, no en horas naturales.
- El SLA de lead se evalúa aunque el lead avance de etapa (avanzar implica contacto).

## Auditoría
Seguridad OK · RGPD OK · AI Act OK · **LOPDGDD art. 88: no conforme → corregido** · WhatsApp/Meta OK.

## Comparativa: 56% → 61%
## Mejoras incorporadas en v0.4
1. **Importación** de clientes, oportunidades e histórico, con informe de duplicados y errores (7/7 CRM). Además resuelve el arranque en frío del Twin.
2. **Previsión de ventas** ponderada por etapa y respetando el alcance de cada usuario (4/7).
