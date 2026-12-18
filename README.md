# Backend de pagos - Tormenta de Globos

Este servidor es el puente entre el juego y las plataformas de cobro. Usa solo la biblioteca estándar de Python 3.10 o superior y no necesita base de datos: las órdenes se firman con HMAC y el contenido comprado se acredita dentro de cada ranura del juego.

> **Importante:** el juego viene en `provider: "test"` (modo prueba, sin cobros). Para generar dinero real hay que desplegar este backend con HTTPS público y cargar credenciales reales. Las claves secretas viven únicamente en el servidor; nunca se incluyen en el ejecutable.

## Qué permite cada plataforma

- **Mercado Pago (Checkout Pro):** el juego pide una orden al backend, el backend crea la preferencia con el Access Token y devuelve el enlace de pago. El navegador abre Mercado Pago en ARS (tarjeta, QR o saldo). El juego consulta el estado cada pocos segundos; cuando el backend confirma un pago `approved` por el monto y la moneda exactos, acredita el arma, poder o paquete de efectivo en la ranura que inició la compra. Las órdenes son idempotentes: un mismo pago no se acredita dos veces.
- **itch.io (Pase Premium):** itch.io no tiene microtransacciones nativas. Se publica un producto pagado llamado **Pase Premium** y el comprador recibe una **clave de descarga** (el código que aparece en la URL `/download/...`). El jugador la pega en el juego; el backend la valida contra la API oficial de itch.io y activa las 3 armas legendarias y los 4 poderes elementales en esa ranura. El pase no incluye paquetes de efectivo. La misma clave sirve para las demás ranuras.

## Variables de entorno

| Variable | Uso |
| --- | --- |
| `ORDER_SECRET` | Secreto largo y aleatorio para firmar órdenes. Obligatorio en producción. |
| `PUBLIC_BASE_URL` | URL HTTPS pública del backend (Render la detecta sola con `RENDER_EXTERNAL_URL`). |
| `PORT` | Puerto de escucha; Render lo asigna automáticamente. |
| `MP_ACCESS_TOKEN` | Access Token de tu aplicación de Mercado Pago (credenciales de producción para cobrar de verdad). |
| `MP_CURRENCY` | Moneda de cobro; por defecto `ARS`. |
| `MP_SANDBOX` | `1` usa credenciales y checkout de prueba; `0` (producción) cobra dinero real. |
| `ITCH_API_KEY` | API key de tu cuenta de itch.io. |
| `ITCH_GAME_ID` | ID numérico del producto en itch.io. |
| `ITCH_PRODUCT_URL` | URL pública de la página del Pase Premium en itch.io. |

`MP_API_BASE` e `ITCH_API_BASE` existen solo para pruebas locales con simuladores; no los cambies en producción.

## 1. Desplegar el backend

### Opción recomendada para probar: Render

1. Subí esta carpeta (`payments-backend`) a un repositorio privado de GitHub.
2. En Render: **New > Blueprint** y elegí el repositorio. Se usa `render.yaml`.
3. Completá en el panel **Environment** las variables `MP_ACCESS_TOKEN`, `ITCH_API_KEY`, `ITCH_GAME_ID` e `ITCH_PRODUCT_URL` según lo que quieras habilitar. `ORDER_SECRET` se genera solo.
4. Desplegá y abrí `https://TU-SERVICIO.onrender.com/health`. Debe responder `"ok": true` y mostrar `mercadopago`/`itchio` en `true` según las credenciales cargadas.
5. Anotá la URL pública HTTPS: va en `assets/payments_config.json`.

El plan gratuito de Render puede dormirse por inactividad (la primera compra tarda unos segundos en despertar). Para un lanzamiento comercial conviene un plan pago o cualquier VPS con HTTPS y un proceso que reinicie el servicio si falla.

### Opción manual en un VPS

```bash
cd payments-backend
cp .env.example .env
# Editá .env con tus credenciales reales
python3 server.py
```

No está incluido el archivado `.env`; exportá las variables con tu servicio de hosting o systemd. Usá siempre HTTPS delante del proceso (Caddy, Nginx, Traefik o el proxy del proveedor). El servidor escucha en `0.0.0.0:$PORT`, por defecto `8787`.

## 2. Configurar Mercado Pago

Guia rapida paso a paso: [ACTIVAR_MERCADO_PAGO.md](ACTIVAR_MERCADO_PAGO.md).

1. Entrá a [Mercado Pago Developers](https://www.mercadopago.com.ar/developers/panel/app) y creá una aplicación.
2. Copiá el **Access Token de producción** de la aplicación (no la Public Key: esta integración no la necesita en el cliente).
3. En el backend configurá `MP_ACCESS_TOKEN=APP_USR-...`, `MP_CURRENCY=ARS` y `MP_SANDBOX=0`.
4. Reiniciá/redeployá el backend y verificá que `/health` muestre `mercadopago: true`.
5. Configurá el juego con `provider: "mercadopago"` y `backend_url: "https://tu-backend..."`.

No hace falta configurar webhooks: al consultar una orden, el backend busca pagos aprobados de Mercado Pago con `external_reference` igual al identificador firmado de la orden y comprueba moneda, importe exacto y que no esté reembolsado. Para pruebas con dinero ficticio, usá credenciales de prueba de Mercado Pago y `MP_SANDBOX=1`.

## 3. Configurar itch.io

1. En itch.io creá/editá el producto que vendés como **Pase Premium** (pago o “pay what you want” con mínimo mayor a cero) y subí al menos un archivo descargable, por ejemplo un PDF con instrucciones y el recordatorio de pegar la clave en el juego.
2. Anotá el **ID numérico** del producto: aparece en la URL del panel del juego (`https://itch.io/dashboard/game/1234567`).
3. Generá una **API key** en la configuración de tu cuenta de itch.io.
4. En el backend configurá `ITCH_API_KEY`, `ITCH_GAME_ID` e `ITCH_PRODUCT_URL=https://tu-usuario.itch.io/tormenta-de-globos` (o la URL real del producto). No hace falta `MP_ACCESS_TOKEN` si solo usás itch.io.
5. Desplegá y verificá que `/health` muestre `itchio: true`.
6. Configurá el juego con `provider: "itchio"` y `backend_url` apuntando al backend.

El backend consulta `GET https://api.itch.io/games/{ITCH_GAME_ID}/download_keys?download_key=...` con `Authorization: Bearer ITCH_API_KEY`, tal como indica la API oficial de itch.io. La clave es el código largo que aparece después de `/download/` en la URL que recibe el comprador.

## 4. Conectar el juego

Editá `assets/payments_config.json` antes de exportar:

```json
{
  "provider": "mercadopago",
  "backend_url": "https://tu-backend-https.example.com",
  "currency": "ARS",
  "itch_url": "https://tu-usuario.itch.io/tormenta-de-globos",
  "poll_seconds": 2.0
}
```

- `provider`: `"test"`, `"mercadopago"` o `"itchio"`.
- `backend_url`: URL HTTPS pública del backend (sin barra final).
- `itch_url`: página de venta del Pase Premium (para el botón “Abrir en itch.io”).
- `poll_seconds`: cada cuánto consulta el juego una orden de Mercado Pago (0,15 a 10 segundos).

Para probar sin reexportar, se pueden usar las variables de entorno `TORMENTA_PAYMENTS_PROVIDER`, `TORMENTA_PAYMENTS_BACKEND`, `TORMENTA_PAYMENTS_CURRENCY`, `TORMENTA_PAYMENTS_ITCH_URL` y `TORMENTA_PAYMENTS_POLL`.

Después de cambiar la configuración, exportá de nuevo el ejecutable para que el archivo quede incluido.

## 5. Probar antes de publicar

Pruebas automáticas del backend (con simuladores locales, sin tocar servicios reales):

```bash
cd payments-backend
python test_server.py
```

Prueba local del servidor:

```bash
cd payments-backend
ORDER_SECRET=dev-secret python server.py
# En otra terminal:
curl http://127.0.0.1:8787/health
curl http://127.0.0.1:8787/api/catalog
```

Checklist de salida real:

1. `/health` público por HTTPS responde `ok: true` y la plataforma deseada en `true`.
2. En Mercado Pago: hacé una compra real pequeña, verificá que el juego muestre “PAGO CONFIRMADO”, que el objeto aparezca en Inventario y que reiniciar la ranura lo conserve. Revisá también que una orden abandonada quede como pendiente y pueda reabrirse.
3. En itch.io: comprá el Pase con una cuenta de prueba, copiá la clave de la URL de descarga, pegala en el juego y verificá que se activen las 3 armas y los 4 poderes. Probá una clave inválida y comprobá que no conceda nada.
4. Confirmá que `assets/payments_config.json` dentro del ejecutable exportado tiene el proveedor y la URL correctos (no `test`).
5. Si el backend usa plan gratuito con suspensión, tené en cuenta la demora del primer request; para producción pagá hosting estable.

## Seguridad y alcance

- Los precios se leen de `prices.json` en el servidor; el cliente no puede elegirlos.
- El Access Token de Mercado Pago y la API key de itch.io quedan solo en variables de entorno del servidor.
- El backend no guarda datos personales ni tarjetas. El token de cliente es aleatorio y se guarda en `user://tormenta_globos_payments.cfg` para asociar órdenes pendientes.
- Las órdenes pendientes vencen a los 7 días en el cliente; el backend no necesita base de datos porque la orden viaja firmada con HMAC.
- Si cambiás `ORDER_SECRET`, las órdenes pendientes viejas dejan de validarse: conviene definir un secreto fijo en producción.
- El servidor permite CORS abierto porque también sirve las páginas de resultado; no expone secretos en esas respuestas.
- Para cobrar en otra moneda, cambiá `MP_CURRENCY` y los precios de `prices.json` de forma coherente.