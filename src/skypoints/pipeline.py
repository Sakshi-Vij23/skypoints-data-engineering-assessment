from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


COUNTRY_ALIASES = {
    "AU": "AU",
    "AUS": "AU",
    "AUSTRALIA": "AU",
    "CA": "CA",
    "CAN": "CA",
    "CANADA": "CA",
    "IN": "IN",
    "IND": "IN",
    "INDIA": "IN",
    "PH": "PH",
    "PHIL": "PH",
    "PHL": "PH",
    "PHILIPPINES": "PH",
    "US": "US",
    "USA": "US",
    "UNITED STATES": "US",
}
COUNTRY_TARGETS = {"AU", "CA", "IN", "PH", "US"}

MEMBER_FIELDS = (
    "member_id",
    "source_member_id",
    "member_name",
    "enrollment_date",
    "flight_date",
    "tier_code",
    "agent_name",
    "state",
    "country_code",
    "postal_code",
    "dob",
    "is_active",
    "member_type",
    "age",
    "stale_member",
    "source_file",
    "source_row_number",
    "source_snapshot_date",
    "ingested_at",
    "validation_errors",
)

REDEMPTION_FIELDS = (
    "member_id",
    "feed_date",
    "txn_id",
    "txn_date",
    "partner",
    "miles_redeemed",
    "status",
    "source_file",
    "source_row_number",
    "validation_errors",
)


def _key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())


def _blank(value: Any) -> bool:
    return value is None or str(value).strip().upper() in {"", "NULL", "N/A", "NA"}


def parse_date(value: Any) -> date | None:
    """Parse assessment dates, US numeric dates, and Excel serial date values."""
    if _blank(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        numeric = int(value)
        # Contemporary Excel date serials are small; larger numeric cells in
        # these workbooks use unpadded MMDDYYYY values (for example 1052022).
        if 1 <= numeric <= 100_000:
            return (datetime(1899, 12, 30) + timedelta(days=numeric)).date()
        value = str(numeric)

    text = str(value).strip()
    if re.fullmatch(r"\d{8}", text) and text.startswith(("19", "20")):
        return datetime.strptime(text, "%Y%m%d").date()
    if re.fullmatch(r"\d{6,8}", text):
        return datetime.strptime(text.zfill(8), "%m%d%Y").date()
    for pattern in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y"):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            pass
    raise ValueError(f"unrecognized or invalid date: {text!r}")


def normalize_country(value: Any) -> str | None:
    if _blank(value):
        return None
    country = str(value).strip().upper()
    if country in COUNTRY_ALIASES:
        return COUNTRY_ALIASES[country]
    return country if re.fullmatch(r"[A-Z]{2}", country) else None


def _snapshot_date(path: Path, fallback: date) -> date:
    match = re.search(r"(?<!\d)(20\d{6})(?!\d)", path.stem)
    if match is None:
        return fallback
    try:
        return datetime.strptime(match.group(1), "%Y%m%d").date()
    except ValueError as exc:
        raise ValueError(f"{path.name}: invalid YYYYMMDD snapshot date in filename") from exc


def _read_pipe_file(path: Path) -> list[tuple[int, dict[str, Any]]]:
    records: list[tuple[int, dict[str, Any]]] = []
    headers: list[str] | None = None
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.strip().strip("|").split("|")
        kind = parts[0].strip().upper()
        if kind == "H":
            headers = parts[1:]
            continue
        if kind != "D":
            raise ValueError(f"{path.name}:{line_number}: expected H or D record")
        if headers is None:
            raise ValueError(f"{path.name}:{line_number}: detail record precedes header")
        values = parts[1:]
        if len(values) != len(headers):
            raise ValueError(
                f"{path.name}:{line_number}: got {len(values)} values for {len(headers)} headers"
            )
        records.append((line_number, dict(zip(headers, values))))
    if headers is None:
        raise ValueError(f"{path.name}: missing H header record")
    return records


def _read_tabular_file(path: Path) -> list[tuple[int, dict[str, Any]]]:
    if path.suffix.lower() == ".xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise ImportError("Install dependencies with: python -m pip install -r requirements.txt") from exc

        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            worksheet = workbook.active
            rows = worksheet.iter_rows(values_only=True)
            headers = next(rows, None)
            if not headers:
                raise ValueError(f"{path.name}: worksheet is empty")
            return [
                (row_number, dict(zip(headers, row)))
                for row_number, row in enumerate(rows, 2)
                if any(value is not None for value in row)
            ]
        finally:
            workbook.close()

    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            raise ValueError(f"{path.name}: CSV header is missing")
        return [(row_number, dict(row)) for row_number, row in enumerate(reader, 2)]


def read_member_source(path: Path, snapshot_date: date) -> list[dict[str, Any]]:
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Member source does not exist: {path}")

    if path.suffix.lower() in {".psv", ".pipe", ".txt", ".dat"}:
        source_rows = _read_pipe_file(path)
    elif path.suffix.lower() in {".xlsx", ".csv"}:
        if path.suffix.lower() == ".csv":
            first_line = path.read_text(encoding="utf-8-sig").splitlines()[:1]
            source_rows = _read_pipe_file(path) if first_line and first_line[0].lstrip().startswith("|H|") else _read_tabular_file(path)
        else:
            source_rows = _read_tabular_file(path)
    else:
        raise ValueError(f"Unsupported member input type: {path.suffix}")

    country_stem = re.sub(r"[_-]?20\d{6}$", "", path.stem)
    fallback_country = normalize_country(country_stem)
    source_snapshot_date = _snapshot_date(path, snapshot_date)
    now = datetime.now(timezone.utc).isoformat()
    records: list[dict[str, Any]] = []
    for row_number, raw in source_rows:
        values = {_key(name): value for name, value in raw.items()}

        def find(*aliases: str) -> Any:
            return next((values[alias] for alias in aliases if alias in values), None)

        errors: list[str] = []

        def get_date(field: str, *aliases: str) -> date | None:
            value = find(*aliases)
            try:
                return parse_date(value)
            except ValueError as exc:
                errors.append(f"{field}_invalid:{exc}")
                return None

        raw_country = find("country", "countrycode", "county")
        country_code = normalize_country(raw_country) if not _blank(raw_country) else fallback_country
        explicit_member_id = find("memberid", "memid")
        local_id = find("uniqueid", "id")
        records.append(
            {
                "member_id": None if _blank(explicit_member_id) else str(explicit_member_id).strip(),
                "source_member_id": None if _blank(local_id) else str(local_id).strip(),
                "member_name": None if _blank(find("membername", "name")) else str(find("membername", "name")).strip(),
                "enrollment_date": get_date("enrollment_date", "enrollmentdate", "dateofenrollment", "enrollmentdt", "enrolldate", "enrolldt"),
                "flight_date": get_date("flight_date", "lastflightdate", "flightdate", "dateofflight", "flightdt", "lastflightdt"),
                "tier_code": None if _blank(find("tiercode", "tier", "tiertype")) else str(find("tiercode", "tier", "tiertype")).strip(),
                "agent_name": None if _blank(find("agentname",)) else str(find("agentname")).strip(),
                "state": None if _blank(find("state",)) else str(find("state")).strip(),
                "country_code": country_code,
                "postal_code": None if _blank(find("postcode", "postalcode", "zipcode")) else str(find("postcode", "postalcode", "zipcode")).strip(),
                "dob": get_date("dob", "dob", "dateofbirth"),
                "is_active": None if _blank(find("isactive", "activemember", "flag")) else str(find("isactive", "activemember", "flag")).strip(),
                "member_type": None if _blank(find("individualorcorporate", "membertype")) else str(find("individualorcorporate", "membertype")).strip(),
                "source_file": path.name,
                "source_row_number": row_number,
                "source_snapshot_date": source_snapshot_date,
                "ingested_at": now,
                "normalization_errors": errors,
                "raw_record": raw,
            }
        )
    return records


def _age(dob: date | None, as_of_date: date) -> int | None:
    if dob is None:
        return None
    return as_of_date.year - dob.year - ((as_of_date.month, as_of_date.day) < (dob.month, dob.day))


def _validate_member(record: dict[str, Any], as_of_date: date) -> list[str]:
    errors = list(record["normalization_errors"])
    for field in ("member_name", "member_id", "enrollment_date"):
        if record[field] is None:
            errors.append(f"{field}_required")
    if record["member_id"] is not None and len(record["member_id"]) > 18:
        errors.append("member_id_exceeds_18_characters")
    if record["member_name"] is not None and len(record["member_name"]) > 255:
        errors.append("member_name_exceeds_255_characters")
    if record["tier_code"] is not None and len(record["tier_code"]) > 5:
        errors.append("tier_code_exceeds_5_characters")
    if record["agent_name"] is not None and len(record["agent_name"]) > 255:
        errors.append("agent_name_exceeds_255_characters")
    if record["state"] is not None and len(record["state"]) > 5:
        errors.append("state_exceeds_5_characters")
    if record["postal_code"] is not None and not re.fullmatch(r"\d{1,5}", record["postal_code"]):
        errors.append("postal_code_must_be_1_to_5_digits")
    if record["is_active"] is not None and len(record["is_active"]) > 1:
        errors.append("active_flag_exceeds_1_character")
    if record["country_code"] is None:
        errors.append("country_code_required_or_invalid")
    elif record["country_code"] not in COUNTRY_TARGETS:
        errors.append("country_target_not_configured")
    if record["dob"] is not None and record["dob"] > as_of_date:
        errors.append("dob_is_in_the_future")
    if record["enrollment_date"] is not None and record["enrollment_date"] > as_of_date:
        errors.append("enrollment_date_is_in_the_future")
    if record["flight_date"] is not None and record["flight_date"] > as_of_date:
        errors.append("flight_date_is_in_the_future")
    return errors


def process_members(
    records: Iterable[dict[str, Any]], as_of_date: date
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    staged: list[dict[str, Any]] = []
    valid_by_id: dict[str, list[dict[str, Any]]] = {}
    rejected: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []

    for source in records:
        record = dict(source)
        record["age"] = _age(record["dob"], as_of_date)
        record["stale_member"] = (
            None if record["flight_date"] is None
            else (as_of_date - record["flight_date"]).days > 90
        )
        record["validation_errors"] = _validate_member(record, as_of_date)
        staged.append(record)
        if record["validation_errors"]:
            rejected.append(record)
        else:
            valid_by_id.setdefault(record["member_id"], []).append(record)

    current: list[dict[str, Any]] = []
    for member_id, versions in valid_by_id.items():
        newest_date = max(record["source_snapshot_date"] for record in versions)
        newest_versions = [
            record for record in versions if record["source_snapshot_date"] == newest_date
        ]
        if len({record["country_code"] for record in newest_versions}) > 1:
            for record in newest_versions:
                record["validation_errors"] = ["ambiguous_country_for_same_snapshot"]
                rejected.append(record)
            continue
        winner = max(
            newest_versions,
            key=lambda record: (
                record["ingested_at"],
                record["source_file"],
                record["source_row_number"],
            ),
        )
        current.append(winner)
        superseded.extend(
            record for record in versions if record is not winner
        )
    return staged, current, rejected, superseded


def _load_json_documents(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8-sig")
    try:
        document = json.loads(text)
        documents = document if isinstance(document, list) else [document]
    except json.JSONDecodeError:
        documents = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if line.strip():
                try:
                    documents.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path.name}:{line_number}: invalid JSON: {exc.msg}") from exc
    if not documents or any(not isinstance(document, dict) for document in documents):
        raise ValueError(f"{path.name}: expected a JSON object or a list of JSON objects")
    return documents


def flatten_redemptions(paths: Iterable[Path]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    flattened: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen_transactions: dict[str, dict[str, Any]] = {}

    for path in paths:
        path = path.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Redemption source does not exist: {path}")
        for doc_number, document in enumerate(_load_json_documents(path), 1):
            member_id = None if _blank(document.get("member_id")) else str(document["member_id"]).strip()
            try:
                feed_date = parse_date(document.get("feed_date"))
            except ValueError:
                feed_date = None
            transactions = document.get("redemptions")
            if not isinstance(transactions, list):
                rejected.append(
                    {
                        "member_id": member_id,
                        "feed_date": feed_date,
                        "txn_id": None,
                        "txn_date": None,
                        "partner": None,
                        "miles_redeemed": None,
                        "status": None,
                        "source_file": path.name,
                        "source_row_number": doc_number,
                        "validation_errors": ["redemptions_must_be_an_array"],
                    }
                )
                continue
            for txn_number, transaction in enumerate(transactions, 1):
                errors: list[str] = []
                if not isinstance(transaction, dict):
                    errors.append("transaction_must_be_an_object")
                    transaction = {}
                txn_id = None if _blank(transaction.get("txn_id")) else str(transaction["txn_id"]).strip()
                try:
                    txn_date = parse_date(transaction.get("txn_date"))
                except ValueError:
                    txn_date = None
                    errors.append("txn_date_invalid")
                if member_id is None:
                    errors.append("member_id_required")
                if feed_date is None:
                    errors.append("feed_date_required_or_invalid")
                if txn_id is None:
                    errors.append("txn_id_required")
                if txn_date is None:
                    errors.append("txn_date_required_or_invalid")
                partner = None if _blank(transaction.get("partner")) else str(transaction["partner"]).strip()
                if partner is None:
                    errors.append("partner_required")
                status = None if _blank(transaction.get("status")) else str(transaction["status"]).strip()
                if status is None:
                    errors.append("status_required")
                miles_value = transaction.get("miles_redeemed")
                try:
                    miles = int(miles_value)
                    if isinstance(miles_value, bool) or str(miles) != str(miles_value).strip():
                        raise ValueError
                    if miles < 0:
                        raise ValueError
                except (TypeError, ValueError):
                    miles = None
                    errors.append("miles_redeemed_must_be_a_nonnegative_integer")

                row = {
                    "member_id": member_id,
                    "feed_date": feed_date,
                    "txn_id": txn_id,
                    "txn_date": txn_date,
                    "partner": partner,
                    "miles_redeemed": miles,
                    "status": status,
                    "source_file": path.name,
                    "source_row_number": f"{doc_number}:{txn_number}",
                    "validation_errors": errors,
                }
                if not errors and txn_id in seen_transactions:
                    prior = seen_transactions[txn_id]
                    if any(prior[field] != row[field] for field in ("member_id", "txn_date", "partner", "miles_redeemed", "status")):
                        row["validation_errors"] = ["conflicting_duplicate_txn_id"]
                    else:
                        row["validation_errors"] = ["duplicate_txn_id"]
                if row["validation_errors"]:
                    rejected.append(row)
                else:
                    seen_transactions[txn_id] = row
                    flattened.append(row)
    return flattened, rejected


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: tuple[str, ...]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            output = {}
            for field in fieldnames:
                value = row.get(field)
                if isinstance(value, (date, datetime)):
                    value = value.isoformat()
                elif isinstance(value, list):
                    value = json.dumps(value, ensure_ascii=False)
                output[field] = value
            writer.writerow(output)


def _write_raw_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            payload = {key: value for key, value in row.items() if key != "validation_errors"}
            stream.write(json.dumps(payload, default=str, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Normalize and validate SkyPoints assessment feeds.")
    parser.add_argument("--members", nargs="+", required=True, type=Path, help="XLSX, CSV, or H/D pipe-delimited member feeds")
    parser.add_argument("--redemptions", nargs="*", default=[], type=Path, help="JSON or JSONL redemption feed(s)")
    parser.add_argument("--as-of-date", required=True, type=date.fromisoformat, help="ISO date used for age and staleness calculations")
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    args = parser.parse_args(argv)

    try:
        sources = [
            record
            for member_path in args.members
            for record in read_member_source(member_path, args.as_of_date)
        ]
        staged, current, member_rejects, superseded = process_members(sources, args.as_of_date)
        redemptions, redemption_rejects = flatten_redemptions(args.redemptions)
        args.output.mkdir(parents=True, exist_ok=True)
        write_csv(args.output / "members_stage.csv", staged, MEMBER_FIELDS)
        write_csv(args.output / "members_current.csv", current, MEMBER_FIELDS)
        write_csv(args.output / "members_rejected.csv", member_rejects, MEMBER_FIELDS)
        write_csv(args.output / "members_superseded.csv", superseded, MEMBER_FIELDS)
        write_csv(args.output / "redemptions_flat.csv", redemptions, REDEMPTION_FIELDS)
        write_csv(args.output / "redemptions_rejected.csv", redemption_rejects, REDEMPTION_FIELDS)
        _write_raw_jsonl(args.output / "members_raw.ndjson", sources)
    except (OSError, ValueError, ImportError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(
        "Completed: "
        f"member_stage={len(staged)}, current={len(current)}, "
        f"member_rejected={len(member_rejects)}, superseded={len(superseded)}, "
        f"redemptions={len(redemptions)}, redemption_rejected={len(redemption_rejects)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
