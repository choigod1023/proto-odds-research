"""Sync completed football-data.co.uk matches once per supervisor cycle."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import math
from pathlib import Path

import requests

from runtime_db import RuntimeDatabase, database_enabled


BASE = "https://www.football-data.co.uk/mmz4281"
CODES = ("E0", "E1", "SP1", "I1", "D1", "F1", "N1")
OUT = Path(__file__).resolve().parents[1] / "data" / "raw" / "football_data"
ODDS = ("AvgH", "AvgD", "AvgA", "AvgCH", "AvgCD", "AvgCA", "B365H", "B365D", "B365A")
FIELDS = ("league", "date", "home", "away", "FTHG", "FTAG", "FTR", *ODDS, "observed_at")


def seasons(today: date) -> tuple[str, str]:
    start = today.year if today.month >= 7 else today.year - 1
    return (f"{start % 100:02d}{(start + 1) % 100:02d}",
            f"{(start - 1) % 100:02d}{start % 100:02d}")


def _odd(value: str | None) -> float | None:
    try:
        number = float(value or "")
    except ValueError:
        return None
    return number if math.isfinite(number) and number > 1 else None


def parse_csv(text: str, code: str, observed_at: str) -> list[dict]:
    reader = csv.DictReader(StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    required = {"Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "FTR"}
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("missing result columns")
    rows = []
    for raw in reader:
        home = (raw["HomeTeam"] or "").strip()
        away = (raw["AwayTeam"] or "").strip()
        if not home or not away or (raw.get("Div") or code).strip() != code:
            continue
        day = (raw["Date"] or "").strip()
        try:
            fmt = "%d/%m/%y" if len(day.split("/")[-1]) == 2 else "%d/%m/%Y"
            day = datetime.strptime(day, fmt).date().isoformat()
            hg, ag = int(raw["FTHG"]), int(raw["FTAG"])
        except (TypeError, ValueError):
            continue
        result = "H" if hg > ag else "A" if hg < ag else "D"
        if min(hg, ag) < 0 or (raw["FTR"] or "").strip() != result:
            continue
        rows.append({
            "league": code, "date": day, "home": home, "away": away,
            "FTHG": hg, "FTAG": ag, "FTR": result,
            **{key: _odd(raw.get(key)) for key in ODDS},
            "observed_at": observed_at,
        })
    return rows


def _key(row: dict) -> tuple:
    return row["league"], row["date"], row["home"], row["away"]


def save_matches(db: RuntimeDatabase | None, season: str, code: str, rows: list[dict]) -> None:
    """Merge a single league-season so partial responses cannot erase other games."""
    if not rows:
        return
    name = f"football_data_{season}_{code}"
    path = OUT / f"{season}_{code}.csv"
    matches = {}
    if db is not None:
        meta = db.dataset_metadata(name)
        if meta:
            matches = {_key(row): row for row in db.iter_dataset(name)}
    elif path.exists():
        with path.open(encoding="utf-8", newline="") as handle:
            matches = {_key(row): row for row in csv.DictReader(handle)}

    for row in rows:
        key = _key(row)
        # A temporarily missing price should not wipe a previous observation.
        previous = matches.get(key, {})
        matches[key] = {field: value if value is not None else previous.get(field)
                        for field, value in row.items()}

    if db is not None:
        db.replace_dataset_rows(name, matches.values(), FIELDS,
                                expected_revisions={name: meta["revision"] if meta else None})
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".csv.tmp")
        with temp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(matches.values())
        temp.replace(path)


def main() -> int:
    db = RuntimeDatabase() if database_enabled() else None
    today = datetime.now(timezone(timedelta(hours=9))).date()
    with requests.Session() as session:
        for season in seasons(today):
            for code in CODES:
                url = f"{BASE}/{season}/{code}.csv"
                try:
                    response = session.get(url, timeout=8)
                    response.raise_for_status()
                    try:
                        text = response.content.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        text = response.content.decode("cp1252")
                    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
                    rows = parse_csv(text, code, stamp)
                except (requests.RequestException, csv.Error, ValueError) as exc:
                    print(f"[football-data] {season}/{code} 수집 실패: {type(exc).__name__}", flush=True)
                    continue
                save_matches(db, season, code, rows)
                print(f"[football-data] {season}/{code} 결과 {len(rows)}건", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
