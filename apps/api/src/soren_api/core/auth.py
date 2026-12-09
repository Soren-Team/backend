"""Validação do JWT do Supabase Auth e exigência de MFA (`aal2`)."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Annotated, Any

import jwt
from fastapi import Depends, Header, Request

from soren_api.core.errors import ApiError
from soren_api.core.telemetry import annotate_span

ALGORITHMS = ["ES256", "RS256"]
AUDIENCE = "authenticated"


@dataclass(frozen=True)
class Claims:
    sub: str
    email: str | None
    aal: str | None
    tenant_id: str | None
    tenant_role: str | None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class TokenVerifier:
    issuer: str

    def signing_key(self, token: str) -> Any:
        raise NotImplementedError

    def verify(self, token: str) -> Claims:
        raw = jwt.decode(
            token,
            self.signing_key(token),
            algorithms=ALGORITHMS,
            audience=AUDIENCE,
            issuer=self.issuer,
            options={"require": ["exp", "sub", "aud", "iss"]},
        )
        return Claims(
            sub=raw["sub"],
            email=raw.get("email"),
            aal=raw.get("aal"),
            tenant_id=raw.get("tenant_id"),
            tenant_role=raw.get("tenant_role"),
            raw=raw,
        )


class JwksTokenVerifier(TokenVerifier):
    """Mantém um único PyJWKClient, para o cache de chaves durar entre requisições."""

    def __init__(self, issuer: str) -> None:
        super().__init__(issuer)
        self.client = jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json", cache_keys=True)

    def signing_key(self, token: str) -> Any:
        return self.client.get_signing_key_from_jwt(token).key


@lru_cache
def get_verifier() -> TokenVerifier:
    return JwksTokenVerifier(os.environ["SUPABASE_JWT_ISSUER"])


def unauthorized() -> ApiError:
    return ApiError(401, "unauthorized", "Sessão ausente ou expirada.")


# Síncrona de propósito: o FastAPI a roda no threadpool e o PyJWKClient faz I/O bloqueante.
def get_claims(
    verifier: Annotated[TokenVerifier, Depends(get_verifier)],
    authorization: Annotated[str | None, Header()] = None,
) -> Claims:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise unauthorized()
    try:
        claims = verifier.verify(token)
    except jwt.PyJWKClientConnectionError as exc:
        # Falha nossa, não do token: o cliente deve tentar de novo, não voltar ao login.
        raise ApiError(503, "auth_unavailable", "Autenticação indisponível.") from exc
    except jwt.PyJWTError as exc:
        raise unauthorized() from exc
    annotate_span(claims.tenant_id)
    return claims


# O JWT em si, para chamar o Storage em nome do Usuário (as políticas do bucket valem).
# Só depois de `get_claims`, que já o validou.
def get_bearer_token(
    claims: Annotated[Claims, Depends(get_claims)],
    authorization: Annotated[str | None, Header()] = None,
) -> str:
    return (authorization or "").partition(" ")[2]


def require_aal2_claims(claims: Claims) -> Claims:
    if claims.aal != "aal2":
        raise ApiError(403, "mfa_required", "Esta ação exige verificação em duas etapas.")
    return claims


def require_aal2(claims: Annotated[Claims, Depends(get_claims)]) -> Claims:
    return require_aal2_claims(claims)


def require_manager(*roles: str) -> Callable[[Claims], Claims]:
    """Papel da lista e MFA (`aal2`): toda ação administrativa. O banco confere na tabela."""
    by_role = require_role(*roles)

    def dependency(claims: Annotated[Claims, Depends(by_role)]) -> Claims:
        return require_aal2_claims(claims)

    return dependency


def require_role(*roles: str) -> Callable[[Claims], Claims]:
    def dependency(claims: Annotated[Claims, Depends(get_claims)]) -> Claims:
        if claims.tenant_id is None:
            raise ApiError(403, "no_active_tenant", "Escolha uma Organização para continuar.")
        if claims.tenant_role not in roles:
            raise ApiError(403, "forbidden", "Seu Papel não permite esta ação.")
        return claims

    return dependency


def user_claims(request: Request, claims: Annotated[Claims, Depends(get_claims)]) -> Claims:
    """Rotas que agem sobre o Usuário, não sobre a Organização ativa (criar, ativar, trocar e
    aceitar Convite): as claims sem a Organização. A transação não confere o acesso a ela, e a
    reserva da `Idempotency-Key`, que é por Organização, fica de fora; assim quem perdeu o acesso
    à ativa (Vínculo removido, MFA exigido, #49) ainda sai dela."""
    request.state.user_scoped = True
    raw = {
        key: value for key, value in claims.raw.items() if key not in ("tenant_id", "tenant_role")
    }
    return Claims(
        sub=claims.sub,
        email=claims.email,
        aal=claims.aal,
        tenant_id=None,
        tenant_role=None,
        raw=raw,
    )
