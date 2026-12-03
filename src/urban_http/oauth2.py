"""OAuth2 client credentials : erreur typée, cache du jeton, clé de cache et
analyse de la réponse du point d'accès. L'appel réseau lui-même est dans
execute.py. Aucun texte produit ici ne contient le secret du client ni un jeton.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Callable, Dict, Optional, Tuple

from .model import AuthSpec

# Le jeton est renouvelé cette marge (secondes) avant son expiration.
RENEW_MARGIN_S = 30.0


class OAuth2TokenError(Exception):
    """Échec d'obtention du jeton OAuth2.

    Codes stables : "oauth2_token_http_error" (statut hors 2xx, avec le champ
    `error` de la réponse s'il existe), "oauth2_token_invalid_response"
    (réponse non JSON, access_token absent, token_type autre que Bearer),
    "oauth2_token_unreachable" (hôte injoignable ou délai dépassé).
    Le message ne contient jamais le secret du client ni un jeton.
    """

    def __init__(self, code: str, status: Optional[int] = None, error: Optional[str] = None, detail: Optional[str] = None):
        self.code = code
        self.status = status
        self.error = error
        parts = [code]
        if status is not None:
            parts.append(f"statut {status}")
        if error:
            parts.append(error)
        if detail:
            parts.append(detail)
        super().__init__(" — ".join(parts))


def token_cache_key(auth: AuthSpec) -> str:
    """Clé du cache : token_url, identifiant du client, scope et audience.
    Le secret n'y figure que haché, jamais en clair — mais il y participe, pour
    qu'un secret différent ne réutilise pas le jeton d'un autre.
    """
    secret_hash = hashlib.sha256((auth.client_secret or "").encode()).hexdigest()[:16]
    return "|".join([auth.token_url or "", auth.client_id or "", auth.scope or "", auth.audience or "", secret_hash])


class TokenCache:
    """Cache en mémoire des jetons, sûr entre fils d'exécution.

    L'hôte peut en fournir un à execute() (ou tout objet avec get/set/discard) ;
    à défaut, un cache partagé du processus est utilisé. Un jeton est renouvelé
    RENEW_MARGIN_S secondes avant son expiration ; sans expires_in, il est gardé
    jusqu'au premier 401 (discard).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: Dict[str, Tuple[str, Optional[float]]] = {}

    def get(self, key: str) -> Optional[str]:
        with self._lock:
            entry = self._tokens.get(key)
            if entry is None:
                return None
            token, expires_at = entry
            if expires_at is not None and self._clock() >= expires_at - RENEW_MARGIN_S:
                del self._tokens[key]
                return None
            return token

    def set(self, key: str, token: str, expires_in: Optional[float]) -> None:
        with self._lock:
            expires_at = self._clock() + expires_in if expires_in is not None else None
            self._tokens[key] = (token, expires_at)

    def discard(self, key: str) -> None:
        with self._lock:
            self._tokens.pop(key, None)


def parse_token_response(status: int, body: bytes) -> Tuple[str, Optional[float]]:
    """Analyse la réponse du point d'accès du jeton.

    Rend (access_token, expires_in) ou lève OAuth2TokenError. Le corps de la
    réponse n'est jamais recopié dans un message (il peut contenir un jeton).
    """
    payload = None
    try:
        decoded = json.loads(body.decode("utf-8", "replace"))
        if isinstance(decoded, dict):
            payload = decoded
    except ValueError:
        payload = None

    if not (200 <= status < 300):
        error = payload.get("error") if payload else None
        raise OAuth2TokenError("oauth2_token_http_error", status=status, error=str(error) if error else None)
    if payload is None:
        raise OAuth2TokenError("oauth2_token_invalid_response", status=status, detail="réponse non JSON")
    token = payload.get("access_token")
    if not token or not isinstance(token, str):
        raise OAuth2TokenError("oauth2_token_invalid_response", status=status, detail="access_token absent")
    token_type = payload.get("token_type")
    if token_type is not None and str(token_type).lower() != "bearer":
        raise OAuth2TokenError("oauth2_token_invalid_response", status=status, detail=f'token_type "{token_type}" (Bearer attendu)')
    expires_in: Optional[float] = None
    raw = payload.get("expires_in")
    if raw is not None:
        try:
            expires_in = float(raw)
        except (TypeError, ValueError):
            expires_in = None
    return token, expires_in
