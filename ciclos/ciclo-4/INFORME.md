# Ciclo 4 · Modelo v0.4 (desconexión, importación, previsión)

**Simulación:** año 2027 arrancando con **importación del histórico 2026** (280 clientes, 717 actividades, con 2 duplicados y 3 filas erróneas a propósito) · 267 leads web · 29.993 acciones (17.899 móvil · 12.094 PC) · 1.351 mensajes de WhatsApp · 873 traspasos

## Incidencias (0 críticas · 1 alta · 1 media)

| Sev. | Área | Incidencia | Diagnóstico |
|---|---|---|---|
| Alta | Previsión | La previsión de dirección no coincide con la suma de los comerciales | **Artefacto del arnés**: el 30/06 Huelva queda vacante y su cartera pasa a dirección. Es correcto que solo la vea dirección → la comprobación pasa a ser un cálculo independiente por territorio |
| Media | Leads | 1 lead de domingo con el vencimiento 7 min tarde | Real: el cálculo del horario laboral avanzaba en saltos de 15 min y arrastraba el desfase. **Corregido (v0.4.1)**: salta exactamente al inicio de la jornada |

## Resultados destacados
- **Twin: precisión 100%, ninguna desviación real sin detectar** (ciclo 1: 14%).
- **0 avisos fuera de horario** (ciclo 3: 262).
- Importación: 280 clientes, 2 duplicados y 3 errores informados, todo exacto.
- Previsión de ventas: error medio del **21%** frente a lo realmente cerrado en el trimestre siguiente.
- Con la v0.4.1, **3 años simulados con semillas distintas sin ninguna incidencia** crítica, alta ni media.

## Auditoría
Seguridad OK (1.004 pruebas) · RGPD OK · AI Act OK · LOPDGDD art. 88 OK · WhatsApp/Meta OK.

## Comparativa: 61% → 72%
Faltan: secuencias de email (5/7), presupuestos (4/7), asistente IA (4/7), llamadas con grabación (3/7, previsto en Fase 2), app sin conexión (3/7).

## Mejoras incorporadas en v0.5
1. **Presupuestos** con numeración correlativa, IVA y aceptación que cierra la oportunidad (4/7).
2. **Modo sin conexión en el móvil**: cola local, sincronización con hora real y detección de conflictos (3/7). Clave para comerciales en zonas rurales de Jaén o Almería.
