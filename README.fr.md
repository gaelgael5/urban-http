# urban-http

[English](README.md) · **Français**

[![CI](https://github.com/gaelgael5/urban-http/actions/workflows/ci.yml/badge.svg)](https://github.com/gaelgael5/urban-http/actions/workflows/ci.yml)

SDK **Python** pour transformer une commande **curl** ou une **collection Postman**
en **appel exécutable** — HTTP via la bibliothèque standard, et les autres
protocoles de curl (SMTP, FTP, SFTP, POP3, MQTT, TFTP, FILE, SMB, WebSocket) via
des adaptateurs dont les dépendances sont gérées en **extras PyPI**. Protocoles
couverts : HTTP, SMTP, FTP/FTPS, SFTP, SCP, POP3, IMAP, MQTT, TFTP, FILE, SMB,
WebSocket.

```
commande curl ───▶ parse_curl() ────┐
                                    ├──▶ HttpRequestModel ──▶ prepare_request() / execute()
collection Postman ─▶ parse_postman() ┘
                    └▶ parse_command() ──▶ ProtocolRequest ──▶ run() (adaptateur)
```

## Installation

```bash
pip install urban-http                       # cœur : HTTP + SMTP/FTP/POP3/TFTP/FILE (stdlib, zéro dépendance)
pip install "urban-http[sftp,mqtt,smb]"      # extras pour les protocoles qui requièrent une bibliothèque
pip install "urban-http[all]"                # tout
```

Le **cœur n'a aucune dépendance obligatoire**. Chaque protocole qui s'appuie sur
une bibliothèque tierce est un extra :

| Extra | Protocole | Bibliothèque PyPI |
|---|---|---|
| `sftp` | SFTP | paramiko |
| `mqtt` | MQTT / MQTTS | paho-mqtt |
| `smb` | SMB / SMBS | smbprotocol |
| `websocket` | WS / WSS | websockets |
| `web` | site de test local | flask (optionnel) |

SMTP, FTP/FTPS, POP3, IMAP, TFTP et FILE utilisent uniquement la bibliothèque
standard (`smtplib`, `ftplib`, `poplib`, `imaplib`, `socket`, `open`) : aucun
extra. SCP partage paramiko avec SFTP.

## Utilisation

```python
from urban_http import parse_curl, execute

result = parse_curl(
    "curl -X POST https://api.example.com/items "
    "-H 'Content-Type: application/json' -d '{\"name\": \"clavier\"}' -u alice:secret -m 10"
)
req = result.requests[0]
req.method          # "POST"
req.url             # "https://api.example.com/items"
req.header("Content-Type")  # "application/json"

resp = execute(req).response
print(resp.status, resp.text())
```

Tout ce qui n'est pas reproductible est **signalé dans `warnings`** (jamais ignoré
en silence) : chaque warning a un `code` stable, un `message` et un niveau.

## Clés d'API

Une clé d'API est portée par `AuthSpec` (et non par un en-tête ou un paramètre
ordinaire) : l'hôte sait ainsi quelle partie de la requête est secrète et peut
la masquer partout :

```python
from urban_http import AuthSpec, HttpRequestModel, auth_secrets, execute

# En en-tête — la requête porte "X-API-Key: s3cret"
req = HttpRequestModel(method="GET", url="https://api.example.com/items",
                       auth=AuthSpec(kind="apikey", name="X-API-Key",
                                     location="header", value="s3cret"))

# Dans l'URL — la requête part vers .../items?api_key=s3cret (valeur encodée)
req = HttpRequestModel(method="GET", url="https://api.example.com/items",
                       auth=AuthSpec(kind="apikey", name="api_key",
                                     location="query", value="s3cret"))

auth_secrets(req)   # ["s3cret"] — les valeurs à masquer dans affichages et journaux
```

`execute()` ajoute l'en-tête (ou le paramètre d'URL) sans écraser celui déjà
présent dans la requête. `auth_secrets()` rend aussi le jeton d'une auth
`bearer` et le mot de passe + la forme Base64 d'une auth `basic`. Une collection
Postman avec une auth `apikey` produit cet `AuthSpec` automatiquement.

## OAuth2 client credentials

`execute()` obtient lui-même le jeton (`POST` vers `token_url`, RFC 6749), le
met en cache, le renouvelle 30 secondes avant son expiration et — sur un 401
avec un jeton venu du cache — le jette, en redemande un une fois et rejoue
l'appel une fois :

```python
from urban_http import AuthSpec, HttpRequestModel, TokenCache, execute

req = HttpRequestModel(method="GET", url="https://api.example.com/items",
                       auth=AuthSpec(kind="oauth2-client-credentials",
                                     token_url="https://login.example.com/oauth/token",
                                     client_id="my-client", client_secret="s3cret",
                                     scope="read:items",                   # facultatif
                                     audience="https://api.example.com"))  # facultatif

result = execute(req)       # cache en mémoire du processus par défaut
result.access_token         # le jeton utilisé — un secret, à masquer dans les journaux

cache = TokenCache()        # ou un cache fourni par l'hôte
result = execute(req, token_cache=cache)
```

L'identifiant et le secret du client partent vers le point d'accès du jeton en
en-tête `Basic` (défaut de la RFC 6749) ; `client_auth="body"` les met dans le
corps du formulaire. Le point d'accès suit les options de la requête (délai,
TLS, proxy) mais les redirections n'y sont jamais suivies. Un échec lève
`OAuth2TokenError` avec un `code` stable — `oauth2_token_http_error`,
`oauth2_token_invalid_response` ou `oauth2_token_unreachable` — et un message
qui ne contient jamais de secret. `auth_secrets()` rend le secret du client ;
une auth Postman `oauth2` en `grant_type=client_credentials` est convertie
automatiquement.

## Variables

```python
# {{nom}} partout, et $NOM / ${NOM} comme dans le shell (quotes doubles et nu)
parse_curl('curl -H "Authorization: Bearer $TOKEN" {{baseUrl}}/users',
           {"baseUrl": "https://api.example.com", "TOKEN": "tok-42"})

# Dynamiques Postman générées : {{$guid}}, {{$randomUUID}}, {{$timestamp}}, {{$isoTimestamp}}, {{$randomInt}}
from urban_http import parse_postman_environment
variables = parse_postman_environment(env_json)  # export d'environnement Postman
```

## Collections Postman

```python
from urban_http import parse_postman, is_postman_collection

result = parse_postman(collection_json, {"baseUrl": "https://api.example.com"})
for req in result.requests:
    print(req.name, req.method, req.url)
```

Format Collection v2.0 / v2.1 : dossiers imbriqués, variables, tous les modes de
corps (raw, urlencoded, formdata, file, graphql), auth basic/bearer/apikey avec
héritage collection → dossier → requête.

## Autres protocoles

```python
from urban_http import run, register_default_adapters

register_default_adapters()  # une fois

# Envoi d'un mail (smtplib), téléversement FTP (ftplib), publication MQTT (paho)...
result = run("curl smtp://mail.example.com --mail-from moi@x.com --mail-rcpt toi@y.com -T message.eml")
print(result.protocol.summary)
```

`run()` détecte le protocole et route : HTTP via urllib, sinon l'adaptateur
enregistré. Chaque adaptateur accepte un `client_factory` injectable (tests sans
réseau, ou autre bibliothèque). Détail : **[docs/protocols.md](docs/protocols.fr.md)**.

## OpenAPI → curl

`openapi_to_curl(contrat)` lit un contrat OpenAPI v3.x (dict, JSON, ou YAML avec
l'extra `openapi`) et renvoie, pour chaque opération, une commande curl avec des
variables injectables, le tableau de ses paramètres, et un modèle générique du
corps de requête.

```python
from urban_http import openapi_to_curl, parse_curl

for op in openapi_to_curl(contrat):
    print(op.method, op.path)
    print(op.curl)                 # avec des {{placeholders}}
    print(op.example_variables)    # {nom: valeur} prêt pour parse_curl
    req = parse_curl(op.curl, op.example_variables).requests[0]
```

Le corps est généré exhaustivement avec des valeurs types : chaîne → nom de la
propriété, entier → 0, date/date-time → instant courant, sous-objet développé,
tableau à un seul élément. Détail : **[docs/openapi.md](docs/openapi.fr.md)**.

## Ligne de commande

```bash
urban-http "curl -X POST https://api.example.com -d a=1"     # analyse et affiche la requête
urban-http "curl file:///etc/hostname" --run                 # analyse ET exécute
urban-http "curl {{baseUrl}}/get" --var baseUrl=https://httpbin.org
urban-http --openapi contrat.json                            # génère les curl d'un contrat OpenAPI
```

## Site de test

```bash
python demo/server.py          # http://127.0.0.1:8000
```

Une page web qui analyse en direct n'importe quelle commande curl ou collection
Postman (analyse faite en Python côté serveur) et exécute les requêtes HTTP. Les
exemples HTTP ciblent httpbin.org.

## Développement

```bash
python -m pytest               # 228 tests : tokenizer, parser, Postman, variables,
                               # globbing, cookies, Digest, exécution, protocoles,
                               # options TLS/réseau, OpenAPI
```

La CI (GitHub Actions) lance les tests sur Python 3.9 → 3.13 et construit le
paquet à chaque push / PR. Une version se publie sur PyPI en poussant un tag
`vX.Y.Z` — voir **[RELEASING.md](RELEASING.fr.md)**.

## Couverture de curl

- **HTTP/HTTPS** : requête, corps, multipart, globbing, redirections, retries,
  timeout, auth Basic/Bearer/Digest/clé d'API/OAuth2 client credentials, cookies
  (inline et fichiers Netscape),
  variables — plus l'import Postman. Détail : [docs/curl-use-cases.md](docs/curl-use-cases.fr.md).
- **Autres protocoles** : SMTP, FTP/FTPS, SFTP, SCP, POP3, IMAP, MQTT, TFTP,
  FILE, SMB, WebSocket. Détail : [docs/protocols.md](docs/protocols.fr.md).
- **Panorama complet** (ce qui est couvert et ce qui ne l'est pas) :
  [docs/curl-coverage.md](docs/curl-coverage.fr.md).

## Feuille de route

- Protocoles restants : LDAP, TELNET.
- Auth : AWS SigV4, NTLM/Negotiate, Digest `qop=auth-int`.
- Requêtes conditionnelles (`-z`, `--etag-compare`), reprise `-C -` automatique.
- Générateurs de code supplémentaires (httpx, requests).
