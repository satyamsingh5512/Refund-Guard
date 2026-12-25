from datetime import UTC, datetime, timedelta

import pytest

from refundguard_worker.policy import Facts, PolicyConfig, evaluate

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
CFG = PolicyConfig()


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def payment(pid="pay_2", amount=24900, age=timedelta(days=2), customer="cus_1", status="captured", refunded=0,
            merchant="m_quickbite"):
    return {"id": pid, "customer_id": customer, "merchant_id": merchant, "amount_paise": amount,
            "refunded_paise": refunded, "refundable_paise": amount - refunded, "status": status,
            "captured_at": iso(NOW - age)}


def facts(p, others=(), refunds=(), risk=False):
    return Facts("cus_1", p, [p, *others], list(refunds), risk, NOW)


def prop(**over):
    base = {"action": "full_refund", "amount_paise": 24900, "category": "duplicate_charge", "confidence": 0.9}
    base.update(over)
    return base


DUP = payment("pay_1", age=timedelta(days=2, seconds=45))


def test_confirmed_small_duplicate_auto_approves():
    v = evaluate(prop(), facts(payment(), [DUP]), CFG)
    assert v.result == "auto_approve" and v.duplicate_confirmed


def test_claimed_duplicate_without_data_needs_human():
    v = evaluate(prop(), facts(payment()), CFG)
    assert v.result == "needs_human"
    assert any(h["rule"] == "not_auto_approvable" for h in v.hits)


def test_failed_attempt_is_not_a_duplicate():
    failed = {**DUP, "status": "failed"}
    assert evaluate(prop(), facts(payment(), [failed]), CFG).result == "needs_human"


@pytest.mark.parametrize("p,rule", [
    (payment(customer="cus_2"), "payment_belongs_to_customer"),
    (payment(status="failed"), "payment_captured"),
    (payment(refunded=24900), "within_refundable"),
])
def test_block_rules(p, rule):
    v = evaluate(prop(), facts(p, [DUP]), CFG)
    assert v.result == "block" and any(h["rule"] == rule for h in v.hits)


def test_missing_payment_blocks():
    assert evaluate(prop(), Facts("cus_1", None, [], [], False, NOW), CFG).result == "block"


def test_amount_above_refundable_blocks_even_with_high_confidence():
    assert evaluate(prop(amount_paise=5_000_000, confidence=1.0), facts(payment(), [DUP]), CFG).result == "block"


@pytest.mark.parametrize("over,f,rule", [
    ({"amount_paise": 300000}, facts(payment(amount=300000), [payment("pay_1", amount=300000,
                                                                      age=timedelta(days=2, seconds=30))]),
     "auto_approve_limit"),
    ({"confidence": 0.5}, facts(payment(), [DUP]), "agent_confidence"),
    ({"category": "fraud_claim"}, facts(payment(), [DUP]), "fraud_claim"),
    ({}, facts(payment(), [DUP], risk=True), "customer_risk_flag"),
    ({"category": "quality"}, facts(payment(age=timedelta(days=45))), "refund_window"),
    ({}, facts(payment(), [DUP], refunds=[{"status": "succeeded", "created_at": iso(NOW - timedelta(days=i))}
                                          for i in range(1, 5)]), "refund_frequency"),
    ({"action": "full_refund", "amount_paise": 10000}, facts(payment(), [DUP]), "full_refund_amount"),
])
def test_needs_human_rules(over, f, rule):
    v = evaluate(prop(**over), f, CFG)
    assert v.result == "needs_human" and any(h["rule"] == rule for h in v.hits), v.hits


def test_old_confirmed_duplicate_uses_the_longer_window():
    old = payment(age=timedelta(days=60))
    dup = payment("pay_1", age=timedelta(days=60, seconds=40))
    assert evaluate(prop(), facts(old, [dup]), CFG).result == "auto_approve"


@pytest.mark.parametrize("action", ["no_refund", "escalate"])
def test_non_refund_actions_need_no_decision(action):
    assert evaluate(prop(action=action), facts(payment()), CFG).result == "no_action"


def test_config_file_loads():
    cfg = PolicyConfig.load()
    assert cfg.auto_approve_limit_paise == 200000 and cfg.refund_window_days == 30
