"""Validate the XSUAA token the approuter forwards, and read who is calling: tenant (customer), user, scopes.

The token is checked here even though the approuter already logged the user in: the agent must never trust a
tenant id it did not verify (it decides whose database is used).
"""
import threading
from dataclasses import dataclass, field
from urllib.parse import urlparse

import jwt   # PyJWT[crypto]

from .bindings import binding
from .config import XSUAA_BINDING

_jwks: dict = {}
_lock = threading.Lock()


class AuthError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Caller:
    tenant_id: str            # zid: the customer's BTP subaccount tenant
    subdomain: str | None     # customer's subdomain (ext_attr.zdn)
    user: str                 # e-mail or user name
    scopes: frozenset = field(default_factory=frozenset)
    token: str = ""

    def has_role(self, role: str) -> bool:
        """role without the xsappname prefix, e.g. 'Y_User_Story_Agent'."""
        xsapp = binding(XSUAA_BINDING)["xsappname"]
        return f"{xsapp}.{role}" in self.scopes


def _jwk_client(jku: str) -> jwt.PyJWKClient:
    with _lock:
        c = _jwks.get(jku)
        if c is None:
            c = _jwks[jku] = jwt.PyJWKClient(jku, cache_keys=True, lifespan=3600)
        return c


def verify(authorization: str | None) -> Caller:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError(401, "Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    uaa = binding(XSUAA_BINDING)
    try:
        header = jwt.get_unverified_header(token)
        jku = header.get("jku") or ""
        u = urlparse(jku)
        # The key URL must belong to OUR identity zone domain, or anyone could sign tokens with their own keys.
        if u.scheme != "https" or not (u.hostname or "").endswith("." + uaa["uaadomain"]):
            raise AuthError(401, "Token key URL is not trusted")
        key = _jwk_client(jku).get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], options={"verify_aud": False}, leeway=60)
    except AuthError:
        raise
    except Exception as e:
        raise AuthError(401, f"Invalid token: {type(e).__name__}")

    scopes = frozenset(claims.get("scope") or [])
    aud = claims.get("aud") or []
    aud = [aud] if isinstance(aud, str) else aud
    xsapp, client = uaa["xsappname"], uaa["clientid"]
    if not (client in aud or xsapp in aud or any(s.startswith(xsapp + ".") for s in scopes)):
        raise AuthError(401, "Token is not issued for this application")
    tenant = claims.get("zid")
    if not tenant:
        raise AuthError(401, "Token has no tenant")
    return Caller(tenant_id=tenant, subdomain=(claims.get("ext_attr") or {}).get("zdn"),
                  user=str(claims.get("email") or claims.get("user_name") or claims.get("sub") or "unknown").strip().lower(),
                  scopes=scopes, token=token)
