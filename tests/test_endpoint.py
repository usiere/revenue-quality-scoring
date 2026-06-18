"""End-to-end test against the real CSV.

Skipped if the dataset file is not present in data/. The brief asserts that
the score must land in a sensible mid-low band and the recommendation must
be verify_with_vat_returns.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

CSV_PATH = Path(__file__).resolve().parents[1] / "data" / "variant_D_dataset_hawk_tech.csv"

pytestmark = pytest.mark.skipif(
    not CSV_PATH.exists(),
    reason="real CSV not present at data/variant_D_dataset_hawk_tech.csv",
)


def test_real_csv_end_to_end():
    client = TestClient(app)
    with CSV_PATH.open("rb") as f:
        resp = client.post(
            "/analyse",
            files={"file": ("variant_D.csv", f, "text/csv")},
            data={"borrower_name": "Hawk Tech Services LLC"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    score = body["revenue_quality_score"]["score"]
    decision = body["recommendation"]["decision"]
    # Expected mid-low band per the brief.
    assert 30 <= score <= 65, f"unexpected score {score}"
    assert decision == "verify_with_vat_returns", f"unexpected decision {decision}"
