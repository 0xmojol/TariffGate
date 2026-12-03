# TariffGate

**A GenLayer Intelligent Contract primitive that classifies a shipment against a fixed tariff
schedule and computes duty in integer minor units, where the model may only pick one heading out
of a candidate list the code has already narrowed.**

Every customs line ever filed asks the same two questions. Which row of the tariff does this
product belong to, and how much duty follows from that row. The second question is arithmetic and
belongs to code. The first is a judgement, but a narrow one, because most of it is already decided
by the declared attributes.

TariffGate splits the work along that line.

```
declare_shipment("shp-coffee", "roasted coffee beans, wholesale lot",
                 "FOOD", "BEVERAGE", "CN", "EUR", 100, 40000, 2000, 500)
  -> band CODE, heading 0901.21, duty 3187, CLEARED

declare_shipment("shp-tee", "plain cotton t-shirts",
                 "TEXTILE", "WEARABLE", "CN", "EUR", 10, 20000, 1500, 500)
  -> band MODEL, the model picks between 6109.10 and 6110.20, duty 2640 either way

declare_shipment("shp-odd", "sealed sample kit of unclear nature",
                 "FOOD", "COMPUTE", "CN", "EUR", 3, 500000, 0, 0)
  -> band NONE, no heading exists, REVIEW, and no model is called
```

## Why this is a primitive and not a wrapper

| Concern | TariffGate |
| --- | --- |
| A model decides the duty | No. The model answers with a heading code, and only from a list the code produced. Every amount is computed in Python. |
| A model decides whether to clear a shipment | No. The model never returns a verdict. It returns one code out of a short list, or nothing. |
| A model decides whether attributes even have a heading | No. An empty candidate list is a code answer: `REVIEW`, no prompt, no call. |
| A leader can pick a cheaper heading | Not usefully. The validator rebuilds the candidate list, rejects any heading outside it, and compares the payable consequence rather than the label. |
| A leader can hide or reshuffle the candidate list | No. The sorted list is rebuilt on the validator and compared item by item. |
| A leader can smuggle a preferential origin or a different value | No. `origin_group`, `quantity` and `customs_value_minor` are recomputed and compared before any money is discussed. |
| Numbers are floats that drift | No. Minor units, basis points, integer floor division. There is no `float` in the file. |
| The result is readable by another contract | Yes. `get_shipment`, `get_quota`, `explain_narrowing` and `get_tariff_row` are free views. |

## The deterministic layer

Everything below is computed in code.

| Step | What it does |
| --- | --- |
| schedule | a finite, documented table of headings. Each row carries an ad valorem rate in basis points, a specific duty per 1000 units, and a quota cap |
| narrowing | the declared pair of attributes (material family, function class) is matched against the schedule, producing a sorted candidate list |
| origin group | the origin country resolves to `DOMESTIC`, `PREFERENTIAL` or `STANDARD` from two documented lists |
| rates | domestic origin zeroes the duty, preferential origin quarters the ad valorem rate and waives the specific duty |
| CIF value | goods value plus freight plus insurance, in minor units |
| ad valorem duty | `value * rate_bps // 10000`, floored, never rounded up |
| specific duty | `quantity * specific_minor_per_1000 // 1000`, floored |
| de minimis | a CIF value under the documented threshold clears at zero duty |
| quota | a per heading counter with a ceiling, consumed by quantity, released on cancellation |
| quota gate | checked before any clearing verdict, so a domestic or de minimis clearance on a quota heading is held when the remaining room is too small |
| verdict | derived from the above, never from the model |

| Band | Condition | Who decides | Verdict |
| --- | --- | --- | --- |
| `CODE` | the attributes match exactly one heading | code | `CLEARED`, `CLEARED_DE_MINIMIS`, `CLEARED_DOMESTIC` or `HOLD_QUOTA` |
| `MODEL` | the attributes match two or more headings | model picks one candidate, code does the rest | as above |
| `NONE` | the attributes match no heading | code, no prompt at all | `REVIEW` |

## What the model decides, and what the code decides

| Step | Done by |
| --- | --- |
| Validate every field, range, currency and country | code |
| Build the candidate list from the schedule | code |
| Choose the applicable rate, specific duty and quota cap | code |
| Compute CIF, ad valorem duty, specific duty, landed value | code |
| Decide de minimis, domestic treatment and quota room | code |
| Pick one heading out of the candidate list in the `MODEL` band | model |
| Derive the verdict, store the record, move the quota counter | code |

## Consensus design

The interesting part of this contract is what it asks validators to agree on.

**Agreement is defined on the consequence, not on the label.** A validator does all of this, in
order:

1. Rebuilds the candidate list from the declared attributes and compares it to the leader's list,
   sorted, item by item.
2. Requires the leader's band to equal its own, and requires the leader's heading to be inside the
   candidate list. The empty band must arrive with no candidates and no heading.
3. Recomputes `origin_group`, `quantity` and `customs_value_minor` and compares them to the
   leader's payload.
4. Runs its own classification question in the `MODEL` band, and runs no model at all in the
   `CODE` and `NONE` bands.
5. Computes the payable consequence for both headings and compares `duty_minor`, `verdict` and
   `quota_consumed`.

If the two headings imply the same money, the validator accepts even though the labels differ.
`6109.10` and `6110.20` both carry 1200 basis points, so a t-shirt and a pullover are
interchangeable for duty purposes, and the network says so instead of splitting hairs. If the two
headings imply different money, the validator votes against the leader and the transaction does not
write state.

That is a deliberate trade. The stored record keeps the heading the network accepted, and the
README states the consequence plainly: two headings with identical rates are treated as
interchangeable. A registry that needs the label itself to be stable should require exact heading
equality in `validator_fn`, and the tests show what changes.

## State design

All state is bounded. One record per `shipment_id`, one counter per heading.

```
shipments:    TreeMap[str, str]   # shipment_id -> full decision record
quota_used:   TreeMap[str, str]   # heading     -> units consumed so far
shipment_seq: u256
```

A shipment record is written once and never edited, except by `cancel_shipment`, which sets
`status` to `CANCELLED` and releases the quota the shipment had consumed. Only the declarant can
cancel, and only once. Nothing grows per call except the two maps above, and the quota counter is
the only value that changes after the first write.

## API

| Method | Type | Purpose |
| --- | --- | --- |
| `declare_shipment(shipment_id, description, material, function, origin, currency, quantity, value_minor, freight_minor, insurance_minor)` | write | classify one shipment, compute duty, consume quota |
| `cancel_shipment(shipment_id)` | write | declarant-only cancellation that releases quota |
| `get_shipment(shipment_id)` | view | full decision record |
| `get_quota(heading)` | view | cap, used and remaining units for one heading |
| `get_counts()` | view | number of shipments on record |
| `explain_narrowing(material, function)` | view | the deterministic layer only: band, candidates and their rows |
| `get_tariff_row(heading)` | view | one schedule row |

`explain_narrowing` is the builder-facing tool. It answers "would this declaration need a model at
all, and what would it be choosing between" without paying for a write.

## Verification

```bash
pip install -r requirements.txt
genvm-lint check contracts/tariff_gate.py
pytest tests/direct -q
```

Measured on this revision of the repository:

| Check | Result |
| --- | --- |
| `genvm-lint check` | lint and validation passed, 7 methods (5 view, 2 write) |
| `pytest tests/direct` | **78 passed** |
| deploy on Studionet (the evidence table below) | `FINALIZED`, execution `SUCCESS`, `MAJORITY_AGREE` |

Coverage of the two layers:

* `tests/direct/test_quota_enforcement.py` (11 cases): the reported defect and its neighbours.
  A 20,001 unit declaration against a 20,000 unit cap, a domestic declaration above the cap, a
  de minimis declaration above the cap, the same two paths still clearing when room exists, the
  exact fill boundary, declarations after exhaustion on all three paths, cancellation restoring
  the room and unblocking a held declaration, cancelling a hold that never consumed anything, a
  mixed sequence asserting after every call that `used <= cap` and `remaining == cap - used`, and
  two validator cases proving the consensus path reaches the same hold.
* `tests/direct/test_deterministic_layer.py` (43 cases): the full narrowing table for every
  attribute pair in the schedule, the ad valorem floor, the specific duty per thousand units,
  preferential and domestic treatment, de minimis, quota consumption, quota exhaustion, quota
  release on cancellation, the empty band, and every rejection path in declaration and
  cancellation.
* `tests/direct/test_consensus_layer.py` (24 cases): the model band choosing each candidate, the
  specific duty path, preferential origin waiving the specific duty, quota holding a model band
  shipment, unusable answers degrading to `REVIEW`, and validator behaviour. The validator tests
  include agreement when two headings share a rate, refusal when a heading changes the money,
  refusal when a heading changes quota consumption, refusal of a forged candidate list, refusal of
  a downgraded band, refusal of a smuggled origin group, and agreement in the machine and empty
  bands with no model installed at all.

The GLSim address is local-only and is not submission evidence; the Studio deployment below is.

### Live deployment evidence (Studionet)

Contract address:
`0x0e4ae5BbCF96D6BA6B27e8be852d49b32dE04ce5`
(<https://explorer-studio.genlayer.com/address/0x0e4ae5BbCF96D6BA6B27e8be852d49b32dE04ce5>)

| step | transaction |
| --- | --- |
| deploy | `0x6705ed5db0275fcdbe923c214e576093d6c31a2ed55ed751c61e1563d3ab9f07` |
| `declare_shipment` shp-quota-over | `0xbb0d1cb8321bdf70a28cf853beba55bf449513ee0d030a1f240b1bca566945d2` |
| `declare_shipment` shp-quota-minimis | `0x90769f8509007dad60ab8815422496024d223a0dfc9300b22ded32ab72c568e2` |
| `declare_shipment` shp-quota-full | `0x745b6c1eddf08d8b67fdd55dd145f5a40cfe84601d3c9f29ce7cc07ae0b46bd1` |
| `declare_shipment` shp-quota-after | `0xe55c0aa2277a702eb6356629d41740c66d4d3271018a99f6341de934ec481343` |
| `cancel_shipment` shp-quota-full | `0x57c2eb203a6c70dd149c5112891b784c8c2d02a4d63c1919dbb79ea39ea25597` |
| `declare_shipment` shp-quota-retry | `0x3169089ef9059fe2b5f3e0b4c997f8c021e1316b6bc775c2ae87767ba5aaca6f` |

Every one of those seven transactions reached `FINALIZED` with `MAJORITY_AGREE` and successful
execution.

Read back from the records the contract stored, in the order they were written:

```
shp-quota-over     DOMESTIC  4415.20  20001 units  HOLD_QUOTA        consumed     0  used     0
shp-quota-minimis  STANDARD  4415.20  20001 units  HOLD_QUOTA        consumed     0  used     0
shp-quota-full     DOMESTIC  4415.20  20000 units  CLEARED_DOMESTIC  consumed 20000  used 20000
shp-quota-after    DOMESTIC  4415.20      1 unit   HOLD_QUOTA        consumed     0  used 20000
shp-quota-full     cancel                                      CANCELLED  consumed     0  used     0
shp-quota-retry    DOMESTIC  4415.20  20000 units  CLEARED_DOMESTIC  consumed 20000  used 20000
```

That sequence is the whole report: a declaration above the cap is held from a clean contract, the
same holds on the de minimis path, an exact fill consumes the cap, the next unit is held, cancelling
the fill returns the room, and the same quantity then clears again.

Source identity: the SHA-256 of the `contract_code` carried by the deploy transaction is
`9023201f093ad333cf5f248d1c7e1a3198ad0b43c4038f11aa7fbf5fe0a7f7ba` once line endings are
normalised (Studio stores the file with CRLF). The same hash comes from `contracts/tariff_gate.py`,
and the deployed source contains `has_quota` in three places and no `elif not quota_room` branch,
which is the fix described below.

The previous deployment at `0xb1EF1AFAe1d9aB816557fa3e01F4E3AF00451CAA` is kept as history. It is
the version that fixed the empty band and it is still readable on the explorer.

### One honest failure, and what it changed

The first Studionet deployment of this contract stored three correct decisions and then refused
the fourth with `result_name = MAJORITY_DISAGREE`. The leader's answer was right. The validator was
wrong.

The empty band is the case where the declared attributes match no heading at all, and the design
says that this is a code decision with no prompt. The first version of `validator_fn` nonetheless
required the leader's band to be `CODE` or `MODEL`, and its model branch was an `if CODE ... else`,
so the `NONE` band fell through into a prompt that never should have run. On a network with no
model available for that call, every validator returned `False`, three of them voted against the
leader, and nothing was written.

The direct tests of that version did not catch it because they only asserted the stored record for
the empty band, and never ran the validator against it. That is the gap between "the state looks
right" and "the network agrees". Three tests were added: agreement in the empty band, refusal of a
heading forged into that band, and refusal of a leader that downgrades a two candidate question to
the empty band. The contract was redeployed, and the fourth transaction now reaches
`MAJORITY_AGREE` with the same stored `REVIEW`.

### The second defect: quota room on the duty free paths

The shape of the bug was an ordering mistake. The verdict was chosen in this order: domestic
first, then de minimis, then quota room, then clearance. A domestic or de minimis shipment on a
quota heading therefore got its verdict before anyone looked at the cap. It cleared, and because
the consumption step only asked whether the verdict was a clearance, it recorded its full quantity
against the heading. A 20,001 unit pallet declaration against the 20,000 unit cap of `4415.20`
cleared, and `get_quota` then reported `used 20001, remaining 0`, which is a counter above its own
ceiling.

Reproduced before the fix, on an otherwise clean contract:

```
declare_shipment origin DE, WOOD/PACKAGING, 20001 units
  -> verdict CLEARED_DOMESTIC, quota_consumed 20001
  -> get_quota("4415.20") = cap 20000, used 20001, remaining 0

declare_shipment origin CN, CIF 1000, WOOD/PACKAGING, 20001 units
  -> verdict CLEARED_DE_MINIMIS, quota_consumed 20001
  -> get_quota("4415.20") = cap 20000, used 20001, remaining 0
```

The fix is one reordering plus one flag. `_derive` now asks first whether the heading has a cap and
the declaration fits in the remaining room. If it does not, the verdict is `HOLD_QUOTA`, the duty
is zero and nothing is consumed, and only then are domestic and de minimis considered. The
consumption step uses the same `has_quota` flag the verdict used, so the two can no longer diverge.

The trade off is worth naming, because it changes behaviour rather than only tightening it: a
domestic or de minimis shipment that would overshoot a quota cap is now held instead of clearing at
zero duty. That is the stricter reading of a quota, and it is what the review asked for: quota is a
quantity ceiling, and a zero duty rate does not create room. A registry that prefers the duty free
paths to bypass quota entirely should set `quota_consumed` to zero for those verdicts instead, and
the tests in `test_quota_enforcement.py` show exactly where that decision lives.

### Toolchain note (reproducing these tests)

`genlayer-test 0.29.2` tries to download `genvm-universal.tar.xz` from the newest genvm release.
That asset stopped shipping with `v0.3.0-rc0`, so direct-mode tests abort with `HTTP 404: Not Found`
before any contract code runs. Pre-seed the cache with the last release that ships it:

```bash
mkdir -p ~/.cache/gltest-direct
curl -L -o ~/.cache/gltest-direct/genvm-universal-v0.2.16.tar.xz \
  https://github.com/genlayerlabs/genvm/releases/download/v0.2.16/genvm-universal.tar.xz
```

`glsim` also needs the simulation extras: `pip install "genlayer-test[sim]==0.29.2"`.

`glsim` is version sensitive. A five validator local deploy of this contract reached `FINALIZED` with
execution `SUCCESS` and five `agree` votes against the SDK pinned in the header. When `glsim`
resolves a newer genvm runner instead, it rejects the class with `class is not marked for usage
within storage, please, annotate it with @allow_storage` and the deploy lands as `ERROR`. That is a
runner requirement, not a contract defect: the same source executed successfully on Studionet and
every write in the evidence table below returned `SUCCESS`. If you hit it locally, pin the runner to
the version named in the header.

Also: the header pins `py-genlayer:1jb45aa8...` (the runner present in that artifact). The linter
reports a newer runner (`1zr6nqk597d97kg0dyxg0shhrykx5v02zjgnyrajapy4wlqvfvwh`); if you deploy from
Studio, use the header Studio's own examples use and re-run the tests.

## How this differs from nearby work

* **Price and oracle contracts** fetch a page and squeeze a number out of it, so their hardest
  problem is source agreement and freshness. TariffGate fetches nothing. Its inputs are declared
  attributes and integers, and its hardest problem is deciding which published rate applies.
* **Escrow and dispute contracts** settle money between two parties and treat the amount as given.
  TariffGate never moves funds; it produces the amount and the reason, for something else to act
  on.
* **Classification demos** ask a model for a label and store it. Here the label space is produced
  by code, the model may only choose inside it, and the label is not the thing validators agree on.

As of the census run for this submission, searching GitHub for `genlayer customs tariff`,
`genlayer HS code` and adjacent phrases returned no repository at all, while the neighbouring
categories (escrow, invoices, refunds, licenses, deadlines) each returned several. A search is not
proof of absence, but the space was clearly empty enough to be worth building in. The search
records are in the submission notes, not in this repository.

## Deploying in GenLayer Studio

1. Open <https://studio.genlayer.com>, Contracts tab, create a file `tariff_gate.py` and paste
   `contracts/tariff_gate.py` **including the first comment line**.
2. Deploy with no constructor arguments.
3. Write calls, in this order, using `fixtures/shipments.json`:
   * `shp-coffee` reaches the `CODE` band with no model involved, and stores duty `3187`.
   * `shp-tee` reaches the `MODEL` band, and stores duty `2640` whichever of the two headings the
     model picks.
   * `shp-battery` reaches the `MODEL` band, stores the ad valorem duty plus the specific duty, and
     consumes 20000 units of the `8507.60` quota.
   * `shp-coffee-odd` has attributes with no heading at all, stores `REVIEW`, and calls no model.
4. Read `get_shipment` for each id, plus `get_quota("8507.60")`, and try
   `explain_narrowing("ELECTRONIC", "POWER")` to see the deterministic layer on its own.

## Honest limitations

* The schedule is a small illustrative table with twelve headings. It is the policy of this
  contract, not a customs opinion, not legal advice and not a statement about any real trade
  agreement. A production deployment replaces the table and keeps the machinery.
* There are no exchange rates anywhere. Amounts are in minor units of a declared currency and the
  duty is computed in that same currency. Currency conversion is a live market quantity, and the
  contract refuses to become a second rate source.
* Origin is a declared code, not a verified certificate. Proving origin is a different primitive
  with a different set of problems.
* Quota is local to this contract. It tracks what was declared here, not what other systems or
  other chains consider consumed.
* Because validators agree on the consequence, two headings with identical rates are
  interchangeable in this design. The stored heading is the one the network accepted, and a
  consumer that needs the label itself pinned should tighten the equivalence rule.
* A declared attribute pair is coarse. Two products in the same family and function can be
  genuinely different goods, and the candidate list exists precisely because the code cannot tell
  them apart.

## License

MIT.
