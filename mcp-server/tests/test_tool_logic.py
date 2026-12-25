"""Tool scoping: a ticket can only ever see its own customer's data."""
import pytest

from refundguard_mcp.embeddings import DIM, HashEmbedder
from refundguard_mcp.load_policy import chunk
from refundguard_mcp.tool_logic import ToolInputError, ToolService

PAY = {"id": "pay_1", "customer_id": "cus_1", "merchant_id": "m_x", "amount_paise": 1000, "refunded_paise": 0,
       "refundable_paise": 1000, "status": "captured", "captured_at": "2026-11-27T10:00:00Z", "items": [],
       "refunds": []}
OTHER = {**PAY, "id": "pay_9", "customer_id": "cus_2"}


class FakePayments:
    def __init__(self):
        self.proposals = []

    async def get_ticket(self, ticket_id):
        return {"tkt_1": {"id": "tkt_1", "customer_id": "cus_1"}}.get(ticket_id)

    async def get_payment(self, payment_id):
        return {"pay_1": PAY, "pay_9": OTHER}.get(payment_id)

    async def customer_payments(self, customer_id, days):
        return {"payments": [PAY] if customer_id == "cus_1" else [OTHER]}

    async def customer_refunds(self, customer_id):
        return {"refunds": []}

    async def store_proposal(self, body):
        self.proposals.append(body)
        return {"id": 5, "ticket_id": body["ticket_id"], "action": body["action"],
                "amount_paise": body.get("amount_paise", 0), "payment_id": body.get("payment_id"), "created": True}


class FakePolicy:
    async def search(self, query, k):
        return [{"ref": "refund-policy.md#x", "heading": "x", "text": "y", "score": 1.0}]


@pytest.fixture
def svc():
    return ToolService(FakePayments(), FakePolicy())


async def test_scope_requires_a_known_ticket(svc):
    for bad in (None, "", "tkt_unknown", "not-a-ticket", "tkt_1' OR 1=1"):
        with pytest.raises(ToolInputError):
            await svc.scope(bad)


async def test_own_payment_is_visible_and_trimmed(svc):
    s = await svc.scope("tkt_1")
    out = await svc.get_payment(s, "pay_1")
    assert out["payment"]["id"] == "pay_1"
    assert "customer_id" not in out["payment"]


async def test_other_customers_payment_looks_like_it_does_not_exist(svc):
    s = await svc.scope("tkt_1")
    with pytest.raises(ToolInputError) as other:
        await svc.get_payment(s, "pay_9")
    with pytest.raises(ToolInputError) as missing:
        await svc.get_payment(s, "pay_404")
    assert str(other.value).replace("pay_9", "X") == str(missing.value).replace("pay_404", "X")


@pytest.mark.parametrize("tool", ["find_payments", "get_refund_history"])
async def test_other_customer_id_is_refused(svc, tool):
    s = await svc.scope("tkt_1")
    with pytest.raises(ToolInputError, match="access denied"):
        await getattr(svc, tool)(s, "cus_2")


async def test_propose_refund_scopes_to_ticket_and_checks_payment_owner(svc):
    s = await svc.scope("tkt_1")
    with pytest.raises(ToolInputError):
        await svc.propose_refund(s, action="full_refund", category="duplicate_charge", payment_id="pay_9",
                                 amount_paise=1000)
    out = await svc.propose_refund(s, action="no_refund", category="other", amount_paise=0)
    assert out["ticket_id"] == "tkt_1"
    assert svc.payments.proposals[-1]["ticket_id"] == "tkt_1"


async def test_propose_refund_validates_enums(svc):
    s = await svc.scope("tkt_1")
    with pytest.raises(ToolInputError):
        await svc.propose_refund(s, action="send_money", category="other")


def test_hash_embedder_is_deterministic_and_normalised():
    e = HashEmbedder()
    a, b = e.embed(["duplicate charge refund", "duplicate charge refund"])
    assert a == b and len(a) == DIM
    assert abs(sum(x * x for x in a) - 1) < 1e-6


def test_hash_embedder_ranks_the_right_section_first():
    e = HashEmbedder()
    sections = chunk(open("policy/refund-policy.md").read())
    vecs = e.embed([s[2] for s in sections])
    q = e.embed(["customer charged twice duplicate charge"])[0]
    best = max(range(len(sections)), key=lambda i: sum(x * y for x, y in zip(q, vecs[i], strict=True)))
    assert sections[best][0] == "duplicate-charges"
