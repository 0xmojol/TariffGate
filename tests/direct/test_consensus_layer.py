"""Consensus layer: the model picks a heading, the network agrees on the money.

The interesting property here is that agreement is defined on the consequence
(duty, verdict, quota units) and not on the heading. Two headings that imply the
same payable amount are interchangeable, and a heading that changes the amount is
refused even when the model chose it confidently.
"""

import json

import pytest


def declare(contract, shipment_id, **overrides):
    args = {
        "description": "plain cotton t-shirts",
        "material": "TEXTILE",
        "function": "WEARABLE",
        "origin": "CN",
        "currency": "EUR",
        "quantity": 10,
        "value_minor": 20_000,
        "freight_minor": 1_500,
        "insurance_minor": 500,
    }
    args.update(overrides)
    raw = contract.declare_shipment(
        shipment_id,
        args["description"],
        args["material"],
        args["function"],
        args["origin"],
        args["currency"],
        args["quantity"],
        args["value_minor"],
        args["freight_minor"],
        args["insurance_minor"],
    )
    return json.loads(raw)


@pytest.fixture()
def gate(direct_deploy):
    return direct_deploy("contracts/tariff_gate.py")


def mock_choice(direct_vm, heading):
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", json.dumps({"h": heading}))


# ---------------------------------------------------------------------------
# the model band
# ---------------------------------------------------------------------------


def test_model_band_records_the_chosen_heading(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    record = declare(gate, "shp-tee")
    assert record["band"] == "MODEL"
    assert record["candidates"] == ["6109.10", "6110.20"]
    assert record["heading"] == "6109.10"
    assert record["rate_bps"] == 1200
    assert record["duty_minor"] == 2_640
    assert record["verdict"] == "CLEARED"


def test_model_band_accepts_the_other_candidate(direct_vm, gate):
    mock_choice(direct_vm, "6110.20")
    record = declare(gate, "shp-pullover", description="knitted cotton pullover")
    assert record["heading"] == "6110.20"
    assert record["duty_minor"] == 2_640


def test_specific_duty_is_per_thousand_units(direct_vm, gate):
    mock_choice(direct_vm, "8507.60")
    record = declare(
        gate,
        "shp-battery",
        description="lithium-ion battery pack for power tools",
        material="ELECTRONIC",
        function="POWER",
        quantity=20_000,
        value_minor=5_000_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert record["rate_bps"] == 900
    assert record["specific_minor_per_1000"] == 2_500
    assert record["ad_valorem_minor"] == 450_000
    assert record["specific_duty_minor"] == 50_000
    assert record["duty_minor"] == 500_000
    assert record["quota_consumed"] == 20_000
    assert record["verdict"] == "CLEARED"


def test_preferential_origin_waives_the_specific_duty(direct_vm, gate):
    mock_choice(direct_vm, "8507.60")
    record = declare(
        gate,
        "shp-battery-fr",
        description="lithium-ion battery pack for power tools",
        material="ELECTRONIC",
        function="POWER",
        origin="FR",
        quantity=20_000,
        value_minor=5_000_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert record["preferential"] is True
    assert record["specific_minor_per_1000"] == 0
    assert record["duty_minor"] == 112_500


def test_quota_ceiling_holds_a_model_band_shipment(direct_vm, gate):
    mock_choice(direct_vm, "8507.60")
    common = dict(
        description="lithium-ion battery pack for power tools",
        material="ELECTRONIC",
        function="POWER",
        value_minor=5_000_000,
        freight_minor=0,
        insurance_minor=0,
    )
    first = declare(gate, "shp-b1", quantity=45_000, **common)
    assert first["verdict"] == "CLEARED"
    assert first["quota_used_after"] == 45_000

    held = declare(gate, "shp-b2", quantity=10_000, **common)
    assert held["verdict"] == "HOLD_QUOTA"
    assert held["duty_minor"] == 0
    assert held["quota_consumed"] == 0
    assert held["quota_used_after"] == 45_000
    assert json.loads(gate.get_quota("8507.60"))["used"] == 45_000


# ---------------------------------------------------------------------------
# fail closed when the answer is unusable
# ---------------------------------------------------------------------------


def test_heading_outside_the_candidate_list_reviews(direct_vm, gate):
    mock_choice(direct_vm, "8471.30")
    record = declare(gate, "shp-tee")
    assert record["heading"] == ""
    assert record["duty_minor"] == 0
    assert record["verdict"] == "REVIEW"


def test_malformed_answer_reviews(direct_vm, gate):
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", "It looks like a t-shirt to me.")
    record = declare(gate, "shp-tee")
    assert record["heading"] == ""
    assert record["verdict"] == "REVIEW"


def test_empty_heading_from_the_model_reviews(direct_vm, gate):
    mock_choice(direct_vm, "")
    record = declare(gate, "shp-tee")
    assert record["heading"] == ""
    assert record["verdict"] == "REVIEW"


def test_wrong_shape_answer_reviews(direct_vm, gate):
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", json.dumps({"heading": "6109.10"}))
    record = declare(gate, "shp-tee")
    assert record["heading"] == ""
    assert record["verdict"] == "REVIEW"


# ---------------------------------------------------------------------------
# validator behaviour: agreement on the consequence
# ---------------------------------------------------------------------------


def test_validator_agrees_when_two_headings_share_a_rate(direct_vm, gate):
    """6109.10 and 6110.20 both carry 1200 bps, so the money cannot tell them apart."""
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")

    direct_vm.clear_mocks()
    mock_choice(direct_vm, "6110.20")
    assert direct_vm.run_validator() is True


def test_validator_refuses_a_heading_that_changes_the_money(direct_vm, gate):
    """Laptop at 0 bps against computer parts at 350 bps is a different payable amount."""
    mock_choice(direct_vm, "8471.30")
    declare(
        gate,
        "shp-laptop",
        description="portable laptop computer",
        material="ELECTRONIC",
        function="COMPUTE",
        quantity=3,
        value_minor=250_000,
        freight_minor=0,
        insurance_minor=0,
    )

    direct_vm.clear_mocks()
    mock_choice(direct_vm, "8473.30")
    assert direct_vm.run_validator() is False


def test_validator_refuses_a_heading_that_changes_quota_consumption(direct_vm, gate):
    """8504.40 uses no quota while 8507.60 does, so the consequence differs."""
    mock_choice(direct_vm, "8504.40")
    declare(
        gate,
        "shp-power",
        description="mains power adapter for a laptop",
        material="ELECTRONIC",
        function="POWER",
        quantity=1_000,
        value_minor=1_000_000,
        freight_minor=0,
        insurance_minor=0,
    )

    direct_vm.clear_mocks()
    mock_choice(direct_vm, "8507.60")
    assert direct_vm.run_validator() is False


def test_validator_refuses_an_unusable_own_answer(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")

    direct_vm.clear_mocks()
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", "no idea")
    assert direct_vm.run_validator() is False


def test_validator_agrees_in_the_code_band_without_any_model(direct_vm, gate):
    """No mock is installed: if the validator called a model this would fail."""
    declare(
        gate,
        "shp-coffee",
        description="roasted coffee beans, wholesale lot",
        material="FOOD",
        function="BEVERAGE",
        origin="CN",
        quantity=100,
        value_minor=40_000,
        freight_minor=2_000,
        insurance_minor=500,
    )

    direct_vm.clear_mocks()
    assert direct_vm.run_validator() is True


def test_validator_refuses_a_leader_that_hides_a_candidate(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")

    forged = json.dumps(
        {
            "band": "MODEL",
            "candidates": ["6109.10"],
            "heading": "6109.10",
            "quantity": 10,
            "customs_value_minor": 22_000,
            "origin_group": "STANDARD",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False


def test_validator_refuses_a_leader_that_changes_the_band(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")

    forged = json.dumps(
        {
            "band": "CODE",
            "candidates": ["6109.10", "6110.20"],
            "heading": "6109.10",
            "quantity": 10,
            "customs_value_minor": 22_000,
            "origin_group": "STANDARD",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False


def test_validator_refuses_a_leader_that_smuggles_a_cheaper_origin(direct_vm, gate):
    """The stored origin group is an input the validator also recomputes."""
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")

    forged = json.dumps(
        {
            "band": "MODEL",
            "candidates": ["6109.10", "6110.20"],
            "heading": "6109.10",
            "quantity": 10,
            "customs_value_minor": 22_000,
            "origin_group": "PREFERENTIAL",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False


def test_validator_refuses_a_non_return_leader_result(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")
    assert direct_vm.run_validator(leader_error=RuntimeError("boom")) is False


# ---------------------------------------------------------------------------
# storage and independence
# ---------------------------------------------------------------------------


def test_two_shipments_are_stored_independently(direct_vm, gate):
    mock_choice(direct_vm, "6109.10")
    first = declare(gate, "shp-1")
    second = declare(
        gate,
        "shp-2",
        description="roasted coffee beans, wholesale lot",
        material="FOOD",
        function="BEVERAGE",
        quantity=100,
        value_minor=40_000,
        freight_minor=2_000,
        insurance_minor=500,
    )
    assert first["shipment_seq"] == "1"
    assert second["shipment_seq"] == "2"
    assert json.loads(gate.get_shipment("shp-2"))["heading"] == "0901.21"
    assert json.loads(gate.get_counts()) == {"shipments": 2}


def test_shipments_with_no_heading_do_not_consume_quota(direct_vm, gate):
    mock_choice(direct_vm, "9999.99")
    record = declare(
        gate,
        "shp-battery",
        description="lithium-ion battery pack for power tools",
        material="ELECTRONIC",
        function="POWER",
        quantity=10_000,
        value_minor=5_000_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert record["verdict"] == "REVIEW"
    assert json.loads(gate.get_quota("8507.60"))["used"] == 0


# ---------------------------------------------------------------------------
# the empty band is a code decision and the validator has to accept it
# ---------------------------------------------------------------------------


def test_validator_agrees_in_the_empty_band(direct_vm, gate):
    """No candidate, no heading, REVIEW. No mock is installed on purpose."""
    record = declare(
        gate,
        "shp-odd",
        description="sealed sample kit of unclear nature",
        material="FOOD",
        function="COMPUTE",
        quantity=3,
        value_minor=500_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert record["band"] == "NONE"
    assert record["verdict"] == "REVIEW"

    direct_vm.clear_mocks()
    assert direct_vm.run_validator() is True


def test_validator_refuses_a_heading_forged_into_the_empty_band(direct_vm, gate):
    declare(
        gate,
        "shp-odd",
        description="sealed sample kit of unclear nature",
        material="FOOD",
        function="COMPUTE",
        quantity=3,
        value_minor=500_000,
        freight_minor=0,
        insurance_minor=0,
    )
    forged = json.dumps(
        {
            "band": "NONE",
            "candidates": ["0901.21"],
            "heading": "0901.21",
            "quantity": 3,
            "customs_value_minor": 500_000,
            "origin_group": "STANDARD",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False


def test_validator_refuses_a_downgraded_band(direct_vm, gate):
    """A leader cannot turn a two heading question into the empty band."""
    mock_choice(direct_vm, "6109.10")
    declare(gate, "shp-tee")
    forged = json.dumps(
        {
            "band": "NONE",
            "candidates": [],
            "heading": "",
            "quantity": 10,
            "customs_value_minor": 22_000,
            "origin_group": "STANDARD",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False


def test_validator_agrees_when_both_models_decline_to_classify(direct_vm, gate):
    """Two unusable answers are the same consequence, so the leader is accepted."""
    mock_choice(direct_vm, "")
    record = declare(gate, "shp-tee")
    assert record["verdict"] == "REVIEW"

    direct_vm.clear_mocks()
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", "no candidate fits")
    assert direct_vm.run_validator() is True
