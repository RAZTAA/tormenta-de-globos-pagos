#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import server  # noqa: E402


class MockExternal:
    def __init__(self) -> None:
        self.preferences: list[dict] = []
        self.search_queries: list[dict] = []
        self.payments: list[dict] = []
        self.pref_headers: list[dict] = []
        self.itch_queries: list[dict] = []
        self.itch_auth: list[str] = []
        self.valid_itch_key = "GOOD-KEY-123"
        self.itch_game_id = 12345
        self.mp_server = self._start(self._mp_handler())
        self.itch_server = self._start(self._itch_handler())
        self.mp_port = self.mp_server.server_address[1]
        self.itch_port = self.itch_server.server_address[1]

    def _start(self, handler_cls):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        srv.daemon_threads = True
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        return srv

    def close(self) -> None:
        for srv in (self.mp_server, self.itch_server):
            srv.shutdown()
            srv.server_close()

    def _mp_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _json(self, status: int, payload: dict) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path == "/checkout/preferences":
                    outer.preferences.append(body)
                    outer.pref_headers.append({k.lower(): v for k, v in self.headers.items()})
                    self._json(201, {
                        "id": "pref-1",
                        "init_point": "https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=1",
                        "sandbox_init_point": "https://sandbox.mercadopago.com.ar/checkout/v1/redirect?pref_id=1",
                    })
                    return
                self._json(404, {"message": "not found"})

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path == "/v1/payments/search":
                    outer.search_queries.append(urllib.parse.parse_qs(parsed.query))
                    self._json(200, {"results": outer.payments})
                    return
                self._json(404, {"message": "not found"})

        return Handler

    def _itch_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _json(self, status: int, payload: dict) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                outer.itch_auth.append(self.headers.get("Authorization", ""))
                if parsed.path == f"/games/{outer.itch_game_id}/download_keys":
                    query = urllib.parse.parse_qs(parsed.query)
                    outer.itch_queries.append(query)
                    key = (query.get("download_key") or [""])[0]
                    if key == outer.valid_itch_key:
                        self._json(200, {"download_key": {
                            "id": 55, "key": key, "game_id": outer.itch_game_id, "downloads": 1,
                            "owner": {"username": "comprador"},
                        }})
                    else:
                        self._json(200, {"errors": ["invalid download key"]})
                    return
                self._json(404, {"errors": ["not found"]})

        return Handler


class PaymentServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mock = MockExternal()
        cls.catalog = server.load_catalog(HERE / "prices.json")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.mock.close()

    def setUp(self) -> None:
        self.mock.preferences.clear()
        self.mock.search_queries.clear()
        self.mock.payments.clear()
        self.mock.pref_headers.clear()
        self.mock.itch_queries.clear()
        self.mock.itch_auth.clear()
        self.settings = server.Settings(
            order_secret="s" * 64,
            public_base_url="https://pay.example",
            mp_access_token="APP_USR-test-token",
            mp_currency="ARS",
            mp_sandbox=False,
            mp_api_base=f"http://127.0.0.1:{self.mock.mp_port}",
            itch_api_key="itch-secret-key",
            itch_game_id=12345,
            itch_product_url="https://demo.itch.io/tormenta-de-globos",
            itch_api_base=f"http://127.0.0.1:{self.mock.itch_port}",
        )
        self.service = server.PaymentService(self.settings, self.catalog)
        self.token = "client_token_1234567890abcdef"

    def test_catalog_payload(self) -> None:
        payload = self.service.catalog_payload()
        self.assertTrue(payload["providers"]["mercadopago"])
        self.assertTrue(payload["providers"]["itchio"])
        self.assertEqual(payload["currency"], "ARS")
        self.assertEqual(payload["items"]["premium_railgun"]["price"], 6990)
        self.assertEqual(payload["items"]["premium_railgun"]["price_label"], "$6.990 ARS")
        self.assertEqual(len(payload["itch"]["grants"]), 7)
        self.assertEqual(payload["itch"]["url"], "https://demo.itch.io/tormenta-de-globos")

    def test_order_signature_and_tampering(self) -> None:
        order_id = self.service._make_order_id("premium_ametralladora", 2, self.token)
        payload = self.service.verify_order_id(order_id, self.token)
        self.assertEqual(payload["i"], "premium_ametralladora")
        self.assertEqual(payload["s"], 2)
        with self.assertRaises(server.ApiError):
            self.service.verify_order_id(order_id, "other_token_1234567890abcdef")
        bad = order_id[:-1] + ("A" if order_id[-1] != "A" else "B")
        with self.assertRaises(server.ApiError):
            self.service.verify_order_id(bad, self.token)

    def test_mercadopago_create_order(self) -> None:
        result = self.service.create_mp_order({
            "item_id": "premium_railgun", "slot": 2, "client_token": self.token, "player_name": "RAZTAX",
        })
        self.assertEqual(result["item_id"], "premium_railgun")
        self.assertEqual(result["slot"], 2)
        self.assertEqual(result["price"], 6990)
        self.assertEqual(result["price_label"], "$6.990 ARS")
        self.assertEqual(result["checkout_url"], "https://www.mercadopago.com.ar/checkout/v1/redirect?pref_id=1")
        self.assertEqual(len(self.mock.preferences), 1)
        pref = self.mock.preferences[0]
        self.assertEqual(pref["external_reference"], result["order_id"])
        self.assertEqual(pref["items"][0]["currency_id"], "ARS")
        self.assertEqual(pref["items"][0]["unit_price"], 6990)
        self.assertIn("payment-result", pref["back_urls"]["success"])
        self.assertEqual(pref["auto_return"], "approved")
        self.assertEqual(self.mock.pref_headers[0]["authorization"], "Bearer APP_USR-test-token")
        self.assertEqual(self.mock.pref_headers[0]["x-idempotency-key"], result["order_id"])

    def test_mercadopago_sandbox_checkout(self) -> None:
        settings = server.Settings(**{**self.settings.__dict__, "mp_sandbox": True})
        service = server.PaymentService(settings, self.catalog)
        result = service.create_mp_order({"item_id": "premium_cash_100", "slot": 1, "client_token": self.token})
        self.assertTrue(result["sandbox"])
        self.assertIn("sandbox.mercadopago", result["checkout_url"])

    def test_check_order_pending_and_paid(self) -> None:
        created = self.service.create_mp_order({"item_id": "premium_dragon", "slot": 3, "client_token": self.token})
        order_id = created["order_id"]
        pending = self.service.check_mp_order(order_id, self.token)
        self.assertEqual(pending["status"], "pending")

        self.mock.payments[:] = [{
            "id": 987654, "status": "approved", "external_reference": order_id,
            "currency_id": "ARS", "transaction_amount": 5990, "transaction_amount_refunded": 0,
            "date_approved": "2026-12-18T12:00:00.000-03:00",
        }]
        paid = self.service.check_mp_order(order_id, self.token)
        self.assertEqual(paid["status"], "paid")
        self.assertEqual(paid["entitlement"]["item_id"], "premium_dragon")
        self.assertEqual(paid["entitlement"]["slot"], 3)
        self.assertEqual(paid["entitlement"]["payment_id"], "987654")
        self.assertEqual(self.mock.search_queries[-1]["external_reference"], [order_id])

        self.mock.payments[0]["transaction_amount"] = 100
        self.assertEqual(self.service.check_mp_order(order_id, self.token)["status"], "pending")
        self.mock.payments[0]["transaction_amount"] = 5990
        self.mock.payments[0]["currency_id"] = "USD"
        self.assertEqual(self.service.check_mp_order(order_id, self.token)["status"], "pending")
        self.mock.payments[0]["currency_id"] = "ARS"
        self.mock.payments[0]["transaction_amount_refunded"] = 5990
        self.assertEqual(self.service.check_mp_order(order_id, self.token)["status"], "pending")

    def test_itch_claim(self) -> None:
        result = self.service.claim_itch({
            "download_key": self.mock.valid_itch_key, "slot": 2, "client_token": self.token,
        })
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["order_id"].startswith("itch-"))
        self.assertEqual(result["entitlement"]["slot"], 2)
        self.assertEqual(len(result["entitlement"]["grant_items"]), 7)
        self.assertNotIn("premium_cash_100", result["entitlement"]["grant_items"])
        self.assertEqual(self.mock.itch_auth[0], "Bearer itch-secret-key")
        self.assertEqual(self.mock.itch_queries[0]["download_key"], [self.mock.valid_itch_key])
        with self.assertRaises(server.ApiError) as ctx:
            self.service.claim_itch({"download_key": "BAD-KEY-123", "slot": 1, "client_token": self.token})
        self.assertEqual(ctx.exception.status, 400)

    def test_missing_provider_config(self) -> None:
        settings = server.Settings(order_secret="s" * 64, public_base_url="https://pay.example")
        service = server.PaymentService(settings, self.catalog)
        self.assertEqual(service.providers(), {"mercadopago": False, "itchio": False})
        with self.assertRaises(server.ApiError) as ctx:
            service.create_mp_order({"item_id": "premium_dragon", "slot": 1, "client_token": self.token})
        self.assertEqual(ctx.exception.status, 503)
        with self.assertRaises(server.ApiError) as ctx:
            service.claim_itch({"download_key": self.mock.valid_itch_key, "slot": 1, "client_token": self.token})
        self.assertEqual(ctx.exception.status, 503)


class HttpRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mock = MockExternal()
        cls.catalog = server.load_catalog(HERE / "prices.json")
        settings = server.Settings(
            order_secret="http-secret-" + "x" * 50,
            public_base_url="https://pay.example",
            mp_access_token="APP_USR-http",
            mp_api_base=f"http://127.0.0.1:{cls.mock.mp_port}",
            itch_api_key="itch-http",
            itch_game_id=12345,
            itch_product_url="https://demo.itch.io/tormenta",
            itch_api_base=f"http://127.0.0.1:{cls.mock.itch_port}",
        )
        cls.service = server.PaymentService(settings, cls.catalog)
        cls.http = server.create_server(cls.service, host="127.0.0.1", port=0)
        cls.port = cls.http.server_address[1]
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.http.shutdown()
        cls.http.server_close()
        cls.mock.close()

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _request(self, method: str, path: str, body: dict | None = None, expected: int = 200):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self._url(path), data=data, method=method)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = resp.status
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw = exc.read()
            ctype = exc.headers.get("Content-Type", "")
        self.assertEqual(status, expected, raw.decode("utf-8", "replace"))
        return json.loads(raw.decode("utf-8")) if "json" in ctype else raw.decode("utf-8", "replace")

    def test_http_flow(self) -> None:
        health = self._request("GET", "/health")
        self.assertTrue(health["ok"])
        catalog = self._request("GET", "/api/catalog")
        self.assertIn("premium_ametralladora", catalog["items"])
        token = "http_client_token_1234567890"
        created = self._request("POST", "/api/orders", {
            "item_id": "premium_ametralladora", "slot": 1, "client_token": token,
        }, expected=201)
        self.assertEqual(created["price"], 4990)
        order_id = created["order_id"]
        pending = self._request("GET", f"/api/orders/{urllib.parse.quote(order_id)}?token={token}")
        self.assertEqual(pending["status"], "pending")
        self.mock.payments[:] = [{
            "id": 1, "status": "approved", "external_reference": order_id,
            "currency_id": "ARS", "transaction_amount": 4990,
        }]
        paid = self._request("GET", f"/api/orders/{urllib.parse.quote(order_id)}?token={token}")
        self.assertEqual(paid["status"], "paid")
        err = self._request("GET", f"/api/orders/{urllib.parse.quote(order_id)}?token=wrong_token_1234567890", expected=403)
        self.assertIn("error", err)
        claim = self._request("POST", "/api/itch/claim", {
            "download_key": self.mock.valid_itch_key, "slot": 4, "client_token": token,
        })
        self.assertEqual(claim["status"], "verified")
        html_page = self._request("GET", "/payment-result?result=success")
        self.assertIn("Pago recibido", html_page)
        missing = self._request("GET", "/nope", expected=404)
        self.assertIn("error", missing)


if __name__ == "__main__":
    unittest.main(verbosity=2)