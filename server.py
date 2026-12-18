#!/usr/bin/env python3
"""Backend de pagos para Tormenta de Globos.

Usa solo la biblioteca estandar de Python 3.10+:
  - Mercado Pago Checkout Pro (preferencias + consulta de pagos)
  - Verificacion de claves de descarga de itch.io
No guarda base de datos: las ordenes se firman con HMAC y se verifican
contra la API del proveedor. Solo se debe exponer por HTTPS.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parent
MAX_BODY_BYTES = 64 * 1024
CLIENT_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
ITCH_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,160}$")
ORDER_RE = re.compile(r"^[A-Za-z0-9_.-]{20,512}$")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "si", "sí", "on")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Settings:
    order_secret: str
    public_base_url: str
    mp_access_token: str = ""
    mp_currency: str = "ARS"
    mp_sandbox: bool = False
    mp_api_base: str = "https://api.mercadopago.com"
    itch_api_key: str = ""
    itch_game_id: int = 0
    itch_product_url: str = ""
    itch_api_base: str = "https://api.itch.io"

    @classmethod
    def from_env(cls, port: int = 8787) -> "Settings":
        public = (
            os.environ.get("PUBLIC_BASE_URL")
            or os.environ.get("RENDER_EXTERNAL_URL")
            or f"http://127.0.0.1:{port}"
        ).strip().rstrip("/")
        secret = os.environ.get("ORDER_SECRET", "").strip()
        if not secret:
            secret = secrets.token_hex(32)
            print(
                "[payments] AVISO: ORDER_SECRET no esta configurado; usando uno temporal. "
                "Las ordenes pendientes dejaran de ser validas al reiniciar.",
                file=sys.stderr,
            )
        try:
            itch_game_id = int(os.environ.get("ITCH_GAME_ID", "0") or "0")
        except ValueError:
            itch_game_id = 0
        return cls(
            order_secret=secret,
            public_base_url=public,
            mp_access_token=os.environ.get("MP_ACCESS_TOKEN", "").strip(),
            mp_currency=(os.environ.get("MP_CURRENCY", "ARS") or "ARS").strip().upper(),
            mp_sandbox=env_bool("MP_SANDBOX", False),
            mp_api_base=(os.environ.get("MP_API_BASE", "https://api.mercadopago.com") or "").rstrip("/"),
            itch_api_key=os.environ.get("ITCH_API_KEY", "").strip(),
            itch_game_id=max(0, itch_game_id),
            itch_product_url=os.environ.get("ITCH_PRODUCT_URL", "").strip(),
            itch_api_base=(os.environ.get("ITCH_API_BASE", "https://api.itch.io") or "").rstrip("/"),
        )


def load_catalog(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"No se pudo leer {path}: {exc}") from exc
    currency = str(raw.get("currency", "ARS")).strip().upper() or "ARS"
    items_raw = raw.get("items")
    if not isinstance(items_raw, list) or not items_raw:
        raise RuntimeError("prices.json debe contener una lista 'items' no vacia")
    items: dict[str, dict[str, Any]] = {}
    for entry in items_raw:
        if not isinstance(entry, dict):
            raise RuntimeError("Cada item de prices.json debe ser un objeto")
        item_id = str(entry.get("id", "")).strip()
        if not item_id:
            raise RuntimeError("Item sin id en prices.json")
        if item_id in items:
            raise RuntimeError(f"Item duplicado en prices.json: {item_id}")
        try:
            price = int(entry.get("price", 0))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Precio invalido para {item_id}") from exc
        if price <= 0:
            raise RuntimeError(f"El precio de {item_id} debe ser mayor a cero")
        items[item_id] = {
            "id": item_id,
            "name": str(entry.get("name") or item_id).strip(),
            "price": price,
        }
    pass_raw = raw.get("itch_pass") or {}
    grants_raw = pass_raw.get("grants") if isinstance(pass_raw, dict) else []
    grants = [str(x).strip() for x in grants_raw] if isinstance(grants_raw, list) else []
    grants = [x for x in grants if x in items]
    for grant in grants:
        if "cash" in grant:
            raise RuntimeError("itch_pass.grants no puede incluir paquetes de efectivo")
    return {
        "currency": currency,
        "items": items,
        "itch_pass": {
            "name": str((pass_raw or {}).get("name") or "Pase Premium") if isinstance(pass_raw, dict) else "Pase Premium",
            "grants": grants,
        },
    }


def format_price(amount: int, currency: str) -> str:
    cur = currency.upper()
    grouped = f"{amount:,}".replace(",", ".")
    return f"${grouped} {cur}"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


class PaymentService:
    def __init__(self, settings: Settings, catalog: dict[str, Any], opener: Optional[Any] = None):
        self.settings = settings
        self.catalog = catalog
        self._open = opener or urllib.request.urlopen

    # ---------- configuracion / catalogo ----------

    def providers(self) -> dict[str, bool]:
        return {
            "mercadopago": bool(self.settings.mp_access_token and self.settings.order_secret),
            "itchio": bool(
                self.settings.itch_api_key
                and self.settings.itch_game_id > 0
                and bool(self.catalog["itch_pass"]["grants"])
                and self.settings.order_secret
            ),
        }

    def catalog_payload(self) -> dict[str, Any]:
        currency = self.catalog["currency"]
        items = {}
        for item_id, item in self.catalog["items"].items():
            items[item_id] = {
                "price": int(item["price"]),
                "price_label": format_price(int(item["price"]), currency),
                "currency": currency,
            }
        itch_pass = self.catalog["itch_pass"]
        return {
            "ok": True,
            "providers": self.providers(),
            "currency": currency,
            "items": items,
            "itch": {
                "url": self.settings.itch_product_url,
                "pass_name": itch_pass["name"],
                "grants": list(itch_pass["grants"]),
            },
        }

    # ---------- firma de ordenes ----------

    def _client_fingerprint(self, client_token: str) -> str:
        return hmac.new(
            self.settings.order_secret.encode("utf-8"),
            ("client:" + client_token).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]

    def _make_order_id(self, item_id: str, slot: int, client_token: str) -> str:
        payload = {
            "v": 1,
            "i": item_id,
            "s": slot,
            "f": self._client_fingerprint(client_token),
            "t": int(time.time()),
        }
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        body = _b64url_encode(raw)
        sig = _b64url_encode(
            hmac.new(
                self.settings.order_secret.encode("utf-8"),
                body.encode("ascii"),
                hashlib.sha256,
            ).digest()[:16]
        )
        return body + "." + sig

    def verify_order_id(self, order_id: str, client_token: str) -> dict[str, Any]:
        if not ORDER_RE.match(order_id or ""):
            raise ApiError(400, "Orden de pago invalida")
        parts = order_id.split(".")
        if len(parts) != 2:
            raise ApiError(400, "Orden de pago invalida")
        expected = _b64url_encode(
            hmac.new(
                self.settings.order_secret.encode("utf-8"),
                parts[0].encode("ascii"),
                hashlib.sha256,
            ).digest()[:16]
        )
        if not hmac.compare_digest(parts[1], expected):
            raise ApiError(403, "La firma de la orden no es valida")
        try:
            payload = json.loads(_b64url_decode(parts[0]).decode("utf-8"))
        except Exception as exc:
            raise ApiError(400, "Orden de pago invalida") from exc
        if not isinstance(payload, dict) or payload.get("v") != 1:
            raise ApiError(400, "Version de orden no soportada")
        if not CLIENT_TOKEN_RE.match(client_token or ""):
            raise ApiError(403, "Token de cliente invalido")
        if not hmac.compare_digest(str(payload.get("f", "")), self._client_fingerprint(client_token)):
            raise ApiError(403, "La orden no pertenece a este cliente")
        item_id = str(payload.get("i", ""))
        slot = payload.get("s")
        if item_id not in self.catalog["items"] or not isinstance(slot, int) or slot < 1 or slot > 4:
            raise ApiError(400, "Contenido de orden invalido")
        return payload

    # ---------- transporte a proveedores ----------

    def _request_json(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        payload: Optional[dict[str, Any]] = None,
        timeout: float = 20.0,
    ) -> tuple[int, dict[str, Any]]:
        data = None
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._open(request, timeout=timeout) as response:
                raw = response.read()
                status = int(getattr(response, "status", 200))
                if not raw:
                    return status, {}
                parsed = json.loads(raw.decode("utf-8"))
                return status, parsed if isinstance(parsed, dict) else {"data": parsed}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            detail = ""
            try:
                parsed_err = json.loads(raw.decode("utf-8"))
                if isinstance(parsed_err, dict):
                    detail = str(parsed_err.get("message") or parsed_err.get("error") or parsed_err)[:300]
                else:
                    detail = str(parsed_err)[:300]
            except Exception:
                detail = raw.decode("utf-8", "replace")[:300]
            print(f"[payments] HTTP {exc.code} desde proveedor: {detail}", file=sys.stderr)
            raise ApiError(502, "El proveedor de pago rechazo la solicitud") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[payments] Error de conexion con proveedor: {exc}", file=sys.stderr)
            raise ApiError(502, "No se pudo conectar con el proveedor de pago") from exc

    def _mp_json(self, method: str, path: str, payload: Optional[dict[str, Any]] = None,
                 idempotency_key: str = "") -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.settings.mp_access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "TormentaDeGlobosPayments/1.0",
        }
        if idempotency_key:
            headers["X-Idempotency-Key"] = idempotency_key
        _, data = self._request_json(method, self.settings.mp_api_base + path, headers, payload)
        return data

    def _itch_json(self, path: str) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.settings.itch_api_key}",
            "Accept": "application/json",
            "User-Agent": "TormentaDeGlobosPayments/1.0",
        }
        _, data = self._request_json("GET", self.settings.itch_api_base + path, headers)
        return data

    # ---------- Mercado Pago ----------

    @staticmethod
    def _validate_client_token(value: Any) -> str:
        token = str(value or "").strip()
        if not CLIENT_TOKEN_RE.match(token):
            raise ApiError(400, "Token de cliente invalido")
        return token

    def _validate_slot(self, value: Any) -> int:
        try:
            slot = int(value)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "Ranura invalida") from exc
        if slot < 1 or slot > 4:
            raise ApiError(400, "Ranura invalida")
        return slot

    def create_mp_order(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.mp_access_token:
            raise ApiError(503, "Mercado Pago no esta configurado en el servidor")
        item_id = str(body.get("item_id", "")).strip()
        item = self.catalog["items"].get(item_id)
        if item is None:
            raise ApiError(400, "Articulo desconocido")
        slot = self._validate_slot(body.get("slot"))
        client_token = self._validate_client_token(body.get("client_token"))
        currency = self.catalog["currency"]
        price = int(item["price"])
        order_id = self._make_order_id(item_id, slot, client_token)
        public = self.settings.public_base_url.rstrip("/")
        back_query = "order=" + urllib.parse.quote(order_id, safe="")
        preference: dict[str, Any] = {
            "items": [
                {
                    "id": item_id,
                    "title": ("Tormenta de Globos - " + str(item["name"]))[:250],
                    "description": "Contenido premium para Tormenta de Globos",
                    "quantity": 1,
                    "currency_id": currency,
                    "unit_price": price,
                }
            ],
            "external_reference": order_id,
            "statement_descriptor": "TORMENTA GLOBOS",
            "back_urls": {
                "success": f"{public}/payment-result?result=success&{back_query}",
                "pending": f"{public}/payment-result?result=pending&{back_query}",
                "failure": f"{public}/payment-result?result=failure&{back_query}",
            },
        }
        if public.startswith("https://"):
            preference["auto_return"] = "approved"
        result = self._mp_json(
            "POST",
            "/checkout/preferences",
            preference,
            idempotency_key=order_id,
        )
        init_point = str(result.get("init_point") or "")
        sandbox_point = str(result.get("sandbox_init_point") or "")
        checkout_url = sandbox_point if (self.settings.mp_sandbox and sandbox_point) else init_point
        if not checkout_url:
            raise ApiError(502, "Mercado Pago no devolvio un enlace de pago")
        return {
            "order_id": order_id,
            "slot": slot,
            "item_id": item_id,
            "checkout_url": checkout_url,
            "price": price,
            "currency": currency,
            "price_label": format_price(price, currency),
            "sandbox": self.settings.mp_sandbox,
        }

    @staticmethod
    def _decimal(value: Any) -> Optional[Decimal]:
        try:
            return Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None

    def check_mp_order(self, order_id: str, client_token: str) -> dict[str, Any]:
        if not self.settings.mp_access_token:
            raise ApiError(503, "Mercado Pago no esta configurado en el servidor")
        payload = self.verify_order_id(order_id, self._validate_client_token(client_token))
        item_id = str(payload["i"])
        slot = int(payload["s"])
        item = self.catalog["items"].get(item_id)
        if item is None:
            raise ApiError(410, "El articulo de esta orden ya no esta disponible")
        currency = self.catalog["currency"]
        expected_amount = self._decimal(item["price"])
        query = urllib.parse.urlencode(
            {
                "external_reference": order_id,
                "status": "approved",
                "sort": "date_created",
                "criteria": "desc",
                "limit": 20,
            }
        )
        search = self._mp_json("GET", "/v1/payments/search?" + query)
        results = search.get("results") or []
        if isinstance(results, list):
            for payment in results:
                if not isinstance(payment, dict):
                    continue
                if str(payment.get("status", "")) != "approved":
                    continue
                if str(payment.get("external_reference", "")) != order_id:
                    continue
                if str(payment.get("currency_id", "")).upper() != currency:
                    continue
                amount = self._decimal(payment.get("transaction_amount"))
                if amount is None or expected_amount is None or amount != expected_amount:
                    continue
                refunded = self._decimal(payment.get("transaction_amount_refunded", 0)) or Decimal(0)
                if refunded >= amount:
                    continue
                return {
                    "status": "paid",
                    "order_id": order_id,
                    "entitlement": {
                        "order_id": order_id,
                        "item_id": item_id,
                        "slot": slot,
                        "payment_id": str(payment.get("id", "")),
                        "paid_at": str(payment.get("date_approved", "")),
                        "source": "mercadopago",
                    },
                }
        return {"status": "pending", "order_id": order_id}

    # ---------- itch.io ----------

    def _validate_itch_key(self, value: Any) -> str:
        key = str(value or "").strip()
        if not ITCH_KEY_RE.match(key):
            raise ApiError(400, "Clave de itch.io invalida")
        return key

    def claim_itch(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self.settings.itch_api_key or self.settings.itch_game_id <= 0:
            raise ApiError(503, "itch.io no esta configurado en el servidor")
        key = self._validate_itch_key(body.get("download_key") or body.get("key"))
        slot = self._validate_slot(body.get("slot"))
        client_token = self._validate_client_token(body.get("client_token"))
        query = urllib.parse.urlencode({"download_key": key})
        url = f"/games/{self.settings.itch_game_id}/download_keys?{query}"
        try:
            result = self._itch_json(url)
        except ApiError as exc:
            if exc.status == 502:
                # La API de itch.io devuelve 400/404 para claves invalidas.
                raise ApiError(400, "La clave de itch.io no es valida o no corresponde a este producto") from exc
            raise
        if isinstance(result.get("errors"), list) and result["errors"]:
            raise ApiError(400, "La clave de itch.io no es valida o no corresponde a este producto")
        download_key = result.get("download_key")
        if not isinstance(download_key, dict):
            raise ApiError(400, "La clave de itch.io no es valida o no corresponde a este producto")
        try:
            returned_game_id = int(download_key.get("game_id", 0))
        except (TypeError, ValueError):
            returned_game_id = 0
        if returned_game_id != self.settings.itch_game_id:
            raise ApiError(400, "La clave pertenece a otro producto de itch.io")
        returned_key = str(download_key.get("key", ""))
        if returned_key and returned_key != key:
            raise ApiError(400, "La clave de itch.io no coincide")
        grants = list(self.catalog["itch_pass"]["grants"])
        if not grants:
            raise ApiError(503, "El Pase Premium no tiene contenido configurado")
        order_id = "itch-" + hmac.new(
            self.settings.order_secret.encode("utf-8"),
            ("itch:" + key + ":" + self._client_fingerprint(client_token)).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]
        return {
            "status": "verified",
            "order_id": order_id,
            "entitlement": {
                "order_id": order_id,
                "item_id": "premium_pass",
                "slot": slot,
                "source": "itchio",
                "grant_items": grants,
            },
        }


# ---------- HTTP ----------


def _result_page(result: str) -> str:
    result = result.lower()
    if result == "success":
        title = "Pago recibido"
        body = "Mercado Pago aprob&oacute; el pago. Volv&eacute; a Tormenta de Globos: la compra se acredita autom&aacute;ticamente."
        color = "#7dffb0"
    elif result == "failure":
        title = "Pago no completado"
        body = "El pago no se realiz&oacute;. Pod&eacute;s volver al juego e intentarlo de nuevo."
        color = "#ff8b9c"
    else:
        title = "Pago pendiente"
        body = "Mercado Pago todav&iacute;a est&aacute; procesando el pago. Volv&eacute; al juego; se confirma solo."
        color = "#ffd166"
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Tormenta de Globos - {html.escape(title)}</title>
<style>
body{{margin:0;background:#070b1f;color:#eef6ff;font-family:Segoe UI,Arial,sans-serif;display:grid;place-items:center;min-height:100vh}}
main{{max-width:560px;margin:24px;padding:30px;border:2px solid {color};background:#0e1638;box-shadow:8px 8px 0 #02040d;text-align:center}}
h1{{margin:0 0 12px;color:{color};font-size:28px}}p{{line-height:1.55;margin:0 0 18px}}
a{{display:inline-block;padding:12px 18px;background:{color};color:#07101f;text-decoration:none;font-weight:700}}
</style></head><body><main><h1>{html.escape(title)}</h1><p>{body}</p>
<p>Cerr&aacute; esta pesta&ntilde;a y volv&eacute; a la ventana del juego.</p>
</main></body></html>"""


def _landing_page() -> str:
    return """<!doctype html><html lang="es"><head><meta charset="utf-8"><title>Tormenta de Globos - Pagos</title>
<style>body{margin:0;background:#070b1f;color:#eef6ff;font-family:Segoe UI,Arial,sans-serif;display:grid;place-items:center;min-height:100vh}
main{max-width:560px;margin:24px;padding:28px;border:2px solid #6ba8ff;background:#0e1638;box-shadow:8px 8px 0 #02040d}
h1{color:#ffd979}code{color:#7dffb0}</style></head><body><main>
<h1>Servidor de pagos de Tormenta de Globos</h1>
<p>Este servidor procesa pagos de la Tienda Premium. Si llegaste ac&aacute;, pod&eacute;s cerrar esta pesta&ntilde;a y volver al juego.</p>
<p>Estado: <code>operativo</code></p></main></body></html>"""


class PaymentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], service: PaymentService):
        self.service = service
        super().__init__(address, PaymentHandler)


class PaymentHandler(BaseHTTPRequestHandler):
    server_version = "TormentaPayments/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def service(self) -> PaymentService:
        return self.server.service  # type: ignore[attr-defined]

    # No registrar tokens que viajan en la query string.
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        path = urllib.parse.urlsplit(self.path).path[:140]
        sys.stderr.write(f'[payments] "{self.command} {path}" {code}\n')

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_html(self, status: int, markup: str) -> None:
        self._send_bytes(status, markup.encode("utf-8"), "text/html; charset=utf-8")

    def _read_json(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len or "0")
        except ValueError as exc:
            raise ApiError(400, "Content-Length invalido") from exc
        if length <= 0:
            raise ApiError(400, "Falta el cuerpo JSON")
        if length > MAX_BODY_BYTES:
            raise ApiError(413, "El cuerpo de la solicitud es demasiado grande")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "JSON invalido") from exc
        if not isinstance(parsed, dict):
            raise ApiError(400, "Se esperaba un objeto JSON")
        return parsed

    def _handle(self, callback: Any) -> None:
        try:
            callback()
        except ApiError as exc:
            self._send_json(exc.status, {"error": exc.message})
        except Exception as exc:  # noqa: BLE001 - borde HTTP
            print(f"[payments] Error interno: {exc!r}", file=sys.stderr)
            self._send_json(500, {"error": "Error interno del servidor de pagos"})

    def do_OPTIONS(self) -> None:
        self._send_bytes(204, b"", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:
        self._handle(self._route_get)

    def do_GET(self) -> None:
        self._handle(self._route_get)

    def _route_get(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if path == "/health":
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "tormenta-de-globos-payments",
                    "providers": self.service.providers(),
                },
            )
            return
        if path == "/":
            self._send_html(200, _landing_page())
            return
        if path == "/payment-result":
            result = (query.get("result") or ["pending"])[0]
            self._send_html(200, _result_page(result))
            return
        if path == "/api/catalog":
            self._send_json(200, self.service.catalog_payload())
            return
        if path.startswith("/api/orders/"):
            order_id = urllib.parse.unquote(path[len("/api/orders/") :]).strip("/")
            token = (query.get("token") or [""])[0]
            if not order_id:
                raise ApiError(400, "Falta la orden")
            result = self.service.check_mp_order(order_id, token)
            self._send_json(200, result)
            return
        raise ApiError(404, "Ruta no encontrada")

    def do_POST(self) -> None:
        self._handle(self._route_post)

    def _route_post(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if path == "/api/orders":
            body = self._read_json()
            result = self.service.create_mp_order(body)
            self._send_json(201, result)
            return
        if path == "/api/itch/claim":
            body = self._read_json()
            result = self.service.claim_itch(body)
            self._send_json(200, result)
            return
        raise ApiError(404, "Ruta no encontrada")


def create_server(service: PaymentService, host: str = "0.0.0.0", port: int = 8787) -> PaymentHTTPServer:
    return PaymentHTTPServer((host, port), service)


def main() -> None:
    try:
        port = int(os.environ.get("PORT", "8787") or "8787")
    except ValueError:
        port = 8787
    settings = Settings.from_env(port=port)
    prices_path = Path(os.environ.get("PRICES_FILE") or (ROOT / "prices.json"))
    catalog = load_catalog(prices_path)
    service = PaymentService(settings, catalog)
    server = create_server(service, host="0.0.0.0", port=port)
    print(
        f"[payments] Escuchando en 0.0.0.0:{port} | "
        f"mercadopago={service.providers()['mercadopago']} itchio={service.providers()['itchio']}",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()