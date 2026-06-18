# Revenue-quality scoring service

A FastAPI service that ingests a bank-statement CSV (credits only) and returns a
JSON revenue-quality report: inflow breakdown by counterparty type, anomaly
evidence, a 0..100 score with a per-signal deduction breakdown, and a credit
recommendation.

The pipeline is built as small, individually testable pure functions, with the
endpoint as a thin orchestrator. All tunable thresholds and weights are
constants in `app/config.py`, each with a justification comment.

## Dataset

The bank-statement CSV is not committed to this repository because it contains
borrower financial data. To run the service and the end-to-end test, create a
`data/` folder in the project root and place the provided
`variant_D_dataset_hawk_tech.csv` inside it:

    data/variant_D_dataset_hawk_tech.csv

## Run

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Tests
.venv/bin/python -m pytest tests/ -v

# Service
.venv/bin/uvicorn app.main:app --reload

# Call
curl -s -X POST http://127.0.0.1:8000/analyse \
  -F "file=@data/variant_D_dataset_hawk_tech.csv" \
  -F "borrower_name=Hawk Tech Services LLC" | python3 -m json.tool
```

## Endpoint

`POST /analyse` accepts `multipart/form-data`:

| Field | Type | Description |
|---|---|---|
| `file` | file | CSV with columns `date, description, amount, balance_after, counterparty_raw, type`. Only `type == "credit"` rows are analysed. |
| `borrower_name` | string | The borrower's legal name. Used to derive intercompany-match tokens; not hardcoded. |

### Response shape

```jsonc
{
  "borrower_name": "Hawk Tech Services LLC",
  "inflow_breakdown": {
    "total_inflow": 5750161.13,
    "buckets": {
      "commercial_likely":                     { "total": ..., "percentage": ... },
      "intercompany_or_related_party_likely":  { "total": ..., "percentage": ... },
      "personal_to_business_likely":           { "total": ..., "percentage": ... },
      "unclassified":                          { "total": ..., "percentage": ... }
    }
  },
  "pattern_anomalies": {
    "round_number_bias": {
      "flagged": true,
      "evidence": {
        "rows_on_1k_multiple": 26,
        "tier_breakdown": { "multiple_of_10k": 11, "multiple_of_1k_only": 15 },
        "value_total": 1975000.0,
        "value_share": 0.3435,
        "trigger": 0.15,
        "sample_top_10_by_amount": [ { "raw_index": ..., "date": ..., ... } ]
      }
    },
    "identical_amount_repeats": {
      "flagged": true,
      "evidence": {
        "min_count": 3,
        "distinct_repeating_amounts": 3,
        "value_total": 1975000.0,
        "value_share": 0.3435,
        "trigger": 0.20,
        "groups": [ { "amount": 75000.0, "count": 15, "total": 1125000.0, "sample_dates": [...] } ]
      }
    },
    "end_of_month_spike": {
      "flagged": true,
      "evidence": {
        "window_days": 3,
        "eom_total": ..., "non_eom_total": ...,
        "eom_days": ..., "non_eom_days": ...,
        "eom_daily_rate": ..., "non_eom_daily_rate": ...,
        "ratio_eom_to_baseline": 4.7379,
        "trigger": 2.0,
        "monthly_breakdown": [ { "month": "2025-08", "eom_total": ..., "non_eom_total": ..., "eom_share": ... } ]
      }
    },
    "suspected_intercompany_or_related_party": {
      "flagged": true,
      "evidence": {
        "value_total": ..., "value_share": ...,
        "counterparties": [ { "counterparty_raw": "...", "total": ..., "row_count": ... } ],
        "sample_top_10_by_amount": [ ... ]
      }
    },
    "top_payer_concentration": {
      "flagged": true,
      "evidence": {
        "denominator": "commercial_inflow",
        "commercial_total": 3611601.86,
        "top_payer": "STC IT SUPPLIER",
        "top_payer_total": 724681.77,
        "top_payer_share_of_commercial": 0.2007,
        "top_5_commercial": [
          { "counterparty_raw": "STC IT SUPPLIER",            "total": 724681.77, "share_of_commercial": 0.2007 },
          { "counterparty_raw": "PEAK ADVISORY GROUP",        "total": 629212.62, "share_of_commercial": 0.1742 },
          { "counterparty_raw": "RIYADH BANK IT VENDOR PMT",  "total": 619336.66, "share_of_commercial": 0.1715 },
          { "counterparty_raw": "ALMARAI IT SERVICES",        "total": 565723.34, "share_of_commercial": 0.1566 },
          { "counterparty_raw": "ALMUNAJEM FOODS CO IT DEPT", "total": 542402.63, "share_of_commercial": 0.1502 }
        ]
      }
    }
  },
  "revenue_quality_score": {
    "score": 57,
    "deductions": [
      { "signal": "related_party_share",        "observed": 0.1018, "severity": 0.5091, "weight": 35, "deduction": 17.82 },
      { "signal": "round_number_share",         "observed": 0.0000, "severity": 0.0000, "weight": 15, "deduction":  0.00 },
      { "signal": "end_of_month_ratio",         "observed": 4.7379, "severity": 1.0000, "weight": 15, "deduction": 15.00 },
      { "signal": "identical_repeat_share",     "observed": 0.3435, "severity": 0.4782, "weight": 20, "deduction":  9.56 },
      { "signal": "personal_to_business_share", "observed": 0.0223, "severity": 0.0743, "weight": 10, "deduction":  0.74 },
      { "signal": "top_payer_share",            "observed": 0.2007, "severity": 0.0000, "weight":  5, "deduction":  0.00 }
    ],
    "scoring_inputs": {
      "round_share_after_repeat_dedup": 0.0,
      "repeat_share": 0.3435
    }
  },
  "recommendation": {
    "decision": "verify_with_vat_returns",
    "justification": "Score 57 sits in the verify band (40..74): real commercial flow is present but contamination signals require VAT-return cross-check."
  }
}
```

### Scoring de-duplication (read before debating the round-number deduction)

Identical-amount-repeats and round-number-bias often hit the same rows: an
identical repeat at SAR 50,000 is also on a 1k multiple. Counting both
deductions on the same money would double-penalise the borrower. The scorer
attributes each contested row to exactly one signal, with **repeats taking
precedence** (an identical repeat is the stronger manipulation signal). The
detectors still produce full evidence for both anomalies in
`pattern_anomalies`; only the scoring inputs are de-duplicated.

On this dataset, every round-1k-multiple row is also part of an identical-
repeat group, so the round-number scoring deduction reads as 0.00 while the
repeat deduction carries the captured penalty. The round-number evidence is
still reported in full.

## Heuristics and their limits

Every heuristic flags a specific pattern, has a defensible reason for being
there, and has a known failure mode. A reviewer should understand all three
before trusting any one number.

### Borrower-token intercompany match

**What it flags:** a counterparty whose name shares a significant token with
the borrower's own name (after stripping generic suffixes like `LLC`,
`Tech`, `Services`). Hits like `Hawk Tech FZ Branch`, `HAWK HOLDINGS`,
`HAWK HLD GRP` for a borrower named `Hawk Tech Services LLC`.

**Why:** money moving between related legal entities should never be
booked as third-party revenue. Even a partial token overlap is a strong
prior because most company names are otherwise unique.

**Where it fails:** common-word names. `Sun Tech Solutions` and `Sun Trading
Co` would both reduce to `{sun}` and look related when they are not. The
generous stopword list reduces the false-positive surface, but cannot
eliminate it for borrowers with one-word brand names. False negative: an
intercompany counterparty deliberately renamed to share no token (a related
party trading under an unrelated brand) will not be caught.

### Person resolver (surname-token clustering)

**What it flags:** spelling variants of the same individual collapsing into
one canonical entity. The resolver normalises each candidate to a *set of
surname tokens* (camelCase-split, lowercased, initials and Arabic name
particles dropped, generic non-name words removed). Two candidates merge
when their surname-token sets share at least one element, either exactly or
through SequenceMatcher applied between individual surname tokens (catches
transliteration drift like Mohammad / Mohammed). Whole-string fuzzy
matching is deliberately not used.

**Why:** the brief required collapsing `A AL HARBI PERSONAL`,
`Abdullah AlHarbi`, `ABDULLAH AL HARBI` into one entity. A whole-string
ratio between `A AL HARBI` and `ABDULLAH AL HARBI` is around 0.55 because
the initial vs full first name is a large delta. Surname-token clustering
is the only way to get that collapse without a name dictionary.

**Where it fails:** Western names with no shared surname token would not
merge across spellings. Two unrelated people with the same surname *would*
merge incorrectly (`Sarah Harbi` and `Khalid Harbi` would both reduce to
`{harbi}` after particle stripping and merge). For credit risk this is the
acceptable failure direction because we are flagging "personal" flow, not
identifying individuals.

### Personal-to-business classification gate

**What it flags:** a counterparty that is routed to the personal bucket
only if it has **no business-entity suffix and no vendor marker** AND
either has an explicit `PERSONAL` marker or belongs to a multi-spelling
cluster (component size >= 2).

**Why:** the original implementation was sweeping real corporate customers
(`STC IT SUPPLIER`, `RIYADH BANK IT VENDOR PMT`, `AL FANAR ENTERPRISES`)
into personal because the markers list was short and the order checked
person-likely before business identity. The strict rule fixes both: any
business-marker token wins, and a single lone unmarked name no longer
qualifies as personal (it falls to unclassified).

**Where it fails:** a single payment from an obvious individual who happens
to have no `PERSONAL` marker text on the bank export will land in
unclassified, not personal. False positive: a company whose name contains
no business suffix and which shares a surname token with the owner could
get merged into the owner's personal cluster and pushed to personal. The
stopword list and "size >= 2" gate make this unlikely.

### Commercial classification gate

**What it flags:** a counterparty with a business marker (legal suffix
`LLC`/`Co`/..., sector marker `BANK`/`FOODS`/`SERVICES`/..., or vendor
marker `SUPPLIER`/`VENDOR`/...) AND at least one non-round amount across
its rows.

**Why:** entity identity plus at least one non-1k-multiple amount is
defensible commercial flow (VAT and fees produce non-round residuals).

**Where it fails:** the brief asks for conservatism and we deliver it.
Counterparties with business markers whose every payment is a round
1k multiple are demoted to unclassified, not commercial. On this dataset
that affects four named payers explicitly:

  - `AL FANAR ENTERPRISES` ("enterprises" suffix)
  - `DELTA TECH PARTNERS` ("tech"/"partners" suffix)
  - `VERTEX CONSULTANCY` ("consultancy" suffix)
  - `ZENITH SERVICES` ("services" suffix)

All four pay only clean 1k multiples and would otherwise be the most
suspicious commercial payers on the file: business-shaped name plus a
pattern that real commercial flow rarely produces. Routing them to
unclassified rather than commercial is the brief's stated preference
("Be conservative: do not inflate commercial_likely") and lets the
deduction signals (round, repeat, EOM) carry the suspicion without the
classifier laundering them as clean revenue. The cost is an inflated
unclassified bucket (~25% on this borrower). If review prefers the
looser rule (entity-marker alone is enough, accept round-only as
commercial), the change is one line in `_amounts_look_commercial` in
`app/classify.py`.

False positive in the other direction: a clean, single non-round
payment of SAR 49,999 from a brand-named entity qualifies as commercial
even if every other payment from them is round.

### Round-number bias and its de-duplication with identical-repeats

**What it flags:** the share of inflow value that lands on 1k multiples.
Anomaly trigger at 15% share, severity saturates at 45%.

**Why:** real commercial flow carries VAT and fees and rarely lands
clean. Recalibrated from the original 0.30 / 0.60 trigger/saturation
because the SAR retail/SME space has a high natural round-share, and 0.30
barely fired on the target dataset.

**De-duplication with identical-repeats (important).**
Round-number-bias and identical-amount-repeats often hit the same rows:
an identical repeat at SAR 50,000 is also on a 1k multiple. If both
detectors counted the same money the borrower would be double-penalised.
The scorer therefore attributes each contested row to exactly one of the
two signals, with **repeats taking precedence** (an identical repeat is
the stronger manipulation signal, so the de-dup keeps the heavier
deduction). **Both anomalies are still reported in full inside
`pattern_anomalies`** because reviewers want to see both patterns; only
the scoring inputs are de-duplicated, never the evidence payload.

On the Hawk Tech file specifically, the overlap is total: the
round-number detector and the identical-repeats detector flag the exact
same 26 transactions worth SAR 1,975,000 (value_share 0.3435 each). The
de-dup attributes all 26 rows to repeats, so the scoring breakdown
reads `round_number_share` deduction 0.00 and `identical_repeat_share`
deduction carrying the captured weight. That zero is not the detector
missing the pattern; it is the scorer correctly avoiding the double
count. The `revenue_quality_score.scoring_inputs` block surfaces both
the raw and the de-duplicated shares so a reviewer can confirm this on
the call.

**Where it fails:** subscription-only borrowers (SaaS, recurring fee
businesses) legitimately receive round amounts. The de-dup catches the
common case where round-only is also repeat-only. Genuine round
non-repeat invoicing remains a false positive: a borrower whose
customers all pay clean 10k retainers will look manipulated.

### Identical-amount-repeats

**What it flags:** amounts appearing >= 3 times across the period. Severity
fires when the repeated rows account for >= 20% of inflow value;
saturates at 50%.

**Why:** the same amount three or more times across eight months from
varying counterparties is structural, not coincidental, and is one of
the cleanest synthetic-revenue patterns.

**Where it fails:** legitimate fixed-fee contracts (a managed-services
borrower with three customers each on a SAR 75,000/month plan would
naturally show 24 identical 75,000 rows). The score deduction is
proportional, not binary, so this signal tolerates partial overlap, but a
heavy contract book will look manipulated. False negative: jittered
amounts (SAR 75,123 / 75,217 / 75,089) escape the detector entirely.

### End-of-month spike

**What it flags:** the ratio of inflow rate per day during the last 3
days of each month to the rate during the rest of the month. Trigger 2x,
saturation 4x.

**Why:** synthetic revenue is often dumped at month-end to align with
manufactured reporting cycles.

**Where it fails:** project-billing businesses (consultants, contractors)
genuinely invoice and collect at month-end. Government and large
enterprise payers also batch on cycles. False positive on long-cycle
B2B borrowers. Edge case: when the date span has no non-EOM activity at
all, the detector treats it as maximum concentration (severity = 1)
rather than silently returning ratio=0 (which would mask a true spike).

### Customer concentration

**What it flags:** the top single counterparty's share of total inflow.
Trigger at 40%, saturation at 70%.

**Why:** standard credit-quality signal, not strictly a fabrication
signal. A borrower whose "revenue" is 80% from one payer is a different
underwriting case than a borrower with twenty diverse customers.

**Where it fails:** anchor-tenant businesses (sole-distributor models,
single large government contract) are not committing fraud; they are just
concentrated. The weight is intentionally smallest of the six (5/100).

### Personal-to-business share (scoring signal)

**What it flags:** percentage of inflow classified as personal-to-business
(post-classification). Linear severity from 0 to 30% saturation.

**Why:** the brief's four anomalies are a stated minimum, not a ceiling.
Personal money dressed as commercial revenue is exactly a revenue-quality
signal, and adding it makes the scorer reflect what the classifier already
sees. On a clean borrower this signal contributes nothing.

**Where it fails:** misclassification in the personal bucket directly
inflates this deduction. The strict classifier gate (no business suffix,
no vendor marker, marker OR cluster >= 2) is the defense, but a future
borrower whose owner shares surname tokens with one of their suppliers
could slip in.

### Hard-flag recommendation overrides

**What they do:** the score-to-band mapping has two overrides. If
related-party share is at or above 40%, OR commercial-likely share is
under 30%, the recommendation cannot return `trust_reported_revenue` no
matter how the other signals net out. It caps at `verify_with_vat_returns`
(or `decline` if the score is already below the verify floor).

**Why:** the score is a weighted sum that can be gamed at the edges. A
borrower with 50% related-party share could still net a 75 if every other
signal is clean, but underwriting that "revenue" is structurally unsafe.
The hard flag protects against that.

**Where it fails:** the override is binary on a threshold. A borrower at
39% related-party share gets no override and depends entirely on the score
math. The thresholds are tunable in `config.py`.

## Project structure

```
app/
  config.py          # all tunable constants, single declaration each
  parsing.py         # CSV -> InflowRow, credit rows only
  normalisation.py   # token/person normalisation, borrower tokens, resolver
  classify.py        # 4-bucket classifier with strict personal gate
  anomalies.py       # detectors, each returns evidence + raw value + rows
  scoring.py         # weighted-deduction scorer + recommendation
  main.py            # FastAPI orchestrator
tests/
  test_normalisation.py
  test_classify.py
  test_anomalies.py
  test_scoring.py
  test_endpoint.py
data/
  variant_D_dataset_hawk_tech.csv
```
