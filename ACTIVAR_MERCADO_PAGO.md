# Activar compras reales con Mercado Pago

Esta guia deja el backend publicado con **Checkout Pro** y `MP_SANDBOX=0` (cobros reales en ARS). El Access Token se carga solamente en el hosting; nunca se pega en el juego, en el chat ni en `export_presets.cfg`.

## 1. Conseguir el Access Token de produccion

1. Entra a https://www.mercadopago.com.ar/developers/panel/app con tu cuenta de Mercado Pago.
2. Crea una aplicacion (por ejemplo `Tormenta de Globos`).
3. Abre **Credenciales de produccion** y copia el **Access Token** (empieza con `APP_USR-`). La Public Key no se usa en esta integracion.
4. Si Mercado Pago te pide completar identidad o datos de negocio para recibir dinero, completa esa verificacion en tu cuenta.

## 2. Publicar el backend en Render

1. Crea un repositorio privado en GitHub y subi el contenido de la carpeta `payments-backend` (`server.py`, `prices.json`, `render.yaml` y el resto de archivos).
2. En https://dashboard.render.com elegi **New > Blueprint** y selecciona ese repositorio. Render lee `render.yaml` y crea el servicio `tormenta-de-globos-pagos`.
3. Cuando pida las variables, completa:
   - `MP_ACCESS_TOKEN`: el Access Token de produccion que copiaste.
   - `MP_CURRENCY`: `ARS`.
   - `MP_SANDBOX`: `0` (cero = dinero real).
   - `ORDER_SECRET`: deja el valor generado por Render; no lo cambies despues.
   - Las variables de itch.io pueden quedar vacias.
4. Aplica el Blueprint y espera a que el despliegue termine.
5. Abre en el navegador:

   `https://TU-SERVICIO.onrender.com/health`

   Tiene que responder algo parecido a:

   ```json
   {"ok":true,"service":"tormenta-de-globos-payments","providers":{"mercadopago":true,"itchio":false}}
   ```

   Si `mercadopago` aparece en `false`, revisa que el Access Token este bien cargado en Render y volve a desplegar.

> El plan gratuito de Render puede dormirse por inactividad: la primera compra tarda unos segundos en despertar. Para un lanzamiento publico conviene un plan pago o un VPS con HTTPS.

## 3. Conectar el juego

Cuando `/health` responda `mercadopago: true`, pasame **solo la URL publica del backend** (por ejemplo `https://tormenta-de-globos-pagos.onrender.com`). No hace falta que me envies el Access Token.

Con esa URL se actualiza `assets/payments_config.json` a:

```json
{
  "provider": "mercadopago",
  "backend_url": "https://TU-SERVICIO.onrender.com",
  "currency": "ARS",
  "itch_url": "",
  "poll_seconds": 2.0
}
```

Despues se reexporta e instala el juego. La tienda deja de mostrar `MODO PRUEBA`: aparece el estado de Mercado Pago, los precios en ARS y el boton de compra.

## 4. Prueba antes de compartir el juego

1. Abri la Tienda Premium (`P`) con el juego conectado.
2. Compra primero un paquete barato (por ejemplo el de +$100) con dinero real.
3. Verifica que el juego muestre `PAGO CONFIRMADO`, que el efectivo se sume una sola vez y que siga igual al cerrar y abrir el juego.
4. Revisa que una compra abandonada quede como `PAGO PENDIENTE` y se pueda reabrir.
5. Si todo esta bien, ya podes vender las armas, poderes y paquetes desde el ejecutable configurado.

## Seguridad

- No compartas `MP_ACCESS_TOKEN` ni `ORDER_SECRET` por chat, capturas o codigo.
- Si alguna credencial se filtra, regenerala en Mercado Pago/Render y volve a desplegar.
- El precio siempre se toma de `prices.json` en el servidor; el juego no puede cambiarlo.
- El pago se acredita solo si Mercado Pago informa `approved`, misma moneda, mismo monto y sin reembolso total.