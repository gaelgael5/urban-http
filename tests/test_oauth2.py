"""OAuth2 client credentials (kind="oauth2-client-credentials") : obtention du
jeton, cache et renouvellement dans execute(), erreurs typées, conversion
Postman, masquage des secrets.
"""
import base64
import json
import logging
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qsl

import pytest

from urban_http import (
    AuthSpec,
    HttpRequestModel,
    OAuth2TokenError,
    TokenCache,
    auth_secrets,
    execute,
    parse_postman,
)


# --- Faux fournisseur local : POST /token (jeton) + GET /api ----------------

class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        srv = self.server
        length = int(self.headers.get("Content-Length") or 0)
        srv.token_requests.append({
            "path": self.path,
            "body": self.rfile.read(length).decode(),
            "authorization": self.headers.get("Authorization"),
            "content_type": self.headers.get("Content-Type"),
        })
        n = len(srv.token_requests)
        if srv.token_responses:
            status, body, extra = srv.token_responses.pop(0)
        else:
            status, body, extra = 200, json.dumps({"access_token": f"tok-{n}", "token_type": "Bearer", "expires_in": 3600}).encode(), []
        self._send(status, body, extra)

    def do_GET(self):
        srv = self.server
        srv.api_requests.append({"path": self.path, "authorization": self.headers.get("Authorization")})
        status = srv.api_statuses.pop(0) if srv.api_statuses else 200
        self._send(status, f"auth={self.headers.get('Authorization')}".encode(), [])

    def _send(self, status, body, extra):
        self.send_response(status)
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class _Provider(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.token_requests = []
        self.api_requests = []
        self.token_responses = []  # file de (status, corps bytes, en-têtes extra)
        self.api_statuses = []     # file de statuts pour /api (puis 200)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


@pytest.fixture
def provider():
    srv = _Provider()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def _auth(provider, **kw):
    spec = dict(kind="oauth2-client-credentials", token_url=f"{provider.base}/token",
                client_id="client-1", client_secret="s3cret")
    spec.update(kw)
    return AuthSpec(**spec)


def _req(provider, auth):
    return HttpRequestModel(method="GET", url=f"{provider.base}/api", auth=auth)


# --- Critère 1 : bout en bout, identifiants en Basic puis dans le corps -----

def test_end_to_end_credentials_in_basic_header(provider, caplog):
    auth = _auth(provider, scope="read:items", audience="https://api.example.com")
    with caplog.at_level(logging.DEBUG):
        result = execute(_req(provider, auth), token_cache=TokenCache())
    assert result.response.status == 200
    assert result.response.text() == "auth=Bearer tok-1"
    assert result.access_token == "tok-1"
    tr = provider.token_requests[0]
    assert tr["content_type"] == "application/x-www-form-urlencoded"
    assert dict(parse_qsl(tr["body"])) == {"grant_type": "client_credentials", "scope": "read:items", "audience": "https://api.example.com"}
    assert tr["authorization"] == "Basic " + base64.b64encode(b"client-1:s3cret").decode()
    # Critère 7 : ni secret ni jeton dans journaux et issues
    assert "s3cret" not in caplog.text and "tok-1" not in caplog.text
    assert all("s3cret" not in i and "tok-1" not in i for i in result.issues)


def test_end_to_end_credentials_in_body(provider):
    result = execute(_req(provider, _auth(provider, client_auth="body")), token_cache=TokenCache())
    assert result.response.status == 200
    tr = provider.token_requests[0]
    params = dict(parse_qsl(tr["body"]))
    assert params["client_id"] == "client-1" and params["client_secret"] == "s3cret"
    assert tr["authorization"] is None


# --- Critère 2 : cache, puis expiration (temps simulé) ----------------------

def test_cache_reused_across_executes(provider):
    cache = TokenCache()
    auth = _auth(provider)
    execute(_req(provider, auth), token_cache=cache)
    result = execute(_req(provider, auth), token_cache=cache)
    assert len(provider.token_requests) == 1
    assert result.response.text() == "auth=Bearer tok-1"


def test_cache_expiry_renews_token(provider):
    now = [0.0]
    cache = TokenCache(clock=lambda: now[0])
    short = json.dumps({"access_token": "tok-court", "token_type": "Bearer", "expires_in": 60}).encode()
    provider.token_responses = [(200, short, [])]
    auth = _auth(provider)
    execute(_req(provider, auth), token_cache=cache)
    now[0] = 25.0  # avant la marge de 30 s (expire à 60) : toujours bon
    execute(_req(provider, auth), token_cache=cache)
    assert len(provider.token_requests) == 1
    now[0] = 40.0  # dans la marge des 30 s avant expiration : renouvelé
    result = execute(_req(provider, auth), token_cache=cache)
    assert len(provider.token_requests) == 2
    assert result.response.text() == "auth=Bearer tok-2"


def test_token_without_expires_in_kept(provider):
    cache = TokenCache()
    body = json.dumps({"access_token": "tok-sans-fin", "token_type": "bearer"}).encode()
    provider.token_responses = [(200, body, [])]
    auth = _auth(provider)
    execute(_req(provider, auth), token_cache=cache)
    execute(_req(provider, auth), token_cache=cache)
    assert len(provider.token_requests) == 1  # gardé jusqu'au premier 401


# --- Critère 3 : 401 avec jeton du cache → un renouvellement, un rejeu ------

def test_401_cached_token_refreshed_once(provider):
    cache = TokenCache()
    auth = _auth(provider)
    execute(_req(provider, auth), token_cache=cache)      # chauffe le cache (tok-1)
    provider.api_statuses = [401]                          # puis 200
    result = execute(_req(provider, auth), token_cache=cache)
    assert result.response.status == 200
    assert result.access_token == "tok-2"
    assert len(provider.token_requests) == 2
    assert provider.api_requests[-1]["authorization"] == "Bearer tok-2"


def test_second_401_returned_to_host(provider):
    cache = TokenCache()
    auth = _auth(provider)
    execute(_req(provider, auth), token_cache=cache)
    provider.api_statuses = [401, 401]
    result = execute(_req(provider, auth), token_cache=cache)
    assert result.response.status == 401
    assert len(provider.token_requests) == 2   # un seul renouvellement
    assert len(provider.api_requests) == 3     # chauffe + 401 + rejeu


def test_401_with_fresh_token_not_refreshed(provider):
    provider.api_statuses = [401]
    result = execute(_req(provider, _auth(provider)), token_cache=TokenCache())
    assert result.response.status == 401
    assert len(provider.token_requests) == 1   # jeton frais : pas de redemande


# --- Critères 4-5 : erreurs du point d'accès du jeton -----------------------

def test_token_endpoint_http_error(provider):
    provider.token_responses = [(401, b'{"error": "invalid_client"}', [])]
    with pytest.raises(OAuth2TokenError) as ei:
        execute(_req(provider, _auth(provider)), token_cache=TokenCache())
    e = ei.value
    assert e.code == "oauth2_token_http_error" and e.status == 401 and e.error == "invalid_client"
    assert "s3cret" not in str(e)


@pytest.mark.parametrize("body", [
    b'{"token_type": "Bearer", "expires_in": 60}',                      # access_token absent
    b"pas du json",                                                      # non JSON
    b'{"access_token": "tok-secret-mac", "token_type": "mac"}',          # token_type inattendu
])
def test_token_endpoint_invalid_response(provider, body):
    provider.token_responses = [(200, body, [])]
    with pytest.raises(OAuth2TokenError) as ei:
        execute(_req(provider, _auth(provider)), token_cache=TokenCache())
    assert ei.value.code == "oauth2_token_invalid_response"
    assert "tok-secret-mac" not in str(ei.value) and "s3cret" not in str(ei.value)


def test_token_endpoint_unreachable():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # port libéré : connexion refusée
    auth = AuthSpec(kind="oauth2-client-credentials", token_url=f"http://127.0.0.1:{port}/token",
                    client_id="client-1", client_secret="s3cret")
    req = HttpRequestModel(method="GET", url="http://e.com/api", auth=auth)
    with pytest.raises(OAuth2TokenError) as ei:
        execute(req, token_cache=TokenCache())
    assert ei.value.code == "oauth2_token_unreachable"
    assert "s3cret" not in str(ei.value)


# --- Critère 6 : redirection du point d'accès jamais suivie -----------------

def test_token_endpoint_redirect_not_followed(provider):
    provider.token_responses = [(302, b"", [("Location", f"{provider.base}/ailleurs")])]
    req = _req(provider, _auth(provider))
    req.options.follow_redirects = True  # même demandé pour la requête
    with pytest.raises(OAuth2TokenError) as ei:
        execute(req, token_cache=TokenCache())
    assert ei.value.code == "oauth2_token_http_error" and ei.value.status == 302
    assert len(provider.token_requests) == 1 and len(provider.api_requests) == 0


# --- Critère 8 : conversion Postman ------------------------------------------

def _collection(auth):
    return {"info": {"name": "t"}, "item": [{"request": {"method": "GET", "url": "https://e.com/x", "auth": auth}}]}


def test_postman_oauth2_client_credentials():
    auth = {"type": "oauth2", "oauth2": [
        {"key": "grant_type", "value": "client_credentials"},
        {"key": "accessTokenUrl", "value": "https://login.e.com/token"},
        {"key": "clientId", "value": "cid"},
        {"key": "clientSecret", "value": "{{secret}}"},
        {"key": "scope", "value": "read"},
        {"key": "client_authentication", "value": "body"},
    ]}
    r = parse_postman(_collection(auth), variables={"secret": "csec"}).requests[0]
    assert r.auth == AuthSpec(kind="oauth2-client-credentials", token_url="https://login.e.com/token",
                              client_id="cid", client_secret="csec", scope="read", client_auth="body")
    assert not any(w.code == "unsupported-auth" for w in r.warnings)


def test_postman_oauth2_other_grant_unsupported():
    auth = {"type": "oauth2", "oauth2": [{"key": "grant_type", "value": "authorization_code"}]}
    r = parse_postman(_collection(auth)).requests[0]
    assert r.auth is None
    assert any(w.code == "unsupported-auth" for w in r.warnings)


# --- Lecture pour l'hôte ------------------------------------------------------

def test_auth_secrets_oauth2():
    a = AuthSpec(kind="oauth2-client-credentials", token_url="https://t/token",
                 client_id="cid", client_secret="csec")
    assert auth_secrets(a) == ["csec"]


def test_existing_authorization_header_wins(provider):
    req = _req(provider, _auth(provider))
    req.headers.append(("Authorization", "Bearer deja-la"))
    result = execute(req, token_cache=TokenCache())
    assert len(provider.token_requests) == 0
    assert result.response.text() == "auth=Bearer deja-la"
    assert result.access_token is None
