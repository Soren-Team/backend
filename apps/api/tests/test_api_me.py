from typing import Any

from fastapi.testclient import TestClient
from soren_api.core.auth import Claims, TokenVerifier, get_claims, get_verifier
from soren_api.main import create_app
from soren_api.orgs.repo import MeRepository, get_me_repository
from soren_api.orgs.schemas import AvailableOrganization, MeData, Organization, Profile

USER_ID = "00000000-0000-4000-8000-0000000a0001"
TENANT_ID = "00000000-0000-4000-8000-00000000ac01"
PROFILE = Profile(full_name="Ana Souza", avatar_url=None, locale="pt-BR")
ORGANIZATION = Organization(id=TENANT_ID, name="Acme", slug="acme", role="owner")
AVAILABLE = AvailableOrganization(
    id="00000000-0000-4000-8000-00000000be01", name="Varejo", slug="varejo", coder_role="owner"
)


class FakeRepository(MeRepository):
    async def me(self, claims: Claims) -> MeData:
        return MeData(
            profile=PROFILE,
            organizations=[ORGANIZATION] if claims.tenant_id else [],
            available=[AVAILABLE],
            mfa_required=claims.aal != "aal2" and claims.tenant_id is not None,
        )


def get_me(claims: Claims) -> Any:
    app = create_app()
    app.dependency_overrides[get_claims] = lambda: claims
    app.dependency_overrides[get_me_repository] = FakeRepository
    return TestClient(app).get("/api/v1/me")


def test_me_devolve_perfil_organizacoes_e_papel_ativo() -> None:
    claims = Claims(
        sub=USER_ID, email="ana@acme.test", aal="aal2", tenant_id=TENANT_ID, tenant_role="owner"
    )
    assert get_me(claims).json() == {
        "id": USER_ID,
        "email": "ana@acme.test",
        "aal": "aal2",
        "profile": {"full_name": "Ana Souza", "avatar_url": None, "locale": "pt-BR"},
        "organizations": [{"id": TENANT_ID, "name": "Acme", "slug": "acme", "role": "owner"}],
        # Organizações do jayv-coder ainda sem o Soren, com o Papel de lá: o owner as ativa.
        "available_organizations": [
            {"id": AVAILABLE.id, "name": "Varejo", "slug": "varejo", "coder_role": "owner"}
        ],
        "active_tenant_id": TENANT_ID,
        "active_role": "owner",
        "mfa_required": False,
    }


def test_me_avisa_quando_a_organizacao_exige_mfa() -> None:
    """#49: o /me responde mesmo sem o MFA, para o site mandar configurá-lo."""
    claims = Claims(sub=USER_ID, email=None, aal="aal1", tenant_id=TENANT_ID, tenant_role="viewer")
    response = get_me(claims)
    assert response.status_code == 200
    # Igual ao soren_read.me: sem o MFA, a Organização do token não está ativa.
    assert (response.json()["mfa_required"], response.json()["active_tenant_id"]) == (True, None)
    assert response.json()["active_role"] is None


def test_me_sem_organizacao_ativa_nao_falha() -> None:
    response = get_me(Claims(sub=USER_ID, email=None, aal="aal1", tenant_id=None, tenant_role=None))
    assert response.status_code == 200
    assert response.json()["organizations"] == []
    assert response.json()["active_role"] is None


def test_me_sem_token_responde_401() -> None:
    app = create_app()
    app.dependency_overrides[get_verifier] = lambda: TokenVerifier("http://auth.test")
    assert TestClient(app).get("/api/v1/me").status_code == 401
