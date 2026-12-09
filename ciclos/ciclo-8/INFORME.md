# Ciclo 8 · Auditoría tras la prueba de 6 meses en vivo (modelo v0.9.0)

Prueba en vivo: Equipo Andalucía (Directora Regional + 8 comerciales programados por perfil DNA), 1 de enero – 30 de junio de 2027, 1 hora simulada = 2 s reales (2 h 25 min). Resultado: 1.693.501 € en 314 cierres, 0 incidencias críticas/altas/medias, 17 bajas (pantallas sin diseñar).

## Hallazgos y correcciones

| # | Hallazgo | Gravedad | Corrección | Verificación |
|---|---|---|---|---|
| 1 | Ventas cerradas a 0 € (cierre por WhatsApp sin importe sobre lead web) | Alta (falsea ventas y previsión) | Ninguna oportunidad pasa a ganada sin importe (también sin conexión). WhatsApp pregunta el importe y espera la cifra; luego confirma | 2 × 6 meses: 0 ventas a 0 €; 18 y 37 intentos bloqueados. Prueba unitaria del diálogo «He cerrado con X» → «4.500» → «sí». Mutación «Venta ganada sin importe»: detectada |
| 2 | Twin detecta tarde desviaciones moderadas de seguimiento (Málaga) | Media | Seguimiento a 5 días medido sobre seguimientos fallados (×1,6 y ≥ 7 puntos) + contraste a 90 días al mismo nivel de significación | 8 años simulados: 44/44 alertas correctas, 0 sin detectar; seguimiento detectado en 4 días (antes hasta 54); latencia media 12 días (antes 18), máx. 38 (antes 54) |
| 2b | La misma regla aplicada a «próxima acción» daba 7 falsas alarmas en 8 años | — | Se mantiene el umbral relativo en «próxima acción» (indicador más ruidoso) | Incluido en la cifra anterior |
| 3 | Mandos sin tope: la Directora aprobó descuentos del 30 % | Media | Tope por mando; lo que lo supera va al siguiente de la cadena (Director Comercial); un mando no puede aprobar por encima de su nivel (se escala); sin nadie con nivel, solo se puede rechazar. Nuevo paso en la lista de implantación | 6 meses: 3 peticiones escaladas en 3,5 meses de prueba rápida. Mutación «Mando aprueba por encima de su tope»: detectada |
| 4 | Previsión con error medio del 35 % | Media | Previsión aprendida del histórico (probabilidad real por etapa, días reales hasta cierre, negocio nuevo del periodo) junto a la clásica; error medido por trimestres cerrados | Métricas `forecast_error_medio_pct` (aprendida) y `forecast_error_clasico_pct` |
| 5 | Sevilla: visitas bajas sin alerta | — | No era desviación programada; con 30 días no es significativa (p≈0,15). El contraste a 90 días la vigila si persiste | Sin falsos positivos en 8 años |
| 6 | 17 pantallas sin diseñar | Baja | 8 tableros nuevos (4 PC, 4 móvil) que cubren los 17 recorridos; logo como recurso para que se vea en todas las vistas | Inventario `pantallas.json` completo |
| 7 | Arnés: el Twin se comprobaba «en 45 días», demasiado laxo | — | Plazo máximo de detección por indicador (seguimiento y próxima acción ≤ 14 días) | Mutación «Twin sin medir los seguimientos fallados» |

## Pruebas de mutación
24 mutaciones (21 anteriores + 3 nuevas). Ver `mutaciones.json` en esta carpeta.

## CRM funcional
Primera versión utilizable en PC y móvil (datos compartidos en tiempo real): clientes y contactos, embudo con previsión aprendida, agenda con videollamada, presupuestos con rango, valoración y escalado por la cadena de mando, envío y recordatorios según modo de venta, dictado con IA con confirmación (nunca cierra una venta sin importe), informe de cliente con IA, Twin por comercial, ajustes de marca, niveles y equipo.
Limitaciones de esta versión: el envío del email lo hace el correo del dispositivo (no hay servidor de correo), WhatsApp real y calendarios externos requieren la integración de la fase de desarrollo, y los permisos por rol se aplican en la interfaz (la configuración sí está protegida en el servidor).
