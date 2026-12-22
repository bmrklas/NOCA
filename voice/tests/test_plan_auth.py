# SPDX-License-Identifier: Apache-2.0
"""Offline authorization tests. In-memory browser, DPAPI double, no user accounts."""

import asyncio
import base64
import hashlib
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from vela import plan_auth as auth


def _vault(data, protect):
    # In-memory only. Exercise persisted identifier lookup without Windows DPAPI.
    if protect:
        handle = str(len(_vault.entries)).encode()
        _vault.entries[handle] = data
        return handle
    return _vault.entries[data]


class PlanAuthTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(65537, 2048)
        cls.jwk = jwt.algorithms.RSAAlgorithm.to_jwk(cls.key.public_key(), as_dict=True)
        cls.jwk.update(kid="test", alg="RS256", use="sig")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        _vault.entries = {}
        self.enterContext(patch.object(auth, "_dpapi", _vault))
        self.client = auth.PlanAuth(self.root)
        self.new_id = "oaiapp_test"
        self.params = {}
        self.issued = 0
        self.refresh = None
        self.scope = auth.SCOPE
        self.claims = {}
        self.revoked = None
        self.enterContext(patch.object(auth, "_authorize", self.authorize))
        factory = httpx.AsyncClient
        self.enterContext(
            patch.object(
                httpx,
                "AsyncClient",
                side_effect=lambda **kwargs: factory(
                    transport=httpx.MockTransport(self.respond), **kwargs
                ),
            )
        )

    async def authorize(self, params):
        self.params = params
        query = {"code": "test-code", "state": params["state"]}
        if params["client_id"] == auth.DYNAMIC:
            query["client_id"] = self.new_id
        return query, "http://127.0.0.1:9000/auth/callback"

    def respond(self, request):
        url = str(request.url)
        if url == auth.ISSUER + "/.well-known/jwks.json":
            return httpx.Response(200, json={"keys": [self.jwk]})
        if url == auth.ISSUER + "/.well-known/openid-configuration":
            return httpx.Response(
                200, json={"issuer": auth.ISSUER, "revocation_endpoint": auth.ISSUER + "/revoke"}
            )
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if url == auth.ISSUER + "/revoke":
            self.revoked = form
            return httpx.Response(200)
        self.assertEqual(url, auth.TOKEN)
        self.assertEqual(form["resource"], auth.RESOURCE)
        self.assertNotIn("client_secret", form)
        self.issued += 1
        if form["grant_type"] == "authorization_code":
            self.assertEqual(form["redirect_uri"], "http://127.0.0.1:9000/auth/callback")
            challenge = hashlib.sha256(form["code_verifier"].encode()).digest()
            self.assertEqual(
                base64.urlsafe_b64encode(challenge).decode().rstrip("="),
                self.params["code_challenge"],
            )
        else:
            self.assertEqual(form["grant_type"], "refresh_token")
            self.assertNotIn("scope", form)
            self.refresh = form["refresh_token"]
            if self.refresh_error:
                return httpx.Response(400, json={"error": self.refresh_error})
        now = int(time.time())
        claims = dict(
            iss=auth.ISSUER,
            sub="test-account",
            email="test@example.org",
            aud=form["client_id"],
            iat=now,
            exp=now + 3600,
            nonce=self.params["nonce"],
        )
        token = jwt.encode(
            claims | self.claims, self.key, algorithm="RS256", headers={"kid": "test"}
        )
        return httpx.Response(
            200,
            json={
                "access_token": f"example-{self.issued}",
                "expires_in": 3600,
                "refresh_token": f"renew-{self.issued}",
                "scope": self.scope,
                "token_type": "Bearer",
                "id_token": token,
            },
        )

    def expired(self):
        with self.client._transaction() as state:
            state["profiles"][self.client.selected]["session"]["expires"] = 0

    async def test_first_login_and_reconnect(self):
        self.assertFalse(self.client.connected)
        await self.client.login()
        self.assertEqual(self.params["client_id"], auth.DYNAMIC)
        self.assertEqual(self.params["agent_name_hint"], "Vela")
        host = self.params["ext_agent_host_id"]
        self.assertTrue(host.startswith("urn:uuid:"))
        nonce = self.params["nonce"]
        self.assertEqual(self.client.selected, self.new_id)
        self.assertEqual(await self.client.token(), "example-1")
        self.assertNotIn(b"example-1", self.client._db.read_bytes())
        saved = auth.PlanAuth(self.root)
        self.assertTrue(saved.connected)
        await saved.login(self.new_id)
        self.assertEqual(self.params["client_id"], self.new_id)
        self.assertEqual(self.params["ext_agent_host_id"], host)
        self.assertNotEqual(self.params["nonce"], nonce)
        self.assertIn("id_token_hint", self.params)
        self.assertNotIn("agent_name_hint", self.params)
        self.assertEqual(await saved.token(), "example-2")

    async def test_decline_or_substituted_client_never_exchanges(self):
        await self.client.login()
        with patch.object(
            auth, "_authorize", return_value=({"code": "x", "client_id": "wrong"}, "x")
        ):
            with self.assertRaises(auth.PlanError):
                await self.client.login(self.new_id)
        with patch.object(auth, "_authorize", return_value=({"error": "access_denied"}, "x")):
            with self.assertRaises(auth.PlanError):
                await self.client.login()
        self.assertEqual(self.issued, 1)

    async def test_invalid_claims_and_missing_plan_grant(self):
        for self.claims in ({"exp": 1}, {"aud": "bad"}, {"nonce": "wrong"}, {"iss": "bad"}):
            with self.assertRaises(auth.PlanError):
                await self.client.login()
        self.assertEqual(self.client.accounts, [])

    async def test_identity_only_reconsent_requires_same_registration(self):
        self.scope = "openid profile email"
        with self.assertRaisesRegex(auth.PlanError, "not granted"):
            await self.client.login()
        self.assertFalse(self.client.connected)
        self.assertEqual(self.client.selected, self.new_id)
        with self.assertRaises(auth.PlanError):
            await self.client.token()
        self.scope = auth.SCOPE
        await self.client.login(self.new_id)
        self.assertEqual(self.params["prompt"], "consent")
        self.assertEqual(self.params["client_id"], self.new_id)
        self.assertIn("id_token_hint", self.params)
        self.assertTrue(self.client.connected)

    async def test_subject_cannot_be_replaced(self):
        await self.client.login()
        self.claims = {"sub": "other-account"}
        with self.assertRaises(auth.PlanError):
            await self.client.login(self.new_id)
        self.assertEqual(await self.client.token(), "example-1")

    async def test_refresh_serialized_rotated_and_revoked(self):
        await self.client.login()
        self.refresh_error = None
        self.expired()
        self.assertEqual(
            await asyncio.gather(self.client.token(), self.client.token()), ["example-2"] * 2
        )
        self.assertEqual(self.refresh, "renew-1")
        self.expired()
        await self.client.token()
        self.assertEqual(self.refresh, "renew-2")
        await self.client.logout()
        self.assertEqual(self.revoked["token"], "renew-3")
        self.assertFalse(self.client.connected)
        self.assertFalse(self.client.accounts[0]["connected"])
        self.assertIsNone(self.client.selected)
        self.client.select(self.new_id)
        with self.assertRaises(auth.PlanError):
            await self.client.token()
        await self.client.login(self.new_id)
        self.assertNotIn("id_token_hint", self.params)

    async def test_invalid_refresh_forgets_tokens_but_transient_retains(self):
        await self.client.login()
        self.expired()
        self.refresh_error = "temporarily_unavailable"
        with self.assertRaises(auth.PlanError):
            await self.client.token()
        self.assertTrue(self.client.connected)
        self.refresh_error = "invalid_grant"
        with self.assertRaises(auth.PlanError):
            await self.client.token()
        self.assertFalse(self.client.connected)

    async def test_distinct_clients_same_email_and_offline_logout(self):
        await self.client.login()
        first = self.client.selected
        self.new_id = "oaiapp_second"
        await self.client.login()
        self.assertEqual(len(self.client.accounts), 2)
        self.client.select(first)
        self.assertEqual(await self.client.token(), "example-1")
        with patch.object(auth, "_revoke", return_value=False):
            with self.assertRaisesRegex(auth.PlanError, "unconfirmed"):
                await self.client.logout()
        self.client.select(self.new_id)
        self.assertEqual(await self.client.token(), "example-2")

    def test_loopback_rejects_wrong_state_host_and_ambiguous_arguments(self):
        def parse(host="127.0.0.1:4321", suffix="state=expected&code=x"):
            request = f"GET /auth/callback?{suffix} HTTP/1.1\r\nHost: {host}\r\n\r\n"
            return auth._parse(request.encode(), "127.0.0.1:4321", "expected")

        self.assertEqual(parse()["code"], "x")
        with self.assertRaises(ValueError):
            parse(host="localhost:4321")
        for suffix in (
            "state=bad",
            "state=expected&code=1&code=2",
            "state=expected&state=expected",
        ):
            with self.assertRaises(ValueError):
                parse(suffix=suffix)
