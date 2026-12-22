# SPDX-License-Identifier: Apache-2.0
"""Sign in with ChatGPT for a locally installed open-source client.

https://developers.openai.com/siwc/token-sharing-open-source/sign-in
No Codex credential files, API keys or browser cookies are used.
"""

import asyncio
import base64
import ctypes
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
RESOURCE = "https://api.openai.com/v1"
DYNAMIC = "dynamic_agent_client"
PLAN = "chatgpt.tokens.use.direct"
SCOPE = "openid profile email offline_access resource.invoke " + PLAN
TERMINAL = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}


class PlanError(RuntimeError):
    """Safe to display. Never include provider payloads, callback URLs or credentials."""


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Use Windows user-scoped DPAPI with no UI or machine-wide decryption."""
    if os.name != "nt":
        raise PlanError("ChatGPT sign-in requires the Windows desktop app.")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    crypt = ctypes.WinDLL("crypt32")
    transform = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    kernel = ctypes.WinDLL("kernel32")
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(buf))
    dest = Blob()
    if not transform(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(dest)):
        raise PlanError("Windows could not protect or unlock Vela's ChatGPT credentials.")
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.memset(dest.data, 0, dest.size)
        kernel.LocalFree(dest.data)


@contextmanager
def _safe():
    try:
        yield
    except PlanError:
        raise
    except sqlite3.Error:
        raise PlanError(
            "ChatGPT settings unavailable. Close other Vela sessions and retry."
        ) from None
    except (httpx.HTTPError, TimeoutError):
        raise PlanError("ChatGPT sign-in connection failed or timed out. Please retry.") from None
    except Exception:
        raise PlanError("ChatGPT could not verify the sign-in. Please reconnect.") from None


def _parse(request, host, state):
    head = request.decode("ascii").split("\r\n")
    method, target, _ = head[0].split()
    hosts = [line[5:].strip() for line in head[1:] if line.lower().startswith("host:")]
    path, sep, query = target.partition("?")
    if method != "GET" or path != "/auth/callback" or hosts != [host] or not sep:
        raise ValueError
    values = parse_qs(query, keep_blank_values=True, max_num_fields=24)
    if any(len(v) != 1 for v in values.values()):
        raise ValueError
    args = {k: v[0] for k, v in values.items()}
    if not secrets.compare_digest(args.get("state", ""), state):
        raise ValueError
    return args


async def _authorize(params):
    """Use a fresh ephemeral port, verify state and reply without reflecting input."""
    pending = asyncio.get_running_loop().create_future()

    async def receive(reader, writer):
        try:
            valid = False
            try:
                async with asyncio.timeout(5):
                    raw = await reader.readuntil(b"\r\n\r\n")
                args = _parse(raw, host, params["state"])
                if not pending.done():
                    pending.set_result(args)
                    valid = True
            except (
                ValueError,
                TypeError,
                asyncio.LimitOverrunError,
                asyncio.IncompleteReadError,
                TimeoutError,
            ):
                pass
            status = b"200 OK" if valid else b"400 Bad Request"
            writer.write(
                b"HTTP/1.1 " + status + b"\r\nContent-Type: text/plain\r\n"
                b"Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\n"
                b"Connection: close\r\n\r\nReturn to Vela to check sign-in."
            )
            await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(receive, "127.0.0.1", 0, limit=16384)
    async with server:
        host = "127.0.0.1:" + str(server.sockets[0].getsockname()[1])
        uri = "http://" + host + "/auth/callback"
        url = AUTHORIZE + "?" + urlencode(dict(params, redirect_uri=uri))
        os.startfile(url)  # System browser, Windows only. Never log this URL.
        return await asyncio.wait_for(pending, 180), uri


async def _identity(client, encoded, client_id, nonce):
    header = jwt.get_unverified_header(encoded)
    if header["alg"] != "RS256" or not header["kid"]:
        raise PlanError("Unexpected ChatGPT identity signature.")
    response = await client.get(ISSUER + "/.well-known/jwks.json")
    keys = [
        k
        for k in response.raise_for_status().json()["keys"]
        if k.get("kid") == header["kid"]
        and k["kty"] == "RSA"
        and k.get("use", "sig") == "sig"
        and k.get("alg", "RS256") == "RS256"
    ]
    if len(keys) != 1:
        raise PlanError("ChatGPT signing key unavailable. Please retry.")
    identity = jwt.decode(
        encoded,
        jwt.PyJWK.from_dict(keys[0]).key,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience=client_id,
        options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]},
    )
    if not identity["sub"] or not secrets.compare_digest(identity["nonce"], nonce):
        raise PlanError("ChatGPT identity did not match this sign-in.")
    return identity


def _permitted(scopes):
    return {PLAN, "resource.invoke", "offline_access"}.issubset(scopes.split())


def _session(grant, old=None):
    scopes = grant.get("scope", old.get("scope", "") if old else "")
    if not _permitted(scopes):
        raise PlanError("ChatGPT plan usage was not granted. Check eligibility and consent.")
    if grant["token_type"].lower() != "bearer" or not all(
        isinstance(grant[k], str) and grant[k] for k in ("access_token", "refresh_token")
    ):
        raise PlanError("Incomplete ChatGPT credentials.")
    return {
        "access_token": grant["access_token"],
        "refresh_token": grant["refresh_token"],
        "scope": scopes,
        "expires": time.time() + int(grant["expires_in"]),
        "id_token": old["id_token"] if old else grant["id_token"],
    }


async def _revoke(client, cid, refresh):
    for attempt in range(3):
        try:
            meta = await client.get(ISSUER + "/.well-known/openid-configuration")
            document = meta.raise_for_status().json()
            url = document["revocation_endpoint"]
            if (
                document["issuer"] != ISSUER
                or urlsplit(url).netloc != "auth.openai.com"
                or not url.startswith(ISSUER + "/")
            ):
                return False
            reply = await client.post(
                url, data={"client_id": cid, "token_type_hint": "refresh_token", "token": refresh}
            )
            if reply.status_code < 500:
                return reply.status_code == 200
        except httpx.HTTPError:
            pass
        if attempt < 2:
            await asyncio.sleep(0.25 * 2**attempt)
    return False


class PlanAuth:
    """Store only DPAPI-protected account records. Serialize rotating refreshes."""

    def __init__(self, directory: Path):
        self._db = directory / "chatgpt.sqlite3"
        self._lock = asyncio.Lock()
        with _safe():
            directory.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._db, timeout=1)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS vault (id INTEGER PRIMARY KEY, data BLOB)")
            with self._transaction() as state:
                self._selected = state.get("selected")

    @contextmanager
    def _transaction(self, *, write=True):
        with _safe(), closing(sqlite3.connect(self._db, timeout=0)) as db, db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM vault WHERE id=1").fetchone()
            state = (
                json.loads(_dpapi(row[0], False))
                if row
                else {"host": uuid.uuid4().urn, "profiles": {}}
            )
            yield state
            if write:
                blob = _dpapi(json.dumps(state).encode(), True)
                db.execute("INSERT OR REPLACE INTO vault VALUES (1, ?)", (blob,))

    @property
    def accounts(self):
        with self._transaction(write=False) as state:
            return [
                {"client_id": cid, "email": entry["email"], "connected": "session" in entry}
                for cid, entry in state["profiles"].items()
            ]

    @property
    def selected(self):
        return self._selected

    @property
    def connected(self):
        return any(
            item["client_id"] == self.selected and item["connected"] for item in self.accounts
        )

    def select(self, client_id):
        if self._lock.locked():
            raise PlanError("Finish the current ChatGPT action first.")
        with self._transaction() as state:
            if client_id not in state["profiles"]:
                raise PlanError("Unknown ChatGPT account.")
            state["selected"] = client_id
        self._selected = client_id

    async def login(self, client_id=None):
        async with self._lock:
            with self._transaction(write=False) as state:
                existing = state["profiles"].get(client_id)
                if client_id is not None and not existing:
                    raise PlanError("Unknown ChatGPT account.")
                params = {
                    "client_id": client_id or DYNAMIC,
                    "ext_agent_host_id": state["host"],
                    "response_type": "code",
                    "scope": SCOPE,
                    "resource": RESOURCE,
                    "state": secrets.token_urlsafe(32),
                    "nonce": secrets.token_urlsafe(32),
                    "code_challenge_method": "S256",
                }
                if not existing:
                    params["agent_name_hint"] = "Vela"
                elif existing.get("session"):
                    params["id_token_hint"] = existing["session"]["id_token"]
                elif existing.get("identity"):
                    params["id_token_hint"] = existing["identity"]["id_token"]
                    params["prompt"] = "consent"
            verifier = secrets.token_urlsafe(64)
            challenge = hashlib.sha256(verifier.encode("ascii")).digest()
            params["code_challenge"] = base64.urlsafe_b64encode(challenge).decode().rstrip("=")
            with _safe():
                callback, uri = await _authorize(params)
                if "error" in callback or not callback.get("code"):
                    raise PlanError("ChatGPT sign-in declined or incomplete.")
                cid = callback.get("client_id", client_id)
                if (
                    not cid
                    or cid == DYNAMIC
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", cid)
                    or client_id
                    and cid != client_id
                ):
                    raise PlanError("ChatGPT client registration did not match.")
                async with httpx.AsyncClient(timeout=12) as client:
                    response = await client.post(
                        TOKEN,
                        data={
                            "grant_type": "authorization_code",
                            "client_id": cid,
                            "resource": RESOURCE,
                            "code": callback["code"],
                            "code_verifier": verifier,
                            "redirect_uri": uri,
                        },
                    )
                    grant = response.raise_for_status().json()
                    identity = await _identity(client, grant["id_token"], cid, params["nonce"])
                    session = _session(grant) if _permitted(grant.get("scope", "")) else None
                with self._transaction() as state:
                    previous = state["profiles"].get(cid)
                    if previous != existing or (
                        previous and previous["subject"] != identity["sub"]
                    ):
                        raise PlanError(
                            "The ChatGPT registration changed. Reconnect the intended account."
                        )
                    state["profiles"][cid] = {
                        "subject": identity["sub"],
                        "email": identity.get("email") or "ChatGPT",
                    }
                    if session:
                        state["profiles"][cid]["session"] = session
                    else:
                        # Keep the verified identity and registration for explicit reconsent only.
                        state["profiles"][cid]["identity"] = {
                            "id_token": grant["id_token"],
                            "refresh_token": grant.get("refresh_token"),
                        }
                    state["selected"] = cid
                self._selected = cid
                if not session:
                    raise PlanError(
                        "Signed in. Plan usage was not granted. Select Continue with ChatGPT to request permission."
                    )

    async def token(self):
        async with self._lock:
            with self._transaction(write=False) as state:
                session = state["profiles"].get(self.selected, {}).get("session")
                if not session:
                    raise PlanError("Continue with ChatGPT to use your plan.")
                if session["expires"] > time.time() + 90:
                    return session["access_token"]
            # Re-read under an inter-process writer lock before using the rotating token.
            with self._transaction() as state:
                account = state["profiles"][self.selected]
                old = account["session"]
                if old["expires"] > time.time() + 90:
                    return old["access_token"]
                async with httpx.AsyncClient(timeout=12) as client:
                    response = await client.post(
                        TOKEN,
                        data={
                            "grant_type": "refresh_token",
                            "client_id": self.selected,
                            "refresh_token": old["refresh_token"],
                            "resource": RESOURCE,
                        },
                    )
                grant = response.json()
                if response.status_code == 200:
                    account["session"] = _session(grant, old)
                    return account["session"]["access_token"]
                error = grant.get("error")
                code = error.get("code") if isinstance(error, dict) else error
                if code not in TERMINAL:
                    raise PlanError("ChatGPT could not renew access. Please retry.")
                del account["session"]
            raise PlanError("Your ChatGPT session expired. Sign in again.")

    async def logout(self):
        async with self._lock:
            with self._transaction() as state:
                account = state["profiles"].get(self.selected, {})
                session = account.pop("session", None) or account.pop("identity", None)
                state["selected"] = None
                cid = self.selected
            self._selected = None
            if not session or not session.get("refresh_token"):
                return
            try:
                async with httpx.AsyncClient(timeout=5) as client:
                    if await _revoke(client, cid, session["refresh_token"]):
                        return
            except Exception:
                pass
            raise PlanError(
                "Signed out locally. Remote revocation unconfirmed. Disconnect in ChatGPT settings."
            )
