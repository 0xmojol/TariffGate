"""Deterministic layer: schedule lookup, candidate narrowing, money arithmetic.

None of these tests install an LLM mock. Every case here uses an attribute
signature that narrows to exactly one heading, so reaching a clearance proves the
model was never consulted.
"""

import json

import pytest


CATEGORY_ARGS = dict(
    description="roasted coffee beans, wholesale lot",
    material="FOOD",
    function="BEVERAGE",
    origin="CN",
    currency="EUR",
    quantity=100,
    value_minor=40_000,
    freight_minor=2_000,
    insurance_minor=500,
)


def declare(contract, shipment_id, **overrides):
    args = dict(CATEGORY_ARGS)
    args.update(overrides)
    raw = contract.declare_shipment(shipment_id, **{k: args[k] for k in ARG_ORDER})
    return json.loads(raw)


ARG_ORDER = (
    "description",
    "material",
    "function",
    "origin",
    "currency",
    "quantity",
    "value_minor",
    "freight_minor",
    "insurance_minor",
)


@pytest.fixture()
def gate(direct_deploy):
    return direct_deploy("contracts/tariff_gate.py")


# ---------------------------------------------------------------------------
# narrowing table: what the code can settle alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "material,function,expected_band,expected_candidates",
    [
        ("FOOD", "BEVERAGE", "CODE", ["0901.21"]),
        ("PLASTIC", "PACKAGING", "CODE", ["3923.90"]),
        ("WOOD", "PACKAGING", "CODE", ["4415.20"]),
        ("METAL", "TOOL", "CODE", ["7326.90"]),
        ("TEXTILE", "WEARABLE", "MODEL", ["6109.10", "6110.20"]),
        ("ELECTRONIC", "COMPUTE", "MODEL", ["8471.30", "8473.30"]),
        ("ELECTRONIC", "POWER", "MODEL", ["8504.40", "8507.60"]),
        ("PAPER", "PACKAGING", "MODEL", ["4811.90", "4819.10"]),
        ("FOOD", "COMPUTE", "NONE", []),
        ("METAL", "WEARABLE", "NONE", []),
    ],
)
def test_narrowing_table(gate, material, function, expected_band, expected_candidates):
    row = json.loads(gate.explain_narrowing(material, function))
    assert row["band"] == expected_band, row
    assert row["candidates"] == expected_candidates, row
    if expected_band == "CODE":
        assert row["verdict"] == "PASS"
    elif expected_band == "MODEL":
        assert row["verdict"] == "NEEDS_CLASSIFICATION"
    else:
        assert row["verdict"] == "REVIEW"


def test_schedule_rows_are_readable(gate):
    row = json.loads(gate.get_tariff_row("8507.60"))
    assert row["heading"] == "8507.60"
    assert row["rate_bps"] == 900
    assert row["specific_minor"] == 2_500
    assert row["quota_cap"] == 50_000


# ---------------------------------------------------------------------------
# duty arithmetic: integers only, floor division, documented rounding
# ---------------------------------------------------------------------------


def test_ad_valorem_duty_floors_to_whole_minor_units(gate):
    record = declare(gate, "shp-coffee")
    # customs value 40000 + 2000 + 500 = 42500; 750 bps of 42500 is 3187.5
    assert record["customs_value_minor"] == 42_500
    assert record["heading"] == "0901.21"
    assert record["band"] == "CODE"
    assert record["rate_bps"] == 750
    assert record["ad_valorem_minor"] == 3_187
    assert record["specific_duty_minor"] == 0
    assert record["duty_minor"] == 3_187
    assert record["landed_minor"] == 45_687
    assert record["verdict"] == "CLEARED"


def test_preferential_origin_quarters_the_rate(gate):
    record = declare(gate, "shp-coffee-fr", origin="FR")
    assert record["preferential"] is True
    assert record["rate_bps"] == 187
    assert record["ad_valorem_minor"] == 794
    assert record["origin_group"] == "PREFERENTIAL"


def test_domestic_origin_is_duty_free(gate):
    record = declare(gate, "shp-coffee-de", origin="DE")
    assert record["origin_group"] == "DOMESTIC"
    assert record["duty_minor"] == 0
    assert record["verdict"] == "CLEARED_DOMESTIC"
    assert record["landed_minor"] == record["customs_value_minor"]


def test_de_minimis_clears_without_duty(gate):
    record = declare(gate, "shp-small", value_minor=9_000, freight_minor=0, insurance_minor=0)
    assert record["customs_value_minor"] == 9_000
    assert record["duty_minor"] == 0
    assert record["verdict"] == "CLEARED_DE_MINIMIS"


# ---------------------------------------------------------------------------
# quota accounting
# ---------------------------------------------------------------------------


def test_quota_is_consumed_and_reported(gate):
    record = declare(
        gate,
        "shp-pallet-1",
        description="wooden pallets for export packing",
        material="WOOD",
        function="PACKAGING",
        quantity=5_000,
        value_minor=300_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert record["heading"] == "4415.20"
    assert record["quota_consumed"] == 5_000
    assert record["quota_used_after"] == 5_000
    assert record["duty_minor"] == 12_000

    quota = json.loads(gate.get_quota("4415.20"))
    assert quota == {"heading": "4415.20", "cap": 20_000, "used": 5_000, "remaining": 15_000}


def test_quota_exhaustion_holds_instead_of_clearing(gate):
    declare(
        gate,
        "shp-pallet-1",
        description="wooden pallets for export packing",
        material="WOOD",
        function="PACKAGING",
        quantity=15_000,
        value_minor=300_000,
        freight_minor=0,
        insurance_minor=0,
    )
    held = declare(
        gate,
        "shp-pallet-2",
        description="wooden pallets for export packing",
        material="WOOD",
        function="PACKAGING",
        quantity=6_000,
        value_minor=300_000,
        freight_minor=0,
        insurance_minor=0,
    )
    assert held["verdict"] == "HOLD_QUOTA"
    assert held["duty_minor"] == 0
    assert held["quota_consumed"] == 0
    assert held["quota_used_after"] == 15_000
    assert json.loads(gate.get_quota("4415.20"))["remaining"] == 5_000


def test_cancellation_releases_quota(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    declare(
        gate,
        "shp-pallet-1",
        description="wooden pallets for export packing",
        material="WOOD",
        function="PACKAGING",
        quantity=15_000,
        value_minor=300_000,
    )
    cancelled = json.loads(gate.cancel_shipment("shp-pallet-1"))
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["quota_consumed"] == 0
    assert cancelled["quota_used_after"] == 0
    assert json.loads(gate.get_quota("4415.20"))["used"] == 0

    again = declare(
        gate,
        "shp-pallet-2",
        description="wooden pallets for export packing",
        material="WOOD",
        function="PACKAGING",
        quantity=20_000,
        value_minor=300_000,
    )
    assert again["verdict"] == "CLEARED"


def test_cancellation_needs_the_declarant(direct_vm, direct_deploy, direct_alice):
    gate = direct_deploy("contracts/tariff_gate.py")
    declare(gate, "shp-pallet-1")
    direct_vm.sender = direct_alice
    with direct_vm.expect_revert("only the declarant"):
        gate.cancel_shipment("shp-pallet-1")


def test_double_cancellation_is_rejected(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    declare(gate, "shp-pallet-1")
    gate.cancel_shipment("shp-pallet-1")
    with direct_vm.expect_revert("already cancelled"):
        gate.cancel_shipment("shp-pallet-1")


def test_cancelling_an_unknown_shipment_is_rejected(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    with direct_vm.expect_revert("not found"):
        gate.cancel_shipment("ghost")


# ---------------------------------------------------------------------------
# the empty band: attributes that match no heading
# ---------------------------------------------------------------------------


def test_unknown_attribute_pair_reviews_with_zero_money(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    record = declare(
        gate,
        "shp-odd",
        description="sealed device of unclear nature",
        material="FOOD",
        function="COMPUTE",
        quantity=3,
        value_minor=500_000,
    )
    assert record["band"] == "NONE"
    assert record["candidates"] == []
    assert record["heading"] == ""
    assert record["duty_minor"] == 0
    assert record["landed_minor"] == record["customs_value_minor"]
    assert record["verdict"] == "REVIEW"


# ---------------------------------------------------------------------------
# input validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"material": "CERAMIC"}, "unknown material family"),
        ({"function": "WEAPON"}, "unknown function class"),
        ({"origin": "ZZ"}, "unknown origin country"),
        ({"origin": ""}, "unknown origin country"),
        ({"currency": "JPY"}, "unsupported currency"),
        ({"quantity": 0}, "quantity out of range"),
        ({"quantity": 1_000_001}, "quantity out of range"),
        ({"value_minor": 0}, "value_minor must be positive"),
        ({"value_minor": -5}, "must not be negative"),
        ({"value_minor": 100_000_000_001}, "value_minor above the cap"),
        ({"freight_minor": -1}, "must not be negative"),
        ({"insurance_minor": 10_000_000_001}, "charges above the cap"),
        ({"description": "ab"}, "description must be 3-160 characters"),
        ({"description": "c" * 161}, "description must be 3-160 characters"),
    ],
)
def test_bad_declarations_are_rejected(direct_vm, direct_deploy, overrides, message):
    gate = direct_deploy("contracts/tariff_gate.py")
    with direct_vm.expect_revert(message):
        declare(gate, "shp-bad", **overrides)


@pytest.mark.parametrize("shipment_id", ["", "x" * 41])
def test_bad_shipment_ids_are_rejected(direct_vm, direct_deploy, shipment_id):
    gate = direct_deploy("contracts/tariff_gate.py")
    with direct_vm.expect_revert("shipment_id must be 1-40 characters"):
        declare(gate, shipment_id)


def test_duplicate_shipment_id_is_rejected(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    declare(gate, "shp-1")
    with direct_vm.expect_revert("already declared"):
        declare(gate, "shp-1")


def test_long_description_is_rejected_by_word_count(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    with direct_vm.expect_revert("too many words"):
        declare(gate, "shp-words", description=" ".join(["a"] * 41))


def test_unknown_shipment_and_heading_are_rejected(direct_vm, direct_deploy):
    gate = direct_deploy("contracts/tariff_gate.py")
    with direct_vm.expect_revert("not found"):
        gate.get_shipment("ghost")
    with direct_vm.expect_revert("unknown heading"):
        gate.get_quota("0000.00")
    with direct_vm.expect_revert("unknown heading"):
        gate.get_tariff_row("0000.00")


def test_counts_track_declarations(gate):
    assert json.loads(gate.get_counts()) == {"shipments": 0}
    declare(gate, "shp-1")
    declare(gate, "shp-2", origin="FR")
    assert json.loads(gate.get_counts()) == {"shipments": 2}


def test_record_carries_the_limitation_and_declarant(gate):
    record = declare(gate, "shp-1")
    assert record["declarant"].startswith("0x")
    assert "not a customs ruling" in record["limitation"]
    assert record["destination"] == "DE"
    assert record["status"] == "ACTIVE"
