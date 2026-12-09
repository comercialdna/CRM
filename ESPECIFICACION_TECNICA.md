# CRM Comercial DNA — Especificación técnica (Fase 1)

> Documento base para generar código. Versión 0.1 · diciembre 2026.
> Prototipo visual (PC y móvil): https://claude.ai/artifact/7smwL6QZt8cyvW6eBtjfC8

---

## 1. Visión

CRM multiempresa (SaaS) integrado en el ecosistema **plataforma Comercial DNA**.
Diferencial: un **Twin digital** por comercial que compara su actividad real con la conducta
esperada según su **informe Comercial DNA**, alineada con **OKR** de equipo e individuales, y
propone al responsable informes, alertas y acciones de coaching/motivación.

## 2. Decisiones cerradas

| # | Tema | Decisión |
|---|---|---|
| 1 | Producto | SaaS multiempresa dentro de Comercial DNA |
| 2 | Integración con la plataforma Comercial DNA | Módulo independiente · SSO (OIDC) · API |
| 3 | Usuarios | Por empresa, con roles; cada usuario con móvil vinculado |
| 4 | WhatsApp | Actualizar el CRM (texto/audio) + conversar con clientes. Cada empresa conecta su número (Comercial DNA = Tech Provider de Meta) |
| 5 | Calendario / correo | Google y Microsoft; cada empresa elige. Calendario propio con alarmas |
| 6 | Perfil DNA | API directa con la herramienta Comercial DNA (fuente de verdad) |
| 7 | Twin | Modo coaching: el comercial ve su versión; el responsable, alertas y propuestas. IA propone, humano decide |
| 8 | OKR | Objetivos de empresa/equipo → OKR individuales alineados; el Twin los usa como referencia |
| 9 | Planes | Por niveles (Básico / Pro / Premium) con funciones activables |
| 10 | Piloto | Equipo Andalucía + 1–2 clientes externos |
| 11 | Plazo Fase 1 | 2–3 meses |

## 3. Arquitectura

```
                ┌────────────────────────┐
                │  Plataforma Comercial DNA (3º)   │
                │  SSO OIDC · alta empr. │
                └──────────┬─────────────┘
                           │ OIDC + API
┌──────────────┐   ┌───────▼────────┐   ┌───────────────────────┐
│ Web / PWA    │◄─►│  API CRM       │◄─►│ PostgreSQL (RLS)      │
│ (PC y móvil) │   │  (Node/TS)     │   │ por tenant            │
└──────────────┘   └──┬───┬───┬────┘   └───────────────────────┘
                      │   │   │
        ┌─────────────┘   │   └──────────────┐
        ▼                 ▼                  ▼
┌──────────────┐  ┌───────────────┐  ┌──────────────────────┐
│ Colas/Workers│  │ Integraciones │  │ Herramienta DNA (API)│
│ (BullMQ)     │  │ WhatsApp Cloud│  │ perfil + webhooks    │
│ IA, alarmas, │  │ Google, MS365 │  └──────────────────────┘
│ Twin, sync   │  │ Telefonía(F2) │
└──────────────┘  └───────────────┘
```

**Stack propuesto**
- Frontend: Next.js (React, TypeScript), diseño responsive + PWA (instalable en móvil, notificaciones push).
- Backend: Node.js + TypeScript (NestJS), API REST + webhooks.
- Base de datos: PostgreSQL con **Row Level Security** por `tenant_id`.
- Colas y tareas programadas: Redis + BullMQ (alarmas, sincronización, IA, informes del Twin).
- Ficheros: almacenamiento S3 compatible en la UE (audios, adjuntos), cifrado.
- IA: transcripción de voz (modelo tipo Whisper) + LLM con salida estructurada/herramientas para interpretar mensajes.
- Hosting: región UE (datos en la UE por RGPD).
- Auth: OIDC (SSO con Comercial DNA). Mientras la plataforma no exista, proveedor OIDC propio (p. ej. Keycloak) intercambiable.

## 4. Multiempresa y roles

- Toda tabla de negocio lleva `tenant_id`; RLS impide leer otro tenant aunque haya un bug en la API.
- Roles por defecto (configurables por empresa):

| Rol | Alcance |
|---|---|
| `superadmin_comercialdna` | Panel de la plataforma Comercial DNA: empresas, planes, facturación |
| `admin_empresa` | Configuración, usuarios, integraciones, OKR de empresa |
| `director` | Todo su equipo/territorios; informes y alertas del Twin |
| `responsable` | Su equipo directo |
| `comercial` | Sus clientes/territorio; su versión coaching del Twin |

- Territorios: `territory` (p. ej. provincia) asignable a usuarios; permisos de lectura por territorio.

## 5. Modelo de datos (Fase 1)

```
tenants(id, nombre, plan, estado, ajustes_json, creado)
plans(id, codigo, nombre, limites_json, funciones_json)
users(id, tenant_id, nombre, email, movil_e164, rol, responsable_id, territory_ids[], dna_profile_id, activo)
territories(id, tenant_id, nombre, tipo)

accounts(id, tenant_id, nombre, cif, sector, provincia, municipio, owner_id, territory_id, origen, rgpd_consentimiento, creado)
contacts(id, tenant_id, account_id, nombre, cargo, telefono, email, whatsapp_optin)
pipelines(id, tenant_id, nombre)
stages(id, pipeline_id, nombre, orden, probabilidad, tipo[abierta|ganada|perdida])
deals(id, tenant_id, account_id, owner_id, pipeline_id, stage_id, importe, producto, fecha_cierre_prevista,
      fecha_cierre_real, motivo_perdida, proxima_accion_id, creado, actualizado)

activities(id, tenant_id, user_id, account_id, contact_id, deal_id,
           tipo[llamada|whatsapp|email|reunion|visita|nota|tarea|cambio_etapa],
           canal, direccion[entrante|saliente], inicio, fin, duracion_s,
           resumen, contenido_ref, origen[web|movil|whatsapp_texto|whatsapp_audio|sync], creado)
           -- Registro detallado: es la materia prima del Twin. Inmutable (solo inserción).
tasks(id, tenant_id, user_id, deal_id, titulo, vence, estado)

calendar_events(id, tenant_id, user_id, titulo, inicio, fin, ubicacion, enlace_reunion,
                proveedor[interno|google|microsoft], external_id, alarmas_json, deal_id, contact_id)
calendar_connections(id, tenant_id, user_id, proveedor, tokens_cifrados, sync_cursor, estado)

wa_numbers(id, tenant_id, phone_number_id, waba_id, estado)
wa_messages(id, tenant_id, wa_number_id, user_id, contact_id, direccion, tipo[texto|audio|...], cuerpo, media_ref, creado)
ai_commands(id, tenant_id, user_id, wa_message_id, transcripcion, acciones_propuestas_json,
            estado[pendiente|confirmado|corregido|descartado], confirmado_en)

objectives(id, tenant_id, nivel[empresa|equipo|individual], owner_id, parent_id, titulo, periodo, estado)
key_results(id, objective_id, titulo, metrica, origen[manual|auto], formula_json, valor_inicial, objetivo, valor_actual)
   -- origen=auto: el KR se calcula desde deals/activities (p. ej. "clientes nuevos", "% conversión").

dna_profiles(id, tenant_id, user_id, dna_external_id, version, datos_json, sincronizado_en)
twin_expectations(id, tenant_id, user_id, indicador, valor_esperado, umbral, fuente[dna|okr|empresa])
twin_snapshots(id, tenant_id, user_id, periodo, indicadores_json, creado)
twin_alerts(id, tenant_id, user_id, responsable_id, tipo, severidad, descripcion, propuesta, kr_id,
            estado[abierta|gestionada|descartada], creado)
twin_report_settings(id, tenant_id, responsable_id, frecuencia[semanal|mensual], canales[], dia_hora)

audit_log(id, tenant_id, user_id, accion, entidad, entidad_id, antes_json, despues_json, ts)
```

## 6. Flujos clave

### 6.1 Actualizar el CRM por WhatsApp (texto o audio)
1. Webhook de WhatsApp Cloud API recibe el mensaje → identifica `tenant` (por número) y `user` (por `movil_e164`).
2. Audio → transcripción. Texto/transcripción → LLM con herramientas: `crear_evento`, `actualizar_etapa`,
   `registrar_venta`, `crear_tarea`, `añadir_nota`, `buscar_contacto`.
3. Ambigüedades (dos "José Pérez") → pregunta al usuario con opciones.
4. Respuesta con **resumen de acciones + botones Confirmar / Corregir**. Nada se escribe sin confirmación.
5. Al confirmar: escritura en CRM + `activities` (origen `whatsapp_audio`) + sincronización de calendario + recálculo de KR automáticos.

### 6.2 Calendario y alarmas
- Calendario interno como fuente; sincronización bidireccional con Google Calendar / Microsoft Graph (creación de Meet/Teams).
- Alarmas por worker programado: push (PWA), WhatsApp y/o email según preferencia del usuario.

### 6.3 Perfil DNA
- Alta de comercial → vincular `dna_external_id` → `GET /profiles/{id}` en herramienta DNA → `dna_profiles`.
- Webhook `profile.updated` → refrescar perfil → recalcular `twin_expectations`.
- Contrato de datos DNA: **pendiente de la estructura real** (arquetipos, macrodominios, competencias, claves de motivación, escalas).

### 6.4 OKR
- Empresa/equipo define objetivos y KR; los individuales cuelgan de ellos (`parent_id`).
- KR automáticos se recalculan con cada actividad/venta; manuales se actualizan a mano.
- El Twin usa los KR individuales como metas y señala riesgos ("KR2 en riesgo por falta de seguimiento").

### 6.5 Twin digital (Fase 1: solo datos; v1 al final de Fase 1 con reglas)
- `twin_expectations` = f(perfil DNA, OKR individuales, normas de la empresa).
- Job diario: calcula indicadores reales desde `activities`/`deals` → `twin_snapshots`.
- Reglas: desviación > umbral durante N días → `twin_alerts` con propuesta según claves de motivación.
- Informes semanales/mensuales al responsable; versión coaching al comercial.
- Prohibido: análisis de emociones o tono de voz (AI Act). Toda decisión la toma una persona.

## 7. Planes por niveles (borrador)

| Función | Básico | Pro | Premium |
|---|---|---|---|
| CRM, embudo, calendario, alarmas | ✅ | ✅ | ✅ |
| Google / Microsoft sync | ✅ | ✅ | ✅ |
| OKR | Equipo | Equipo + individual | Completo + automáticos |
| WhatsApp (actualizar CRM por texto) | ✅ | ✅ | ✅ |
| WhatsApp audio + IA | — | ✅ | ✅ |
| WhatsApp con clientes (bandeja) | — | ✅ | ✅ |
| Twin digital + perfil DNA | — | Informes | Informes + alertas + coaching |
| Llamadas con grabación/resumen (Fase 2) | — | — | ✅ |

Implementación: `plans.funciones_json` + comprobación de funciones activas en API y UI.

## 8. Seguridad, RGPD y AI Act
- Datos en la UE; cifrado en reposo y en tránsito; tokens OAuth cifrados.
- RLS por tenant; `audit_log` de cambios.
- Transparencia: el comercial es informado del Twin y de qué mide; acceso a su versión.
- Perfil DNA: acceso restringido (comercial, responsable, RR. HH.), borrado al causar baja.
- Grabaciones (Fase 2): aviso al interlocutor y retención limitada.
- Revisión legal (laboral + protección de datos + AI Act) antes del lanzamiento a clientes externos.

## 9. Plan de la Fase 1 (12 semanas)

| Semanas | Entregable |
|---|---|
| 1–2 | Repositorio, CI, infraestructura UE, auth OIDC, multiempresa (RLS), roles, territorios |
| 3–4 | Cuentas, contactos, embudos, oportunidades, tareas, `activities`, UI web responsive |
| 5–6 | Calendario interno + alarmas + sync Google/Microsoft |
| 7–8 | WhatsApp Cloud API: comandos por texto y audio con confirmación |
| 9 | OKR (empresa, equipo, individual; KR automáticos) |
| 10 | Integración perfil DNA + `twin_expectations` |
| 11 | Twin v1 (reglas), informes y alertas al responsable; panel de dirección |
| 12 | Piloto: alta de Andalucía + clientes externos, ajustes |

**En paralelo (equipo Comercial DNA):** traducción perfil DNA → conductas medibles y umbrales.

**Trámites a iniciar ya:** verificación Meta Business + Tech Provider, verificación de app en Google
(scopes Calendar/Gmail), verificación de editor en Microsoft, contratación del técnico.

## 10. Estructura del repositorio

```
crm-comercial-dna/
├── apps/
│   ├── web/            # Next.js (PC + móvil PWA)
│   └── api/            # NestJS (REST, webhooks)
├── packages/
│   ├── db/             # esquema, migraciones, RLS
│   ├── ai/             # transcripción, intérprete de comandos
│   ├── integrations/   # whatsapp, google, microsoft, dna
│   └── twin/           # motor del Twin y KR automáticos
├── workers/            # alarmas, sync, informes, twin diario
├── infra/              # IaC, entornos
└── docs/
```

## 11. Pendiente para cerrar
1. Estructura real del informe DNA (campos, escalas, arquetipos).
2. Proveedor de hosting UE y de telefonía (Fase 2).
3. Precios definitivos por plan.
4. Coordinación con el tercero de la plataforma Comercial DNA: proveedor OIDC y API de alta de empresas.

---

## 12. Cambios tras los 5 ciclos de uso anual (modelo de referencia v0.5.1)

> Validado con el arnés `harness/` (año completo simulado × 5 ciclos, PC y móvil). Detalle en `ciclos/RESUMEN.md`.

**Reglas de negocio nuevas u obligatorias**
- WhatsApp: horas 1–7 = tarde salvo «de la mañana»; «el jueves» dicho en jueves = el siguiente; importes «N mil» y «1.250,50»; confirmación con **botón ligado a la orden**; «Sí» escrito solo para la última orden con menos de 30 min; una orden nueva sustituye a las pendientes; **caducidad 24 h**; nunca citas en el pasado; con varias oportunidades abiertas en una cuenta, se elige por importe o se pregunta.
- Mensajes de no usuarios → **bandeja de clientes** (nunca se interpretan como órdenes). Audio en plan sin audios → respuesta amable.
- WhatsApp saliente fuera de la ventana de 24 h → **plantilla aprobada por Meta**.
- **Baja de usuario** solo con reasignación de cartera (oportunidades, tareas, citas, clientes).
- **Desconexión digital:** avisos no urgentes retenidos hasta horario laboral (8–20 h, laborables, sin ausencias). SLA medidos en horario laboral.
- **Twin:** ausencias y festivos, días efectivos, rampa de 30 días, muestra mínima, persistencia de 5 días y alerta solo si la caída supera el umbral **y** es significativa (p < 0,01).
- KR «clientes nuevos» = primera compra de la cuenta en el periodo.
- Sincronización sin conexión: hora real de cada acción, control de versiones (conflicto, nunca sobrescribir) y reevaluación de SLA.

**Módulos nuevos:** bandeja de WhatsApp · detección de duplicados · leads web con asignación · supresión RGPD · ausencias · tablero de equipo (plantillas *ciclo completo* y *calle/backoffice*) · automatizaciones · importación · previsión · presupuestos · móvil sin conexión · perfil de incorporación (desde activo de venta) · avatar de mando (equipo, zona, regional, dirección comercial) · selección de candidatos con informe DNA + entrevista humana.

**Tablas nuevas:** `wa_inbox`, `cards` (+traspasos), `sync_conflicts`, `quotes`, `quote_seq`, `hiring_processes`, `user.prefs`, `user.ausencias`, `tenant.holidays`, `tenant.equipo`, `tenant.activo_venta`, `deal.version`, `deal.equipo`.

**Selección de personal (AI Act alto riesgo, RGPD art. 22):** consentimiento obligatorio, minimización (se descartan atributos protegidos), encaje DNA explicado por macrodominio, sin ranking final sin entrevista humana, decisión humana justificada y registrada, supresión de no seleccionados a los 30 días.

---

## 13. Decisión de producto: paridad total + diferenciales (diciembre 2026)

- **Paridad:** la v0.6 incorpora **todas** las funciones habituales de los CRM analizados (Pipedrive, HubSpot, Zoho, Salesforce, Clientify, Kommo, Close) → **100% de cobertura**. Se añaden las que faltaban: **secuencias de email**, **asistente de IA sobre los datos del CRM** y **llamadas con grabación y resumen** (adelantadas desde la Fase 2), además de la **agenda premium** con acceso directo a videollamadas.
- **Diferenciales (posicionamiento comercial):**
  1. **Twin digital** de cada comercial (conducta esperada según su informe Comercial DNA frente a la real).
  2. **Informes de conducta al responsable** (semanales/mensuales, alertas justas y propuestas de coaching y motivación).
  3. **Avatar recomendado para selección** (nueva incorporación y nuevos mandos) desde el activo de venta, con búsqueda entre candidatos con informe DNA y entrevista humana.
- El resto de funciones propias (WhatsApp por audio, OKR, tablero de equipo, desconexión digital…) se comunican como valor añadido, no como diferencial principal.

---

## 14. Ciclo 6 (v0.6.5): agenda premium, reasignación flexible e informe de traspaso

**Agenda premium:** vistas día/semana/mes; tipos (reunión, visita, llamada, bloque); videollamada Meet/Teams/Zoom según el usuario con acceso directo «Unirse» en ficha y recordatorios; recurrencias en hora local; invitados con confirmación; avisos de festivo, ausencia propia o del invitado; conflictos con margen de desplazamiento; reprogramar/cancelar (las alarmas antiguas no suenan); no presentado; **página de reservas** para clientes (laborables 9–19 h, 2 h de antelación, 15 min de margen, sin dobles reservas); agenda del equipo con **privacidad** (ocupado/libre); recordatorio al cliente 24 h antes (WhatsApp con plantilla o email, transaccional).

**Reasignación flexible al dar de baja:** modos `a_usuario` (dirección, otro comercial o el nuevo), `repartir` (equilibra carga sin partir clientes), `manual` (cliente a cliente + destino por defecto), `en_espera` (custodia hasta la incorporación) y `reassign_territory` (provincia completa al nuevo). Siempre con **vista previa**. Las videollamadas se regeneran con la cuenta del nuevo responsable y se informa al cliente.

**Informe de traspaso por cliente** (alerta de reasignación al receptor, resumen a dirección): historial resumido (oportunidades, último contacto, últimas 5 actividades, resúmenes de llamadas, presupuestos, citas, mensajes sin leer) + **riesgos** según el Twin del comercial anterior + **hoja de ruta** priorizada y fechada (presentación, rescate de propuestas sin seguimiento, próxima acción, citas heredadas, compromisos de llamadas recientes, reactivación). Visible solo para el receptor y dirección.

**Justicia del Twin:** 30 días de gracia para oportunidades heredadas; las oportunidades importadas generan una tarea de revisión «Definir próxima acción».

---

## 15. Ciclo 7 (v0.7.x): implantación, valoraciones, informe cliente, migración y felicitaciones

**Sensibilidad del Twin configurable por empresa** (Ajustes): *conservadora* (p < 0,01, por defecto: 100% de precisión, detección media en 18 días) o *equilibrada* (p < 0,05: 98%, 14 días). Medido en 7 años simulados.

**Implantación (configuración inicial por empresa):** catálogo con precio y coste, margen mínimo, **nivel de decisión** por rol o persona (descuento máximo, importe máximo, permiso para bajar del margen), proceso de venta y **protocolos** (checklist por etapa).

**Petición de valoración:** si un presupuesto supera el nivel del comercial, queda *pendiente de valoración* y se envía al **responsable directo**; si su nivel tampoco alcanza, sube por la cadena hasta dirección. Aprobar o rechazar (el rechazo exige comentario); nadie aprueba lo suyo; un presupuesto pendiente o rechazado no se puede aceptar. Todo queda auditado.

**Botón «Informe cliente» en todas las fichas:** historial resumido, riesgos según el Twin del comercial actual y hoja de ruta. En los **clientes heredados** (pestaña propia) añade el contexto del traspaso. Visible solo para quien puede ver el cliente.

**Migración (botón interno, solo equipo de implantación de Comercial DNA):** importa desde Pipedrive, HubSpot, Excel o un CRM Comercial DNA anterior (mapeo de columnas, etapas y comerciales). Conserva los clientes con el mismo CIF y distinto identificador como «posible duplicado» (la fusión la decide una persona). **Exportación** completa para la empresa (CSV + manifiesto con huellas), con los datos suprimidos anonimizados y los perfiles DNA solo con permiso expreso. Ida y vuelta verificada sin pérdidas.

**Supresión RGPD completa:** además de la ficha, barre el nombre en órdenes de WhatsApp, títulos de citas, actividades, llamadas, informes y bandeja.

**Felicitaciones:** día y mes de nacimiento (**sin año**: no se guarda la edad), con aceptación del contacto. Cumpleaños y Año Nuevo por WhatsApp (plantilla) o email, una vez por año, nunca a quien no aceptó, se dio de baja o fue suprimido; el 29/02 se felicita el 28/02 en años no bisiestos; aviso al comercial para que pueda llamar.

**Robustez:** un mensaje sin número se rechaza y un usuario sin móvil nunca se empareja con un remitente.

## 16. Presupuestos y marca blanca

### 16.1 Marca blanca (imagen corporativa de cada empresa)
- El CRM se presenta con la identidad de cada empresa cliente: logo, colores (Pantone convertido a valor de pantalla), tipografía, condiciones y pie legal. Se aplica a escritorio, móvil, correos salientes, presupuestos y página de aceptación.
- Dos vías en la implantación: la empresa aporta su plantilla, o sube solo el logo y generamos la plantilla (color principal = el más saturado que admite texto blanco; secundario como acento).
- Nada se aplica hasta que la empresa lo aprueba; mientras, tema base.
- Legibilidad garantizada (WCAG AA): cabecera y botones usan el color tal cual con texto blanco u oscuro según contraste; si el color de marca no se lee como texto (amarillos, azules claros), en enlaces y cifras se usa una versión oscurecida automáticamente. Modo claro y oscuro.
- Los colores de estado (éxito, aviso, error) no los sustituye la marca.
- Nuestra firma: un único pie mínimo «con tecnología <nombre del producto>», no eliminable. Nombre comercial del CRM pendiente de decidir.
- Modelo de referencia: `ui_theme(tenant, oscuro)` en `harness/crm/premium.py`.

### 16.2 Presupuestos
- Rango de decisión del comercial por línea: el menor entre su nivel y la pauta de la empresa (familia, volumen, tipo de cliente, campañas con fecha).
- Por encima del rango, descuentos especiales o temporales fuera de campaña, o margen por debajo del mínimo → petición de valoración al superior directo; no se puede enviar hasta su aprobación.
- Envío desde el CRM al email del contacto de la ficha, con documento con la imagen de la empresa y botón «Aceptar presupuesto». Todo el seguimiento ocurre en ese mismo hilo.
- Seguimiento según el modo de venta de la empresa (consultivo, transaccional, proyecto o cadencia propia): recordatorios de llamada y borradores de email en el hilo; si el cliente responde, se pausa; al aceptar o rechazar, se cancela; al caducar, aviso para renovar o cerrar.
- Facturación y documentos posteriores: fuera de alcance (departamento siguiente).
- Lista de implantación: imagen aprobada, catálogo con costes y familias, margen mínimo, niveles, pautas, modo de venta, validez y condiciones.

## 17. Ciclo 8 (v0.9.0): auditoría tras la prueba de 6 meses en vivo

Hallazgos de la prueba en vivo (Equipo Andalucía, 1 enero – 30 junio 2027) y correcciones:

1. **Ventas a 0 €** (fallo real). Un cierre dictado por WhatsApp sin importe sobre un lead web quedaba ganado a 0 €.
   - Ninguna oportunidad puede pasar a «ganada» sin importe (también en sincronización sin conexión).
   - WhatsApp: «He cerrado con X» sin cifra → el CRM pregunta el importe y espera la respuesta («4.500», «4 mil»); después pide la confirmación habitual. No se escribe nada antes de confirmar.
2. **Twin: desviaciones moderadas detectadas tarde.**
   - El seguimiento a 5 días se mide sobre los seguimientos que se dejan de hacer (alerta si se fallan 1,6 veces más de lo esperado y al menos 7 puntos menos). «Próxima acción» mantiene el umbral relativo: medido en 8 años simulados, es un indicador más ruidoso y la regla nueva daba falsas alarmas.
   - Si la desviación supera el umbral pero 30 días no bastan para que sea significativa, se contrasta con 90 días al mismo nivel de significación.
3. **Tope del superior directo.** Cada mando tiene su propio nivel de decisión. Si una petición supera el de la Directora Regional, va directamente al Director Comercial; si un mando intenta aprobar por encima de su tope, el CRM lo impide y lo escala. Si nadie en la cadena tiene nivel, la petición solo puede rechazarse y se pide revisar los niveles. La lista de implantación incluye «Tope de cada mando que aprueba».
4. **Previsión de ventas.** Además de la previsión clásica (probabilidad fija por etapa y cierre a 45 días), se calcula una previsión aprendida del histórico de la empresa: probabilidad real de ganar desde cada etapa, días reales hasta el cierre (con prudencia mientras hay poco histórico) y negocio nuevo que suele crearse y cerrarse dentro del mismo periodo.

## 18. Cumplimiento legal e ISO (v0.9.1)

Requisitos acordados en el hilo principal: el Twin y la selección son sistemas de alto riesgo (Reglamento de IA); además RGPD, Estatuto de los Trabajadores y certificaciones ISO 27001 → 42001 → 27701.

### 18.1 Estado

| Requisito | Estado | Dónde |
|---|---|---|
| Sin reconocimiento de emociones (art. 5 RIA) | Cumple: las llamadas solo resumen contenido; nunca voz, tono ni sentimiento | `call` |
| Supervisión humana / art. 22 RGPD | Cumple: el Twin sugiere; decisiones humanas registradas; sanción, despido, retribución y comisión bloqueadas | `decide_twin_alert`, comprobación `IA-DECISION-SANCION` |
| Información a trabajadores y representantes (art. 64.4.d ET, 26.7 RIA) | Cumple: explicación en lenguaje claro, general y por persona | `twin_explanation`; botón «Cómo funciona» en la app |
| Seudonimización en agregados y exportaciones | Cumple en informes de equipo y comparativas (código estable) | `codigo_usuario`, `team_report`; tabla del Twin en la app |
| El comercial ve su Twin primero | Cumple en la app (inicio del comercial) | app |
| Minimización (sin ubicación ni contenido personal) | Cumple: solo actividad comercial | modelo de datos |
| Selección: decisión humana, sin sesgos, borrado | Cumple: atributos protegidos excluidos y probados; 30 días de conservación | `add_candidate`, `SELECCION-SESGO` |
| Aviso de grabación al cliente | Cumple: aviso siempre; graba solo si acepta | `call` |
| Derechos de clientes finales (acceso, baja, supresión, portabilidad) | Cumple | `rgpd_erase_contact`, `export_data` |
| LSSI y WhatsApp Business | Cumple: bajas, plantillas fuera de la ventana de 24 h | secuencias, `_wa_or_push` |
| Registro de actividad y cambios de permisos (ISO 27001) | Cumple en el modelo: altas, roles de equipo, decisiones, informes | `_audit` |
| Gestión de incidentes y brechas (72 h AEPD) | Cumple en el modelo: registro con plazo y aviso a la empresa | `report_security_incident` |
| Información para EIPD y registro de actividades (art. 30, 35) | Cumple: dossier con tratamientos, bases, plazos, accesos, riesgos, medidas y evidencias | `compliance_dossier` |
| Control de versiones del Twin (ISO 42001) | Cumple: versión y cambios documentados | `TWIN_VERSION`, `TWIN_CAMBIOS` |
| Evidencias de pruebas | Cumple: simulador + mutaciones por ciclo (`ciclos/ciclo-N/mutaciones.json`) | arnés |
| Cifrado en reposo y tránsito | Falta: infraestructura de producción | fase de desarrollo |
| Servidores en la UE y transferencias de la IA | Falta: decisión de proveedor y cláusulas | fase de desarrollo |
| Copias y pruebas de restauración | Falta: infraestructura | fase de desarrollo |
| Contrato de encargado (art. 28), DPO, convenios | Falta: asesor legal externo; el CRM le da el dossier | legal |
| Pentest anual | Falta | antes de producción |
| Plantillas para que la empresa informe a su plantilla | Parcial: la explicación del Twin sirve de base; falta la plantilla de comunicación | siguiente ciclo |
| Permisos por rol en el servidor (app funcional) | Parcial: configuración y decisiones del Twin protegidas por nivel de acceso; el resto de roles se aplica en la interfaz | producción con SSO de la plataforma |

### 18.2 Orden de trabajo propuesto
1. Producción mínima segura: alojamiento en la UE, cifrado, copias con prueba de restauración, roles en el servidor con el SSO de Comercial DNA, proveedor de IA con garantías de transferencia.
2. Paquete legal con el asesor: contrato de encargado, EIPD (alimentada por el dossier), registro de actividades, plantilla de información a la plantilla y representantes, revisión de convenios y DPO.
3. ISO 27001: políticas, registro de accesos y de incidentes ya generados por el CRM, pentest.
4. ISO 42001: gestión de riesgos del Twin, versiones, validación (8 años simulados por versión), supervisión humana.
5. ISO 27701 y, si se vende al sector público, ENS.

## 19. Integración con Plaud (v0.9.2)

Plaud (grabadoras de voz con IA: Note, NotePin) transcribe y resume reuniones presenciales. El CRM las incorpora a la ficha del cliente.

### 19.1 Producción (API de la plataforma de desarrolladores de Plaud)
- Acceso a la API bajo solicitud a Plaud (Partner API: autenticación por client_id y clave; límite de 10 peticiones/minuto; región UE anunciada).
- Webhook `audio_transcribe.completed` firmado (HMAC-SHA256 en `X-Signature`): el CRM verifica la firma, es idempotente ante reintentos y rechaza cuentas Plaud sin usuario activo.
- Implantación: secreto del webhook y correspondencia cuenta Plaud → usuario del CRM (`plaud_connect`).
- El cliente se deduce de la cita de la agenda que solapa con la grabación (±30 min); si no hay, el comercial lo elige.
- Nada entra en la ficha sin revisión del comercial (`confirm_plaud_note`): confirma cliente, resumen y compromisos (se crean como tareas).
- Obligatorio confirmar que se informó al cliente de la grabación; si no, se descarta todo el contenido.
- Se eliminan del resumen todos los campos de emoción, tono o sentimiento (Reglamento de IA, art. 5).
- Transcripción purgada a 90 días (queda el resumen revisado); la supresión RGPD de un contacto alcanza también a sus notas de Plaud.
- Pendiente con Plaud: dónde almacena el audio (región UE), contrato de encargado/subencargado y transferencias internacionales.
- Pruebas: `pruebas/test_plaud.py` (15 comprobaciones).

### 19.2 Ahora (CRM funcional)
- Botón «Nota de Plaud» en la ficha del cliente: se pega o se sube el resumen o la transcripción exportados desde la app de Plaud (.txt, .md, .json), la IA prepara resumen y compromisos sin emociones ni valoraciones, el comercial revisa y guarda. Exige marcar que se informó al cliente. La transcripción no se almacena.
- Alternativa sin desarrollo para equipos que ya usan Plaud: su integración con Zapier puede enviar cada resumen a un webhook cuando exista el endpoint de producción.

## 20. Grabadora propia: «Grabar reunión» y «Grabar videollamada» (v0.9.4)

Sustituye la dependencia de dispositivos externos (Plaud queda como entrada opcional, sección 19).

### 20.1 Flujo
1. **Recordatorio de la agenda** (citas que no son tareas): «Recuerda grabar la reunión con el CRM (avisa antes a los asistentes)».
2. **Aviso obligatorio** a los participantes antes de grabar (texto sugerido en pantalla); en videollamada, además, mensaje automático en el chat de la llamada. Sin aviso no se puede grabar.
3. **Fuentes:** móvil → micrófono (app nativa: sigue grabando con la pantalla bloqueada); PC → micrófono (presencial), pestaña de la videollamada + micrófono (Chrome/Edge, `getDisplayMedia` con audio de pestaña), o transcripción oficial de Meet/Teams/Zoom (sin audio en el CRM; separa quién habla). Máximo 3 h; una grabación a la vez por persona.
4. **Cliente y asistentes:** se toman de la cita (contacto, contactos añadidos e invitados externos por email); el comercial puede añadir o quitar.
5. **Transcripción** en servidores de la UE; el audio se borra al recibirla.
6. **Extracción estructurada** por la IA del CRM: resumen, conclusiones, decisiones, pendientes (quién: comercial o cliente; fecha), importes mencionados y próximas citas. Se eliminan campos de emoción, tono o sentimiento (Reglamento de IA, art. 5).
7. **Revisión obligatoria** del comercial: edita el resumen, elige pendientes (→ tareas), confirma citas (→ agenda) y decide si actualiza el importe de la oportunidad. Nada entra en la ficha antes.
8. **Resumen a los asistentes del cliente**: un email a cada uno (con la imagen de la empresa) con acuerdos, próximos pasos de ambas partes y la próxima reunión, y la invitación a corregir. Nunca la transcripción ni notas internas; no se envía a contactos que ejercieron la supresión. El envío queda en el historial.
9. **Retención:** audio borrado al transcribir; transcripción a 90 días; queda el resumen revisado. La supresión RGPD de un contacto alcanza a sus grabaciones.

### 20.2 Modelo y pruebas
`start_recording`, `stop_recording`, `transcription_done`, `import_platform_transcript`, `confirm_recording` (con `destinatarios`), `discard_recording`, `meeting_summary_email`; extractor de referencia `extraer_reunion` (en producción, IA con el mismo esquema). Pruebas: `pruebas/test_grabaciones.py` (33 comprobaciones).

### 20.3 Requisitos de producción
- App nativa en móvil (iOS/Android) para grabar con la pantalla bloqueada; en PC, navegador (Chrome/Edge) para audio de pestaña.
- Servicio de transcripción con alojamiento en la UE y contrato de encargado.
- Conectores Meet (Workspace), Teams (Microsoft Graph) y Zoom para importar transcripciones oficiales.
- Envío de email desde el dominio de la empresa cliente (SPF/DKIM).

### 20.4 CRM funcional (ahora)
La página no puede usar el micrófono (restricción del entorno), así que: la agenda recuerda grabar; «Nota de reunión» importa la transcripción o resumen (móvil, Plaud, Teams, Meet, Zoom: .txt, .md, .vtt, .json); la IA propone resumen, conclusiones y próximos pasos; tras guardar, ofrece enviar el resumen a los contactos del cliente con email.

## 21. Tablero de equipo en el CRM funcional y resúmenes como documentos del cliente (v0.9.5)

- **Tablero de equipo** (ya en el modelo desde v0.4): ahora también en el CRM funcional. Se activa en Ajustes eligiendo plantilla (ciclo completo: cazador → consultor → closer → granjero; o calle + backoffice) y solo se muestra si hay al menos dos papeles distintos asignados. Al cambiar de etapa una oportunidad, su tarjeta pasa a la columna correspondiente y al compañero de ese papel con menos carga, que recibe una tarea «Tarjeta recibida». Reasignación manual dentro del mismo papel. Aviso de tarjeta atascada al superar el plazo de la columna.
- **Resumen de la reunión como documento del cliente**: cada resumen revisado (grabación propia, Plaud o nota importada) se guarda como documento del cliente y se adjunta a sus tarjetas activas del tablero; viaja con la tarjeta en los traspasos, se ve en la ficha del cliente y se puede descargar como archivo. La supresión RGPD limpia también estos documentos.
- Pruebas: `pruebas/test_grabaciones.py` (37 comprobaciones, incluido el traspaso cazador → closer con el resumen adjunto).

## 22. Agenda: vistas diaria, semanal y mensual

- Selector Día / Semana / Mes, con navegación anterior / siguiente y «Hoy».
- **Día:** franjas de 7:00 a 21:00 con las citas en su hora y las tareas del día arriba.
- **Semana:** lunes a domingo en columnas (en el móvil, días apilados); el día de hoy resaltado; pulsar un día abre su vista diaria.
- **Mes:** calendario con las dos primeras citas de cada día y el número del resto (en el móvil, un indicador con el número de citas); pulsar un día abre su vista diaria.
- **Preferencia por usuario:** la vista elegida se guarda en el perfil de la persona y se aplica en todos sus dispositivos (PC y móvil); por defecto, semanal.
- Colores por tipo (visita, llamada, reunión o videollamada, tarea); detalle de cada cita con acceso a la videollamada, «Hecho», ver cliente y el recordatorio de grabar.
- **Mandos:** selector «Agenda de»: la mía, todo el equipo o una persona concreta.

## 23. Vistas «Comercial» y «Jefe de ventas» y datos de demostración

- **Dos vistas** con selector en la cabecera (solo para mandos y administración; un comercial solo tiene la suya):
  - **Comercial:** Hoy, Mis clientes, Mi embudo, Mi agenda, Presupuestos, Tablero (si hay trabajo en equipo) y Dictar; solo los datos propios.
  - **Jefe de ventas:** Panel del equipo (ganado del mes, cartera ponderada, previsión, citas de la semana, Twin con desviación, tareas atrasadas y comparativa por comercial con códigos), Clientes con filtro por comercial, Embudo y Agenda del equipo, Valoraciones, Tablero, Equipo y Twin, y Ajustes.
  - El responsable puede entrar en la vista comercial «como» cualquier comercial (desde el selector o desde la ficha del Panel) para revisar exactamente lo que ve.
  - La vista elegida se recuerda en el dispositivo.
- **Datos de demostración:** `harness/exportar_demo.py` convierte la simulación de 6 meses del Equipo Andalucía en `app/demo.json` (827 clientes con contactos, 871 oportunidades, 2.406 actividades del último mes, 118 citas, 19 presupuestos y el catálogo). En Ajustes, «Cargar demostración» la importa desplazando las fechas en semanas completas hasta hoy (cada cita conserva su día de la semana); «Quitar demostración» la elimina sin tocar datos reales (marca `demo`).
- El seguimiento a 5 días del Twin en la app usa la misma ventana de 30 días que el resto de indicadores.
