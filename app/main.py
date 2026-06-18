"""
FastAPI app.

This is the only module that touches HTTP. It orchestrates the pure pipeline
stages and assembles the response. All thresholds and weights live in
config.py; all logic lives in the other app modules.
"""

from __future__ import annotations

import io
from dataclasses import asdict

from fastapi import FastAPI, File, Form, HTTPException, UploadFile

from app.anomalies import (
    detect_customer_concentration,
    detect_end_of_month_spike,
    detect_identical_amount_repeats,
    detect_intercompany,
    detect_round_number_bias,
)
from app.classify import BUCKET_COMMERCIAL, classify_inflow
from app.normalisation import borrower_tokens
from app.parsing import parse_statement, total_inflow
from app.scoring import recommend, score_revenue_quality

app = FastAPI(title="Revenue-quality scoring service")


def analyse_csv_bytes(raw: bytes, borrower_name: str) -> dict:
    """Pure orchestration so tests can call this without TestClient overhead."""
    text = raw.decode("utf-8-sig", errors="replace")
    rows = parse_statement(io.StringIO(text))
    if not rows:
        raise ValueError("CSV produced zero credit rows")

    btoks = borrower_tokens(borrower_name)
    classification = classify_inflow(rows, btoks)
    total = total_inflow(rows)

    commercial_total = classification.breakdown["buckets"][BUCKET_COMMERCIAL]["total"]
    round_anom = detect_round_number_bias(rows, total)
    repeat_anom = detect_identical_amount_repeats(rows, total)
    eom_anom = detect_end_of_month_spike(rows)
    related_anom = detect_intercompany(classification.classified, total)
    conc_anom = detect_customer_concentration(classification.classified, commercial_total)

    score_result = score_revenue_quality(
        anomalies=[round_anom, repeat_anom, eom_anom, related_anom, conc_anom],
        breakdown=classification.breakdown,
        total_inflow=total,
    )
    rec = recommend(
        score=score_result.score,
        related_party_share=related_anom.value,
        breakdown=classification.breakdown,
    )

    # Strip the rows out of the anomaly evidence payload: rows are an internal
    # handle for the scorer, not part of the public response shape.
    pattern_anomalies = {
        round_anom.name: {"flagged": round_anom.flagged, "evidence": round_anom.evidence},
        repeat_anom.name: {"flagged": repeat_anom.flagged, "evidence": repeat_anom.evidence},
        eom_anom.name: {"flagged": eom_anom.flagged, "evidence": eom_anom.evidence},
        related_anom.name: {"flagged": related_anom.flagged, "evidence": related_anom.evidence},
        # Concentration is not in the required-four list but is informative
        # for reviewers and feeds the score, so we include it.
        conc_anom.name: {"flagged": conc_anom.flagged, "evidence": conc_anom.evidence},
    }

    return {
        "borrower_name": borrower_name,
        "inflow_breakdown": classification.breakdown,
        "pattern_anomalies": pattern_anomalies,
        "revenue_quality_score": {
            "score": score_result.score,
            "deductions": [asdict(d) for d in score_result.deductions],
            "scoring_inputs": {
                "round_share_after_repeat_dedup": score_result.adjusted_round_share,
                "repeat_share": score_result.adjusted_repeat_share,
            },
        },
        "recommendation": {
            "decision": rec.decision,
            "justification": rec.justification,
        },
    }


@app.post("/analyse")
async def analyse(
    file: UploadFile = File(...),
    borrower_name: str = Form(...),
):
    raw = await file.read()
    try:
        return analyse_csv_bytes(raw, borrower_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
