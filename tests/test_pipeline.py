import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from openpyxl import Workbook

from skypoints.pipeline import (
    flatten_redemptions,
    parse_date,
    process_members,
    read_member_source,
)


class DateParsingTests(unittest.TestCase):
    def test_parses_feed_and_excel_date_formats(self):
        self.assertEqual(parse_date("20101012"), date(2010, 10, 12))
        self.assertEqual(parse_date("03051985"), date(1985, 3, 5))
        self.assertEqual(parse_date(44692), date(2022, 5, 11))
        self.assertEqual(parse_date(1052022), date(2022, 1, 5))
        self.assertEqual(parse_date("6152022"), date(2022, 6, 15))

    def test_rejects_impossible_dates(self):
        with self.assertRaises(ValueError):
            parse_date("2021-13-13")


class MemberPipelineTests(unittest.TestCase):
    def test_pipe_records_are_derived_and_country_move_uses_newer_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            au = root / "AU_20240114.psv"
            us = root / "US_20240115.psv"
            header = "|H|Member_Name|Member_Id|Enrollment_Date|Last_Flight_Date|Tier_Code|Agent_Name|State|Country|DOB|Is_Active\n"
            au.write_text(header + "|D|Alex|90001|20200101|20231001|GLD|A|NSW|AUS|03051985|A\n", encoding="utf-8")
            us.write_text(header + "|D|Alex|90001|20200101|20231001|GLD|A|CA|USA|03051985|A\n", encoding="utf-8")

            records = read_member_source(au, date(2024, 1, 15))
            records += read_member_source(us, date(2024, 1, 15))
            staged, current, rejected, superseded = process_members(records, date(2024, 1, 15))

        self.assertEqual(len(staged), 2)
        self.assertEqual(rejected, [])
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["country_code"], "US")
        self.assertEqual(current[0]["age"], 38)
        self.assertTrue(current[0]["stale_member"])
        self.assertEqual(len(superseded), 1)

    def test_stale_threshold_is_strictly_greater_than_ninety_days(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "US.psv"
            path.write_text(
                "|H|Member_Name|Member_Id|Enrollment_Date|Last_Flight_Date|Country\n"
                "|D|Boundary|90003|20200101|20231017|USA\n"
                "|D|Stale|90004|20200101|20231016|USA\n",
                encoding="utf-8",
            )
            records = read_member_source(path, date(2024, 1, 15))
            _, current, _, _ = process_members(records, date(2024, 1, 15))

        flags = {record["member_id"]: record["stale_member"] for record in current}
        self.assertFalse(flags["90003"])
        self.assertTrue(flags["90004"])

    def test_missing_flight_date_produces_unknown_stale_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "US.psv"
            path.write_text(
                "|H|Member_Name|Member_Id|Enrollment_Date|Last_Flight_Date|Country\n"
                "|D|No Flight|90006|20200101||USA\n",
                encoding="utf-8",
            )
            records = read_member_source(path, date(2024, 1, 15))
            _, current, _, _ = process_members(records, date(2024, 1, 15))

        self.assertIsNone(current[0]["stale_member"])

    def test_country_workbook_local_id_is_not_promoted_to_global_member_id(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "AUS.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.append(["Unique ID", "Member Name", "Tier Type", "Date of Birth", "Date of Enrollment", "Date of Flight"])
            sheet.append([1, "Jonnathan", "GLD", 35777, "2021-13-13", 44566])
            workbook.save(path)

            records = read_member_source(path, date(2024, 1, 15))
            _, current, rejected, _ = process_members(records, date(2024, 1, 15))

        self.assertEqual(current, [])
        errors = rejected[0]["validation_errors"]
        self.assertIn("member_id_required", errors)
        self.assertTrue(any(error.startswith("enrollment_date_invalid") for error in errors))
        self.assertEqual(rejected[0]["source_member_id"], "1")

    def test_same_snapshot_country_conflict_is_quarantined(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            header = "|H|Member_Name|Member_Id|Enrollment_Date|Country\n"
            a = root / "AU.psv"
            b = root / "US.psv"
            a.write_text(header + "|D|Alex|90002|20200101|AUS\n", encoding="utf-8")
            b.write_text(header + "|D|Alex|90002|20200101|USA\n", encoding="utf-8")

            records = read_member_source(a, date(2024, 1, 15))
            records += read_member_source(b, date(2024, 1, 15))
            _, current, rejected, _ = process_members(records, date(2024, 1, 15))

        self.assertEqual(current, [])
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all("ambiguous_country_for_same_snapshot" in row["validation_errors"] for row in rejected))

    def test_country_without_a_configured_target_is_quarantined(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "GB.psv"
            path.write_text(
                "|H|Member_Name|Member_Id|Enrollment_Date|Country\n"
                "|D|Alex|90005|20200101|GB\n",
                encoding="utf-8",
            )
            records = read_member_source(path, date(2024, 1, 15))
            _, current, rejected, _ = process_members(records, date(2024, 1, 15))

        self.assertEqual(current, [])
        self.assertIn("country_target_not_configured", rejected[0]["validation_errors"])


class RedemptionTests(unittest.TestCase):
    def test_flattens_redemptions_and_rejects_invalid_miles(self):
        document = {
            "member_id": "223457",
            "feed_date": "20240115",
            "redemptions": [
                {"txn_id": "RX1", "txn_date": "20240110", "partner": "AeroLink", "miles_redeemed": 12000, "status": "COMPLETED"},
                {"txn_id": "RX2", "txn_date": "20240113", "partner": "SkyPoints", "miles_redeemed": -1, "status": "PENDING"},
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "redemptions.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            valid, rejected = flatten_redemptions([path])

        self.assertEqual(len(valid), 1)
        self.assertEqual(valid[0]["txn_id"], "RX1")
        self.assertEqual(valid[0]["miles_redeemed"], 12000)
        self.assertIn("miles_redeemed_must_be_a_nonnegative_integer", rejected[0]["validation_errors"])

    def test_duplicate_transaction_ids_are_not_silently_loaded(self):
        transaction = {
            "txn_id": "RX1",
            "txn_date": "20240110",
            "partner": "AeroLink",
            "miles_redeemed": 12000,
            "status": "COMPLETED",
        }
        document = {
            "member_id": "223457",
            "feed_date": "20240115",
            "redemptions": [transaction, dict(transaction, miles_redeemed=13000)],
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "redemptions.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            valid, rejected = flatten_redemptions([path])

        self.assertEqual(len(valid), 1)
        self.assertEqual(len(rejected), 1)
        self.assertEqual(rejected[0]["validation_errors"], ["conflicting_duplicate_txn_id"])


if __name__ == "__main__":
    unittest.main()
