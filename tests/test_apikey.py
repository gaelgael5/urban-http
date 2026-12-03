"""Clé d'API portée par AuthSpec (kind="apikey") : en-tête ou paramètre d'URL,
conversion Postman, et lecture des valeurs secrètes (auth_secrets).
"""
import base64
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from urban_http import AuthSpec, HttpRequestModel, auth_secrets, execute, parse_postman, prepare_request


# --- Serveur local qui renvoie le chemin et les en-têtes reçus -------------

class _EchoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        lines = [f"path={self.path}"] + [f"{k.lower()}: {v}" for k, v in self.headers.items()]
        body = "\n".join(lines).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def _serve():
    server = HTTPServer(("127.0.0.1", 0), _EchoHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _req(url, auth, headers=None):
    return HttpRequestModel(method="GET", url=url, headers=headers or [], auth=auth)


# --- Critère 1 : clé en en-tête, bout en bout ------------------------------

def test_apikey_header_end_to_end():
    server, port = _serve()
    try:
        auth = AuthSpec(kind="apikey", name="X-API-Key", location="header", value="s3cret")
        result = execute(_req(f"http://127.0.0.1:{port}/", auth))
        assert result.response.status == 200
        # Les noms d'en-têtes sont insensibles à la casse (urllib les recapitalise).
        assert "x-api-key: s3cret" in result.response.text()
    finally:
        server.shutdown()


# --- Critère 2 : clé en paramètre d'URL, bout en bout, encodage ------------

def test_apikey_query_end_to_end():
    server, port = _serve()
    try:
        auth = AuthSpec(kind="apikey", name="X-API-Key", location="query", value="s3cret")
        result = execute(_req(f"http://127.0.0.1:{port}/data?page=2", auth))
        assert "path=/data?page=2&X-API-Key=s3cret" in result.response.text()
    finally:
        server.shutdown()


def test_apikey_query_special_chars_encoded():
    auth = AuthSpec(kind="apikey", name="api_key", location="query", value="a&b=c d")
    prepared = prepare_request(_req("http://e.com/x", auth))
    assert prepared.url == "http://e.com/x?api_key=a%26b%3Dc+d"


# --- Critère 3 : pas de doublon d'en-tête, pas d'écrasement de paramètre ---

def test_apikey_header_not_doubled_case_insensitive():
    auth = AuthSpec(kind="apikey", name="X-API-Key", location="header", value="s3cret")
    prepared = prepare_request(_req("http://e.com/", auth, headers=[("x-api-key", "deja-la")]))
    assert prepared.headers == [("x-api-key", "deja-la")]


def test_apikey_query_not_overwritten():
    auth = AuthSpec(kind="apikey", name="api_key", location="query", value="s3cret")
    prepared = prepare_request(_req("http://e.com/?api_key=deja-la&page=2", auth))
    assert prepared.url == "http://e.com/?api_key=deja-la&page=2"


# --- Critère 4 : conversion Postman -----------------------------------------

def _collection(auth):
    return {"info": {"name": "t"}, "item": [{"request": {"method": "GET", "url": "https://e.com/x?a=1", "auth": auth}}]}


def test_postman_apikey_header():
    auth = {"type": "apikey", "apikey": [{"key": "key", "value": "X-Api-Key"}, {"key": "value", "value": "{{secret}}"}]}
    r = parse_postman(_collection(auth), variables={"secret": "k123"}).requests[0]
    assert r.auth == AuthSpec(kind="apikey", name="X-Api-Key", location="header", value="k123")
    assert r.header("X-Api-Key") is None  # plus d'en-tête ordinaire
    assert not any(w.code == "apikey-query" for w in r.warnings)


def test_postman_apikey_query():
    auth = {"type": "apikey", "apikey": [{"key": "key", "value": "api_key"}, {"key": "value", "value": "k123"}, {"key": "in", "value": "query"}]}
    r = parse_postman(_collection(auth)).requests[0]
    assert r.auth == AuthSpec(kind="apikey", name="api_key", location="query", value="k123")
    assert all(n != "api_key" for n, _ in r.query)  # plus de paramètre ordinaire
    assert "api_key" not in r.url


# --- Critère 5 : valeur ou nom vide → issue, rien posé, pas d'exception ----

def test_apikey_empty_value_or_name():
    cases = [
        AuthSpec(kind="apikey", name="X-API-Key", location="header", value=""),
        AuthSpec(kind="apikey", name="", location="query", value="s3cret"),
    ]
    for auth in cases:
        prepared = prepare_request(_req("http://e.com/", auth))
        assert prepared.headers == []
        assert prepared.url == "http://e.com/"
        assert len(prepared.issues) == 1
        assert "s3cret" not in prepared.issues[0]  # jamais le secret dans un issue


# --- Critère 6 : auth_secrets -----------------------------------------------

def test_auth_secrets_by_kind():
    assert auth_secrets(AuthSpec(kind="apikey", name="k", location="header", value="s3cret")) == ["s3cret"]
    assert auth_secrets(AuthSpec(kind="bearer", token="TOK")) == ["TOK"]
    b64 = base64.b64encode(b"alice:pw").decode()
    assert auth_secrets(AuthSpec(kind="basic", username="alice", password="pw")) == ["pw", b64]
    assert auth_secrets(AuthSpec(kind="digest", username="alice", password="pw")) == ["pw"]


def test_auth_secrets_without_auth():
    assert auth_secrets(HttpRequestModel(method="GET", url="http://e.com/")) == []
    assert auth_secrets(None) == []


def test_auth_secrets_from_request():
    req = _req("http://e.com/", AuthSpec(kind="apikey", name="k", location="query", value="s3cret"))
    assert auth_secrets(req) == ["s3cret"]
