"""
CSV parsing.

Returns only credit rows (inflows). The rest of the pipeline never sees
debits, so we filter at the boundary rather than spreading "if type ==
credit" checks across classification and anomaly detectors.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, TextIO


@dataclass(frozen=True)
class InflowRow:
    """One credit row, post-parse.

    Frozen so downstream code cannot mutate evidence by accident.
    `raw_index` is the 1-based position of the row in the source CSV
    (excluding the header). It is included in evidence so a reviewer can
    map back to the original line.
    """
    raw_index: int
    date: date
    description: str
    amount: float
    counterparty_raw: str


# Date formats the bank export might use. Tried in order.
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d")


def _parse_date(s: str) -> date:
    s = s.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date format: {s!r}")


def _parse_amount(s: str) -> float:
    # Tolerate thousands separators and stray whitespace.
    return float(s.replace(",", "").strip())


_REQUIRED_COLUMNS = {"date", "description", "amount", "counterparty_raw", "type"}


def parse_statement(stream: TextIO) -> list[InflowRow]:
    """Parse a CSV stream into credit rows.

    Raises ValueError if required columns are missing. Rows with malformed
    date or amount are skipped silently because a single bad row should not
    blow up the analysis; counts are not reported because the brief does not
    ask for parser-level diagnostics.
    """
    reader = csv.DictReader(stream)
    if reader.fieldnames is None:
        raise ValueError("empty CSV")
    headers = {h.strip().lower() for h in reader.fieldnames}
    missing = _REQUIRED_COLUMNS - headers
    if missing:
        raise ValueError(f"missing required columns: {sorted(missing)}")

    rows: list[InflowRow] = []
    for i, row in enumerate(reader, start=1):
        # Normalise header lookups so case/whitespace differences do not break parsing.
        row = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
        if row.get("type", "").strip().lower() != "credit":
            continue
        try:
            amount = _parse_amount(row["amount"])
            if amount <= 0:
                continue
            parsed_date = _parse_date(row["date"])
        except ValueError:
            continue
        rows.append(
            InflowRow(
                raw_index=i,
                date=parsed_date,
                description=row.get("description", "").strip(),
                amount=amount,
                counterparty_raw=row.get("counterparty_raw", "").strip(),
            )
        )
    return rows


def total_inflow(rows: Iterable[InflowRow]) -> float:
    return sum(r.amount for r in rows)
