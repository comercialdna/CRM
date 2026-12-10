# CRM Comercial DNA

Módulo CRM multiempresa de la plataforma Comercial DNA, con marca blanca para cada empresa cliente.

| Carpeta | Contenido |
|---|---|
| `ESPECIFICACION_TECNICA.md` | Especificación: decisiones, arquitectura, datos, flujos, legal e ISO (secciones 1–18) |
| `harness/` | Modelo de referencia en Python (`crm/`), simulador de uso anual, pruebas de mutación, comparativa con otros CRM |
| `ciclos/` | Informes de cada ciclo de pruebas (1–8) y resumen |
| `prueba-6-meses/` | Prueba en vivo de 6 meses (Equipo Andalucía): estado final, registro y resultados |
| `app/crm.html` | CRM funcional para PC y móvil (página de Claude con datos compartidos); `datos-iniciales.json`, configuración y equipo de partida |
| `app/modo-local.js`, `app/vercel.json` | Versión de prueba pública (Vercel, directorio raíz `app`): fuera de Claude los datos se guardan en el navegador de cada visitante, con la demostración ya cargada; sin asistente de IA |
| `diseno/` | Prototipo de pantallas (lienzo de diseño: `canvas.json` y un `.dc.html` por pantalla) |
| `herramientas/panel-vivo/` | Panel en vivo usado durante la prueba de 6 meses |
| `marcas/` | Logo de prueba de personalización |

## Reproducir las pruebas
```
cd harness
python3 run.py <ciclo> [semilla]         # simula un año
python3 mutaciones.py                    # pruebas de mutación (MUT_LIMITE_S=300: si el simulador se cuelga o se rompe, cuenta como detectada)
python3 twin_eval.py <semilla> conservadora   # validación del Twin
python3 sim_vivo.py <salida> [semilla] [seg_por_hora]  # prueba en vivo
```
