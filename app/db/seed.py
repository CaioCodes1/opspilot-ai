"""Dados fictícios para os cenários de demonstração. Rodar de novo não duplica nada.

    python -m app.db.seed

Só cria dados de negócio. Solicitações, execuções e aprovações ficam de fora de
propósito: o dashboard calcula seus indicadores a partir delas, e semear isso seria
fabricar resultado. Tudo o que aparece lá precisa ter acontecido de verdade.
"""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import MigrationSettings
from app.db.models import Customer, Department, Invoice, Ticket
from app.domain.enums import CustomerStatus, DepartmentCode, InvoiceStatus, TicketStatus, Urgency

# (número, nome, contato, situação). Domínio .example é reservado: nunca entrega a ninguém.
CUSTOMERS = [
    (1001, "Condomínio Fictício das Acácias", "Ana Exemplo", "acacias", CustomerStatus.ACTIVE),
    (1002, "Condomínio Fictício dos Ipês", "Bruno Exemplo", "ipes", CustomerStatus.ACTIVE),
    (
        1003,
        "Condomínio Fictício dos Jacarandás",
        "Carla Exemplo",
        "jacarandas",
        CustomerStatus.ACTIVE,
    ),
    (1004, "Condomínio Fictício dos Manacás", "Davi Exemplo", "manacas", CustomerStatus.INACTIVE),
]

# (número, cliente, descrição, valor, situação, dias até o vencimento, dias desde o pagamento).
INVOICES = [
    # Cenário B: o cliente diz que pagou, mas não há pagamento registrado.
    (3001, 1001, "Mensalidade de manutenção", "1850.00", InvoiceStatus.PENDING, -10, None),
    (3002, 1001, "Mensalidade de manutenção", "1850.00", InvoiceStatus.PENDING, 20, None),
    (7788, 1001, "Mensalidade de manutenção", "1850.00", InvoiceStatus.PAID, -40, 41),
    # Cenário C: pedido de baixa, que exige aprovação humana.
    (5120, 1002, "Mensalidade de manutenção", "2400.00", InvoiceStatus.PENDING, -5, None),
    (4410, 1002, "Troca de bomba d'água", "3120.50", InvoiceStatus.PAID, -60, 58),
    (6001, 1003, "Mensalidade de manutenção", "980.00", InvoiceStatus.PENDING, 12, None),
    (9012, 1003, "Revisão do elevador", "1275.90", InvoiceStatus.CANCELLED, -15, None),
]

# (número, cliente, departamento, assunto, situação, prioridade, dias até a previsão).
TICKETS = [
    # Cenário A: consulta de status.
    (
        1042,
        1001,
        DepartmentCode.TECHNICAL,
        "Elevador social com ruído",
        TicketStatus.IN_PROGRESS,
        Urgency.MEDIUM,
        6,
    ),
    (
        1043,
        1001,
        DepartmentCode.TECHNICAL,
        "Troca de lâmpadas da garagem",
        TicketStatus.RESOLVED,
        Urgency.LOW,
        None,
    ),
    # Outro cliente: nunca pode aparecer para o CLI-1001 (etapa 5).
    (
        2210,
        1002,
        DepartmentCode.TECHNICAL,
        "Portão da garagem travando",
        TicketStatus.OPEN,
        Urgency.MEDIUM,
        3,
    ),
    (
        3377,
        1003,
        DepartmentCode.ADMINISTRATIVE,
        "Atualização do contrato",
        TicketStatus.CLOSED,
        Urgency.LOW,
        None,
    ),
]


def _insert(connection: Connection, model: type[Any], rows: list[dict[str, Any]]) -> int:
    statement = (
        insert(model).values(rows).on_conflict_do_nothing(index_elements=["number"])
    ).returning(model.number)
    # .returning, não rowcount: no psycopg 3, rowcount vem -1 num ON CONFLICT.
    return len(connection.execute(statement).fetchall())


def _customer_ids(connection: Connection) -> dict[int, Any]:
    return {row.number: row.id for row in connection.execute(select(Customer.number, Customer.id))}


def seed(engine: Engine, today: date) -> dict[str, int]:
    """Devolve quantas linhas novas entraram em cada tabela."""
    noon = datetime.combine(today, time(12), tzinfo=UTC)
    with engine.begin() as connection:
        created = {
            "customers": _insert(
                connection,
                Customer,
                [
                    {
                        "number": number,
                        "name": name,
                        "contact_name": contact,
                        "contact_email": f"sindico@{slug}.example",
                        "contact_phone": f"+55 00 90000-{number}",
                        "status": status,
                    }
                    for number, name, contact, slug, status in CUSTOMERS
                ],
            )
        }
        customers = _customer_ids(connection)
        departments = {
            row.code: row.id for row in connection.execute(select(Department.code, Department.id))
        }
        created["invoices"] = _insert(
            connection,
            Invoice,
            [
                {
                    "number": number,
                    "customer_id": customers[customer],
                    "description": description,
                    "amount": Decimal(amount),
                    "status": status,
                    "due_date": today + timedelta(days=due),
                    "paid_at": None if paid is None else noon - timedelta(days=paid),
                }
                for number, customer, description, amount, status, due, paid in INVOICES
            ],
        )
        finished = {TicketStatus.RESOLVED, TicketStatus.CLOSED}
        created["tickets"] = _insert(
            connection,
            Ticket,
            [
                {
                    "number": number,
                    "customer_id": customers[customer],
                    "department_id": departments[department],
                    "subject": subject,
                    "description": subject,
                    "status": status,
                    "priority": priority,
                    "expected_at": None if expected is None else noon + timedelta(days=expected),
                    "resolved_at": noon - timedelta(days=2) if status in finished else None,
                }
                for number, customer, department, subject, status, priority, expected in TICKETS
            ],
        )
    return created


def main() -> None:
    settings = MigrationSettings()
    if settings.environment == "production":
        raise SystemExit("os dados fictícios não podem ser carregados em produção")
    engine = create_engine(settings.migration_database_url.get_secret_value())
    try:
        print(seed(engine, datetime.now(UTC).date()))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
