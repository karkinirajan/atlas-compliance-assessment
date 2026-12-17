"""Static configuration: authoritative sources, jurisdictions and paths.

Every value here is configuration, not wage data. Wage amounts only ever enter the
system through a fetched snapshot, a proposal and a human approval.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VAR_DIR = Path(os.environ.get("ATLAS_VAR_DIR", ROOT / "var"))
DB_PATH = Path(os.environ.get("ATLAS_DB_PATH", VAR_DIR / "atlas.db"))
SNAPSHOT_DIR = VAR_DIR / "snapshots"
FIXTURE_DIR = ROOT / "data" / "snapshots"
EMPLOYEE_CSV = ROOT / "data" / "source" / "employees.csv"
OUTPUT_DIR = ROOT / "outputs"

CURRENCY = "AST"
UNIT = "hour"

# Jurisdiction codes used throughout the system.
FED = "AS-FED"  # Federation of Asteria (federal)
BW = "AS-BW"  # State of Bellwether

JURISDICTION_NAMES = {FED: "Federation of Asteria", BW: "State of Bellwether"}

# Values of the employee file's work_state column, mapped to the jurisdictions whose
# minimum wage can apply. "Federal Territory" has no state source, so only federal applies.
WORK_STATE_TO_JURISDICTIONS: dict[str, tuple[str, ...]] = {
    "Federal Territory": (FED,),
    "Bellwether": (FED, BW),
}

STALE_AFTER_HOURS = int(os.environ.get("ATLAS_STALE_AFTER_HOURS", "26"))
FETCH_TIMEOUT_S = float(os.environ.get("ATLAS_FETCH_TIMEOUT_S", "20"))
FETCH_RETRIES = int(os.environ.get("ATLAS_FETCH_RETRIES", "3"))


@dataclass(frozen=True)
class Source:
    """A publication channel and the single jurisdiction it is authoritative for."""

    source_id: str
    name: str
    url: str
    host: str
    jurisdiction: str


SOURCES: dict[str, Source] = {
    "afwa": Source(
        source_id="afwa",
        name="Asterian Federal Wage Authority",
        url="https://asterian-federal-wage-site.vercel.app/",
        host="asterian-federal-wage-site.vercel.app",
        jurisdiction=FED,
    ),
    "bdl": Source(
        source_id="bdl",
        name="Bellwether Department of Labor",
        url="https://bellwether-state-wage-site.vercel.app/",
        host="bellwether-state-wage-site.vercel.app",
        jurisdiction=BW,
    ),
}
