# SMN Proxy (add-on de Home Assistant)

Resuelve el challenge de Cloudflare de `www.smn.gob.ar` con Chromium
headless + Selenium, mantiene un JWT vigente, y expone un proxy HTTP local
de la API JSON del SMN para que la integración `smn_ar` no tenga
que lidiar con eso.

## Endpoints

- `GET /smn/v1/<path>` → `https://ws1.smn.gob.ar/v1/<path>` con
  `Authorization: JWT <token>`. **Validado y funcionando**: weather,
  forecast, sun, georef/location/{id}, georef/location/coord (antes
  siempre 401 sin sesión real), warning/alert, warning/shortterm,
  warning/heat|cold.
- `GET /smn/health` → estado de la sesión (`session_ready`, edad de la
  sesión, fallas seguidas al renovarla, último error y `status` en
  palabras). Responde **503** cuando el proxy no está funcionando.

## Se recupera solo

Muy de vez en cuando el navegador se colgaba y el proxy quedaba trabado
hasta reiniciarlo a mano. Ahora:

- Cada renovación de la sesión tiene un límite de 150 s. Si el navegador
  se cuelga, se cierra a la fuerza y se reintenta en 1, 2, 5 y 10 min, sin
  esperar la vuelta siguiente de 20 min.
- Si el SMN rechaza la sesión (401/403), se pide una nueva enseguida.
- Si el SMN no responde o falla, se manda la última respuesta buena (de
  hasta 6 h), así la integración no da error por un corte corto.
- Cada vez que abre el navegador lo hace limpio: con su propia carpeta de
  perfil, que se borra al terminar, y cerrando lo que haya quedado de una
  vez anterior. El 2026-12-11 la pestaña del navegador se cerró de golpe
  y después Chromium no volvió a arrancar hasta reiniciar el add-on a mano.
- Si la renovación falla 3 veces seguidas, o el proxy sigue sin funcionar
  20 min, se reinicia solo (`run.sh` lo vuelve a iniciar). Cada falla deja
  en el log cuánta memoria y /tmp quedaba libre, para entender la causa.
- El add-on declara un `watchdog` para el Supervisor. Con la opción
  **Watchdog** activada en la página del add-on, Home Assistant también lo
  reinicia cuando `/smn/health` deja de responder.

## Logs

En español y uno por cada cosa que pasa: renovaciones de sesión, fallas
del SMN (DNS, sin internet, rechazos) y cuándo se mandó una respuesta
guardada en lugar de la del SMN. Cada hora deja un resumen ("Última hora:
42 pedidos, 30 de la caché, 12 del SMN; 3 renovaciones de sesión; sesión
actual de hace 5 min"). Con `log_level: debug` se ve también cada pedido.

## Por qué este proxy no sirve mapas/radar/satélite de SMN

`mapa.smn.gob.ar` y `estaticos.smn.gob.ar` tienen su propio challenge de
Cloudflare, separado del de `ws1`. El `cf_clearance` que se obtiene al
resolver el challenge en `www.smn.gob.ar` no es válido para esos
subdominios, y no se logró resolverlo de forma confiable con un browser
automatizado (ni navegando directo, ni disparando el recurso como
subrecurso `fetch()` desde la página principal — el detalle técnico quedó
en el historial del desarrollo).

Más allá de la viabilidad técnica, `smn.gob.ar/robots.txt` tiene reglas
explícitas de `Disallow: /` para `ClaudeBot`, `anthropic-ai` y
`Claude-Web` — el sitio pide expresamente no ser accedido por agentes de
este tipo. Seguir invirtiendo en técnicas más agresivas para esquivar la
detección de bots de Cloudflare específicamente para esto no es algo que
valga la pena perseguir para una integración personal.

La integración (`custom_components/smn_ar`) sí tiene una entidad
`camera` de radar animado, pero la arma con la
[API pública de RainViewer](https://www.rainviewer.com/api.html)
directamente desde Home Assistant — no pasa por este proxy ni depende de
Cloudflare/SMN para eso. Ver el README del repo raíz.

## Configuración (`config.yaml` options)

- `cache_ttl_minutes` (default 15): cuánto se cachean las respuestas antes
  de volver a pedirlas al origin. Los avisos a muy corto plazo
  (`warning/shortterm`) se cachean como máximo 2 minutos, porque duran 1 a
  2 h y la integración los consulta cada 10 minutos.
- `token_refresh_minutes` (default 20): cada cuánto se relanza el browser
  para renovar la sesión.
- `log_level`: nivel de logging del proxy.

## Desarrollo / testing local

```bash
docker build -t smn-proxy .
docker run -d --name smn-proxy -p 6942:6942 smn-proxy
curl http://localhost:6942/smn/health
curl http://localhost:6942/smn/v1/weather/location/10824
```

Validado en un spike real (2026-09-28): con este mecanismo,
`weather/location/{id}`, `forecast/location/{id}`, `sun/location/{id}`,
`georef/location/{id}`, `georef/location/coord`,
`warning/alert/location/{id}` y `warning/shortterm/location/{id}` devuelven
200 con datos reales de forma sostenida.
