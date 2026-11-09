"""Executor de aprovações: a única porta pela qual a aplicação altera uma fatura.

`opspilot_app` continua só com leitura em `invoices`. A baixa passa por uma função do banco, que
roda com os privilégios do dono e só altera a fatura se a aprovação tiver sido concedida por um
aprovador financeiro ativo e ainda descrever a fatura exatamente como ela está. Um defeito na
aplicação, mandando o comando que for, não consegue dar baixa em fatura sem pedido aprovado nem
mudar um valor.

A aplicação também perde o UPDATE na tabela `approvals` inteira: fica só com as colunas da decisão.
Sem isso, um defeito poderia reescrever o `payload` de um pedido pendente e apontá-lo para outra
fatura.

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "opspilot_app"
DECISION_COLUMNS = "status, decided_at, decided_by_id, decision_note"
FUNCTION = "execute_settlement(uuid)"


def upgrade() -> None:
    op.execute(f"REVOKE UPDATE ON approvals FROM {APP_ROLE}")
    op.execute(f"GRANT UPDATE ({DECISION_COLUMNS}) ON approvals TO {APP_ROLE}")

    # SECURITY DEFINER roda como o dono, então o search_path é fixo: sem isso, quem chama
    # poderia criar uma tabela `invoices` num esquema seu e desviar a função para ela.
    # Devolve NULL, sem erro, quando a fatura não confere: isso acontece de verdade, quando duas
    # aprovações da mesma fatura são concedidas ao mesmo tempo. O resto é defeito de quem chamou.
    op.execute(
        """
        CREATE FUNCTION execute_settlement(target uuid) RETURNS text
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            pending_approval approvals%ROWTYPE;
            settled text;
        BEGIN
            SELECT * INTO pending_approval FROM approvals WHERE id = target FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'aprovação inexistente';
            END IF;
            IF pending_approval.status <> 'approved'
                OR pending_approval.action <> 'manual_settlement'
                OR pending_approval.expires_at <= now() THEN
                RAISE EXCEPTION 'a aprovação % não autoriza baixa', pending_approval.code;
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM users
                WHERE id = pending_approval.decided_by_id
                    AND is_active
                    AND role = 'financial_approver'
            ) THEN
                RAISE EXCEPTION 'a aprovação % não tem aprovador financeiro ativo',
                    pending_approval.code;
            END IF;

            UPDATE invoices AS i
            SET status = 'paid', paid_at = now(), updated_at = now()
            FROM customers AS c
            WHERE i.id = pending_approval.invoice_id
                AND c.id = i.customer_id
                AND i.status = 'pending'
                AND i.code = pending_approval.payload ->> 'invoice'
                AND i.amount::text = pending_approval.payload ->> 'amount'
                AND c.code = pending_approval.payload ->> 'customer'
            RETURNING i.code INTO settled;

            IF settled IS NOT NULL THEN
                UPDATE approvals SET status = 'executed', executed_at = now() WHERE id = target;
            END IF;
            RETURN settled;
        END
        $$
        """
    )
    # Toda função nasce executável por PUBLIC. Sem este REVOKE, qualquer papel a chamaria.
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {FUNCTION}")
    op.execute(f"REVOKE UPDATE ({DECISION_COLUMNS}) ON approvals FROM {APP_ROLE}")
    op.execute(f"GRANT UPDATE ON approvals TO {APP_ROLE}")
