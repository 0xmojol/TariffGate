"""Quota enforcement: no clearance may consume units the cap does not have.

The reported defect was that the duty free paths on a quota heading, DOMESTIC and
DE_MINIMIS, were decided before the quota room check. They cleared, and they still
recorded their quantity as consumed, so a 20,001 unit pallet shipment could pass
against the 20,000 unit cap and drive the used figure above the cap.

The rule these tests pin down: every path that consumes quota has to pass the room
check first. Room means the units already used plus the quantity declared is still
inside the cap. When it is not, the verdict is HOLD_QUOTA, the duty is zero, and
nothing is consumed.
"""

import json

import pytest


PALLET_CAP = 20_000
BATTERY_CAP = 50_000


def declare(contract, shipment_id, **overrides):
    args = {
        "description": "wooden pallets for export packing",
        "material": "WOOD",
        "function": "PACKAGING",
        "origin": "DE",
        "currency": "EUR",
        "quantity": 1_000,
        "value_minor": 300_000,
        "freight_minor": 0,
        "insurance_minor": 0,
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


def quota(gate, heading):
    return json.loads(gate.get_quota(heading))


@pytest.fixture()
def gate(direct_deploy):
    return direct_deploy("contracts/tariff_gate.py")


# ---------------------------------------------------------------------------
# the reported case: an over cap declaration on the duty free paths
# ---------------------------------------------------------------------------


def test_declaration_above_the_cap_is_held(gate):
    """20,001 units against a 20,000 unit cap never clears."""
    record = declare(gate, "shp-over", origin="CN", quantity=20_001)
    assert record["heading"] == "4415.20"
    assert record["verdict"] == "HOLD_QUOTA"
    assert record["duty_minor"] == 0
    assert record["quota_consumed"] == 0
    assert record["quota_used_after"] == 0
    assert quota(gate, "4415.20") == {
        "heading": "4415.20",
        "cap": PALLET_CAP,
        "used": 0,
        "remaining": PALLET_CAP,
    }


def test_domestic_above_the_cap_is_held(gate):
    """The defect: a domestic shipment used to clear and overshoot the cap."""
    record = declare(gate, "shp-dom-over", origin="DE", quantity=20_001)
    assert record["origin_group"] == "DOMESTIC"
    assert record["verdict"] == "HOLD_QUOTA"
    assert record["duty_minor"] == 0
    assert record["quota_consumed"] == 0
    assert quota(gate, "4415.20")["used"] == 0
    assert quota(gate, "4415.20")["remaining"] == PALLET_CAP


def test_de_minimis_above_the_cap_is_held(gate):
    """The defect: a de minimis shipment used to clear and overshoot the cap."""
    record = declare(
        gate,
        "shp-minimis-over",
        origin="CN",
        quantity=20_001,
        value_minor=1_000,
    )
    assert record["customs_value_minor"] == 1_000
    assert record["verdict"] == "HOLD_QUOTA"
    assert record["duty_minor"] == 0
    assert record["quota_consumed"] == 0
    assert quota(gate, "4415.20")["used"] == 0


def test_domestic_and_de_minimis_still_clear_inside_the_room(gate):
    """The fix must not turn the duty free paths into holds when room exists."""
    domestic = declare(gate, "shp-dom", origin="DE", quantity=2_000)
    assert domestic["verdict"] == "CLEARED_DOMESTIC"
    assert domestic["duty_minor"] == 0
    assert domestic["quota_consumed"] == 2_000
    assert domestic["quota_used_after"] == 2_000

    small = declare(gate, "shp-small", origin="CN", quantity=500, value_minor=1_000)
    assert small["verdict"] == "CLEARED_DE_MINIMIS"
    assert small["duty_minor"] == 0
    assert small["quota_consumed"] == 500
    assert small["quota_used_after"] == 2_500
    assert quota(gate, "4415.20")["remaining"] == PALLET_CAP - 2_500


def test_a_declaration_that_exactly_fills_the_cap_clears(gate):
    """The boundary itself is inside the cap, not outside it."""
    record = declare(gate, "shp-full", origin="DE", quantity=PALLET_CAP)
    assert record["verdict"] == "CLEARED_DOMESTIC"
    assert record["quota_consumed"] == PALLET_CAP
    assert quota(gate, "4415.20")["remaining"] == 0


# ---------------------------------------------------------------------------
# declaration after exhaustion
# ---------------------------------------------------------------------------


def test_declaration_after_exhaustion_is_held_on_every_path(gate):
    """Once the cap is used up, one more unit is held, whatever the origin."""
    declare(gate, "shp-full", origin="CN", quantity=PALLET_CAP, value_minor=300_000)

    standard = declare(gate, "shp-after-1", origin="CN", quantity=1, value_minor=300_000)
    assert standard["verdict"] == "HOLD_QUOTA"
    assert standard["quota_consumed"] == 0

    domestic = declare(gate, "shp-after-2", origin="DE", quantity=1)
    assert domestic["verdict"] == "HOLD_QUOTA"
    assert domestic["quota_consumed"] == 0

    minimis = declare(gate, "shp-after-3", origin="CN", quantity=1, value_minor=1_000)
    assert minimis["verdict"] == "HOLD_QUOTA"
    assert minimis["quota_consumed"] == 0

    assert quota(gate, "4415.20") == {
        "heading": "4415.20",
        "cap": PALLET_CAP,
        "used": PALLET_CAP,
        "remaining": 0,
    }


# ---------------------------------------------------------------------------
# cancellation restores quota
# ---------------------------------------------------------------------------


def test_cancellation_restores_the_room_and_unblocks_a_held_declaration(gate):
    first = declare(gate, "shp-dom-1", origin="DE", quantity=18_000)
    assert first["verdict"] == "CLEARED_DOMESTIC"
    assert first["quota_used_after"] == 18_000

    held = declare(gate, "shp-dom-2", origin="DE", quantity=3_000)
    assert held["verdict"] == "HOLD_QUOTA"
    assert held["quota_consumed"] == 0
    assert quota(gate, "4415.20")["remaining"] == 2_000

    cancelled = json.loads(gate.cancel_shipment("shp-dom-1"))
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["quota_consumed"] == 0
    assert quota(gate, "4415.20") == {
        "heading": "4415.20",
        "cap": PALLET_CAP,
        "used": 0,
        "remaining": PALLET_CAP,
    }

    retried = declare(gate, "shp-dom-3", origin="DE", quantity=3_000)
    assert retried["verdict"] == "CLEARED_DOMESTIC"
    assert retried["quota_consumed"] == 3_000
    assert quota(gate, "4415.20")["used"] == 3_000


def test_a_cancelled_hold_does_not_release_units_it_never_used(gate):
    held = declare(gate, "shp-held", origin="DE", quantity=20_001)
    assert held["verdict"] == "HOLD_QUOTA"
    cancelled = json.loads(gate.cancel_shipment("shp-held"))
    assert cancelled["quota_consumed"] == 0
    assert quota(gate, "4415.20")["used"] == 0


# ---------------------------------------------------------------------------
# the invariant, over a mixed sequence
# ---------------------------------------------------------------------------


def test_used_never_exceeds_the_cap_across_a_mixed_sequence(gate):
    plan = [
        ("seq-1", "DE", 9_000, 300_000),
        ("seq-2", "CN", 9_000, 300_000),
        ("seq-3", "CN", 5_000, 1_000),
        ("seq-4", "DE", 2_000, 300_000),
        ("seq-5", "CN", 1, 300_000),
        ("seq-6", "DE", 1, 300_000),
        ("seq-7", "CN", 1, 1_000),
    ]
    cleared = 0
    for shipment_id, origin, quantity, value in plan:
        record = declare(
            gate,
            shipment_id,
            origin=origin,
            quantity=quantity,
            value_minor=value,
        )
        snapshot = quota(gate, "4415.20")
        assert snapshot["used"] <= snapshot["cap"]
        assert snapshot["remaining"] == snapshot["cap"] - snapshot["used"]
        assert record["quota_used_after"] == snapshot["used"]
        if record["verdict"] in ("CLEARED", "CLEARED_DOMESTIC", "CLEARED_DE_MINIMIS"):
            cleared += record["quota_consumed"]
        else:
            assert record["verdict"] == "HOLD_QUOTA"
            assert record["quota_consumed"] == 0
            assert record["duty_minor"] == 0
    assert cleared == quota(gate, "4415.20")["used"]


# ---------------------------------------------------------------------------
# the consensus path has to reach the same verdict
# ---------------------------------------------------------------------------


def mock_choice(direct_vm, heading):
    direct_vm.mock_llm(r"TARIFF_CLASSIFICATION", json.dumps({"h": heading}))


BATTERY = dict(
    description="lithium-ion battery pack for power tools",
    material="ELECTRONIC",
    function="POWER",
    currency="EUR",
    value_minor=5_000_000,
    freight_minor=0,
    insurance_minor=0,
)


def test_validator_agrees_when_a_domestic_model_band_shipment_is_held(direct_vm, gate):
    """A domestic battery shipment over the cap is a hold, and validators see it."""
    mock_choice(direct_vm, "8507.60")
    record = declare(
        gate,
        "shp-bat-dom-over",
        origin="DE",
        quantity=BATTERY_CAP + 1,
        **BATTERY,
    )
    assert record["band"] == "MODEL"
    assert record["heading"] == "8507.60"
    assert record["verdict"] == "HOLD_QUOTA"
    assert record["duty_minor"] == 0
    assert record["quota_consumed"] == 0
    assert quota(gate, "8507.60")["used"] == 0

    direct_vm.clear_mocks()
    mock_choice(direct_vm, "8507.60")
    assert direct_vm.run_validator() is True


def test_validator_refuses_a_leader_that_escapes_the_hold_by_dropping_the_heading(
    direct_vm, gate
):
    """Empty heading means REVIEW, the hold means HOLD_QUOTA, so they disagree."""
    mock_choice(direct_vm, "8507.60")
    declare(
        gate,
        "shp-bat-dom-over",
        origin="DE",
        quantity=BATTERY_CAP + 1,
        **BATTERY,
    )
    forged = json.dumps(
        {
            "band": "MODEL",
            "candidates": ["8504.40", "8507.60"],
            "heading": "",
            "quantity": BATTERY_CAP + 1,
            "customs_value_minor": 5_000_000,
            "origin_group": "DOMESTIC",
        }
    )
    assert direct_vm.run_validator(leader_result=forged) is False
