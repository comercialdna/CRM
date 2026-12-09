# Ciclo 1 · Modelo v0.1 (especificación tal cual)

**Simulación:** año 2027 completo · 3 empresas (Andalucía premium, Norte pro→básico, Levante básico) · 16 usuarios
**Volumen:** 37.772 acciones (22.827 móvil · 14.945 PC) · 1.674 mensajes de WhatsApp · 1.574 clientes · 1.730 oportunidades · 33.171 actividades · 1.595 citas

> Antes de dar el ciclo por bueno se corrigieron 3 defectos **del propio arnés** (reloj no monótono dentro del día, clientes sin próxima acción y acciones planificadas para un usuario dado de baja). No cuentan como fallos del CRM.

## Incidencias (0 críticas · 15 altas · 4 medias · 14 bajas)

| Sev. | Área | Canal | Incidencia | Ocurrencias / ejemplo |
|---|---|---|---|---|
| Alta | IA | Móvil | Hora mal interpretada: «a las 5» o «de la tarde» → 05:00 | 511 · «mañana a las 5 de la tarde» → 05:00 |
| Alta | IA | Móvil | Fecha mal interpretada: «el jueves» dicho un jueves → hoy | 77 |
| Alta | IA | Móvil | Cierre no detectado con importes «12 mil» o con decimales | 19 |
| Alta | WhatsApp | Móvil | Venta confirmada que no queda como ganada | 20 |
| Alta | WhatsApp | Móvil | Órdenes confirmadas días después sin caducar | 76 |
| Alta | WhatsApp | Móvil | El «Sí» confirma otra orden distinta | 17 |
| Alta | WhatsApp | Móvil | Un segundo «Sí» confirma una orden antigua abandonada | 43 |
| Alta | WhatsApp | Móvil | Audio en plan sin audios: excepción y sin respuesta | 192 |
| Alta | WhatsApp | Móvil | Mensajes de clientes perdidos («Número no registrado») | 122 |
| Alta | Agenda | Móvil | Citas creadas en el pasado sin aviso | 156 citas |
| Alta | Equipo | PC | Baja de comercial: cartera huérfana | 30 oport. · 42 tareas |
| Alta | Legal | PC | No existe la supresión RGPD de contactos | — |
| Alta | Twin | PC | Alertas falsas por vacaciones | 19 |
| Alta | Twin | PC | Alertas falsas en la incorporación | 20 |
| Alta | Twin | PC | Alertas por ruido estadístico | 27 · **precisión del Twin: 14%** |
| Media | Datos | Ambos | Clientes duplicados (mismo CIF) sin aviso | — |
| Media | Agenda | Móvil | No se puede elegir el canal de las alarmas | — |
| Media | OKR | Ambos | KR «Clientes nuevos» cuenta clientes que repiten | 33 trimestres-KR |
| Media | WhatsApp | Móvil | Órdenes abandonadas pendientes para siempre | 79 |
| Baja | UX | PC/Móvil | 14 pantallas sin diseñar | — |

**Lo que funcionó:** 1.004 pruebas de seguridad sin fallos (territorio, multiempresa, roles), alarmas puntuales con cambio de hora (DST), móvil dado de baja bloqueado, informes del Twin puntuales, las 3 desviaciones reales detectadas.

## Correcciones → v0.2
- Intérprete: convención comercial de horas (1–7 = tarde salvo «de la mañana»), «de la tarde/noche», día de la semana = próxima ocurrencia, importes «N mil» y «1.250,50».
- Confirmación con **botón ligado a la orden**; «Sí» escrito solo vale para la última orden y si tiene < 30 min; una orden nueva sustituye a las pendientes; **caducidad a las 24 h**; nunca se crean citas en el pasado.
- Audio en plan básico → respuesta amable («escríbemelo»).
- **Bandeja de WhatsApp con clientes**: los mensajes de no usuarios van a la bandeja del propietario del cliente.
- **Baja con reasignación obligatoria** de cartera (oportunidades, tareas, citas, clientes) + `reasignar cartera` al nuevo comercial.
- **Supresión RGPD** con anonimización y auditoría.
- Twin: **ausencias y festivos**, días laborables efectivos, rampa de 30 días, muestra mínima y persistencia.
- KR «Clientes nuevos» = primera compra de la cuenta en el periodo.
- Preferencia de canal de alarmas por usuario + **plantillas de WhatsApp** fuera de la ventana de 24 h (norma de Meta).

## Auditoría
- **Seguridad:** OK (0 fugas en 1.004 pruebas).
- **RGPD:** no conforme (sin supresión) → corregido en v0.2.
- **AI Act:** supervisión humana OK (nada se escribe sin confirmar), pero las alertas injustas del Twin (86% falsas) eran un riesgo serio para trabajadores → corregido.
- **Normativa WhatsApp (Meta):** no conforme (mensajes fuera de ventana sin plantilla) → corregido.

## Comparativa con otros CRM
Cobertura de funciones de mercado: **33%** · diferenciales propios: perfil DNA, Twin, OKR, KR automáticos, WhatsApp por audio con confirmación.

## Mejoras propuestas e incorporadas en v0.2
1. Bandeja de WhatsApp con clientes (4/7 CRM la tienen) · 2. Detección de duplicados (4/7) · 3. Captura de leads web con asignación por provincia y ausencias (6/7) · 4. Supresión RGPD (4/7).
