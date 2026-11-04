import os

import pytest

JWT_SECRET = "segredo-de-teste-com-tamanho-suficiente-para-hs256"


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """URL do banco de teste, com o papel dono do banco.

    Sem a variável, os testes de integração são pulados. Com `OPSPILOT_REQUIRE_DB=1`
    (CI e `scripts/verificar.sh`), isso vira falha: resultado verde nunca pode
    significar "pulou a metade da suíte".
    """
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    if os.environ.get("OPSPILOT_REQUIRE_DB") == "1":
        pytest.fail("OPSPILOT_REQUIRE_DB=1, mas TEST_DATABASE_URL não está definida")
    pytest.skip("TEST_DATABASE_URL não definida")
