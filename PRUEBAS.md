# Pruebas del backend de pagos

Comando:

```bash
cd payments-backend
python test_server.py
```

Resultado de la ultima ejecucion (18/12/2026): **8 pruebas, 8 aprobadas (`OK`)**.
Las pruebas usan simuladores locales de Mercado Pago y de itch.io: no cobran dinero real ni usan credenciales reales.

| # | Prueba | Que comprueba |
| --- | --- | --- |
| 1 | `test_catalog_payload` | `/api/catalog` informa ambos proveedores activos, moneda ARS, precios correctos (Railgun $6.990 ARS), URL de itch.io y exactamente 7 items del Pase Premium. |
| 2 | `test_order_signature_and_tampering` | El identificador de orden se verifica con HMAC; una orden modificada o usada con otro `client_token` se rechaza con 403. |
| 3 | `test_mercadopago_create_order` | Crear una orden de Mercado Pago llama a Checkout Pro con el precio del servidor, moneda ARS, `external_reference` firmada, `back_urls`, `auto_return`, Bearer del Access Token e `X-Idempotency-Key`. |
| 4 | `test_mercadopago_sandbox_checkout` | Con `MP_SANDBOX=1` se usa el enlace `sandbox.mercadopago` y se marca la orden como sandbox (no cobra dinero real). |
| 5 | `test_check_order_pending_and_paid` | Una orden sin pago queda `pending`; un pago `approved` con monto y moneda exactos pasa a `paid` y entrega el item y la ranura. Se rechazan monto incorrecto, moneda incorrecta y reembolso total. |
| 6 | `test_itch_claim` | Una clave valida se consulta en `GET /games/{id}/download_keys` con Bearer de itch.io, devuelve el Pase Premium con 7 items (sin paquetes de efectivo) y una clave invalida devuelve error 400. |
| 7 | `test_missing_provider_config` | Sin `MP_ACCESS_TOKEN` ni `ITCH_API_KEY`/`ITCH_GAME_ID`, el catalogo marca los proveedores como no disponibles y las compras/canjes responden 503. |
| 8 | `test_http_flow` | Flujo HTTP completo real contra el servidor local: `/health`, `/api/catalog`, crear orden (201), consultar pendiente, confirmar pago, rechazar token ajeno (403), canjear clave itch.io, pagina `/payment-result` y 404 en ruta inexistente. |

## Pruebas adicionales del cliente del juego

Ademas de las 8 del backend, se probaron con simuladores locales los tres modos del juego:

- **Modo prueba:** entrega contenido sin red ni backend.
- **Mercado Pago:** compra de efectivo y de arma, confirmacion automatica, idempotencia, credito a ranura activa e inactiva y persistencia al recargar.
- **itch.io:** rechazo de clave invalida, activacion del pase, 7 items desbloqueados sin efectivo y persistencia al recargar.