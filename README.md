# SkyPoints Data Engineering Assessment

An executable Python reference pipeline and Snowflake SQL implementation for the Incubyte Data Engineer assessment. The solution normalizes member feeds, derives age and flight staleness, validates/quarantines bad records, resolves country moves using a globally stable member ID, and flattens partner redemption JSON.

## Assessment breakdown

1. **Landing, staging, and target DDL** — `sql/01_ddl.sql` defines raw `VARIANT` landing tables, typed staging tables, country targets for the sample markets (Australia, US, India, Philippines, and Canada), and redemption fact tables.
2. **Derived fields** — Python and `sql/02_stage_members.sql` calculate age as of a supplied business date and `STALE_MEMBER` when `as_of_date - flight_date > 90`. A missing flight date produces an unknown (`NULL`) stale flag, not a false claim that the member is current.
3. **Country split and latest record wins** — Python and `sql/03_current_members_and_redemptions.sql` partition by `MEMBER_ID` and use the newest source snapshot. A move deletes the old-country record only when the incoming snapshot is newer than the existing row. Older replays and equal-date country changes are not allowed to overwrite current state and are surfaced by the quality checks.
4. **JSON redemption feed** — Python flattens one or more JSON/JSONL documents. Snowflake uses `LATERAL FLATTEN`; transactions join to the union of current country tables on `MEMBER_ID`, never on a name or country.
5. **Data validation** — required fields, field lengths, date validity/future dates, country normalization, postal-code shape, unique member/transaction keys, and ambiguous same-snapshot country conflicts are checked. Rejected and superseded rows remain separately inspectable.
6. **Live demonstration** — the local CLI and SQL scripts are organized so a reviewer can run the Python sample and walk through the Snowflake load/merge sequence. A Snowflake account is needed to execute the SQL.

## Findings in the provided files

The detailed specification is `DE_Assessment_file.pdf`; the country workbooks currently available are `AUS.xlsx`, `USA.xlsx`, and `IND.xlsx`. The original cover letter names `USA.csv` and `IND.csv`, but the downloaded files are XLSX. The included readers handle the supplied XLSX formats and the documented pipe-delimited H/D feed; CSV support is also included for a header-based member file.

The samples expose several material issues that the pipeline intentionally does not conceal:

- Country workbooks use `ID`/`Unique ID` values that repeat between files and do not provide the documented global `Member_Id`. These are retained as `source_member_id`; they are **not** falsely promoted to a cross-country identity. Such rows are quarantined from current targets until a true global member ID is supplied or a trusted identity map is provided.
- `AUS.xlsx` has a missing DOB and an invalid enrollment date (`2021-13-13`). Dates also include Excel serial values.
- `USA.xlsx` stores dates as compact, unpadded `MDDYYYY`/`MMDDYYYY` numeric values and has no DOB.
- The India file adds `Individual or Corporate`, which is preserved as the optional `member_type` field.
- The country sheets do not all share a schema, and the assessment's pipe-feed layout omits the optional Post Code column from its sample. Ingestion is header-driven; postcode is optional and kept as text to preserve leading zeroes.

I ran the parser against the three downloaded workbooks: it read 9 rows and correctly produced 0 current rows and 9 rejects because none contains the required globally unique member ID. One row also has an invalid enrollment date. This is intentional quarantine, not a missing implementation or a manufactured key.

The specification's field table marks **Member Name** as a key, while it separately requires a member ID and describes country moves. The implementation uses `MEMBER_ID` as the person/business key: names are mutable and not unique. This is the only safe key for global latest-wins processing. The assessment does not define a source update timestamp or filename convention. The pipeline extracts a valid `YYYYMMDD` snapshot date from a filename when present; otherwise it uses the required `--as-of-date` as the snapshot date. File/row ordering is only a final tie-breaker. Conflicting countries for the same member in the same snapshot are quarantined rather than guessed.

## Repository layout

```text
.
├── examples/
│   ├── members.psv
│   └── redemptions.json
├── sql/
│   ├── 01_ddl.sql
│   ├── 02_stage_members.sql
│   ├── 03_current_members_and_redemptions.sql
│   └── 04_quality_checks.sql
├── src/skypoints/
│   ├── cli.py
│   └── pipeline.py
├── tests/test_pipeline.py
├── requirements.txt
└── README.md
```

Input workbooks and generated outputs are intentionally excluded from Git. Do not publish the downloaded assessment data unless you have permission to share it.

## Prerequisites and local run

- Python 3.10+
- Snowflake only for running the SQL implementation

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m skypoints.cli --members examples\members.psv --redemptions examples\redemptions.json --as-of-date 2024-01-15 --output outputs
```

The CLI writes:

- `members_raw.ndjson`: normalized source records plus their original row payload for raw landing.
- `members_stage.csv`: typed and derived records, including validation errors.
- `members_current.csv`: one valid latest record per global member ID.
- `members_rejected.csv`: invalid or ambiguous records.
- `members_superseded.csv`: earlier versions replaced by a newer snapshot.
- `redemptions_flat.csv` and `redemptions_rejected.csv`: flattened transactions and rejected rows.

The provided country workbooks can be passed as `--members` inputs, for example:

```powershell
python -m skypoints.cli --members "C:\path\AUS.xlsx" "C:\path\USA.xlsx" "C:\path\IND.xlsx" --as-of-date 2024-01-15 --output outputs
```

Those workbooks should produce rejected member rows until a globally unique member ID is available; local row IDs are not safe substitutes.

## Snowflake execution outline

1. Run `sql/01_ddl.sql` in the target account.
2. Upload canonical `members_raw.ndjson` and raw redemption JSON files to a restricted Snowflake stage. Apply a single explicit batch ID per ingestion run and load the JSON records into the corresponding landing table.
3. Replace `REPLACE_WITH_BATCH_ID` in `sql/02_stage_members.sql`, `sql/03_current_members_and_redemptions.sql`, and `sql/04_quality_checks.sql` with the same stable batch ID. Set the business as-of date in `sql/02_stage_members.sql`, then stage the new batch.
4. Review validation failures, within-batch country conflicts, stale replay rows, and equal-date country conflicts using `sql/04_quality_checks.sql`. Do not promote rejected or ambiguous records.
5. Run `sql/03_current_members_and_redemptions.sql` for the approved batch. It applies only snapshots newer than the existing country record (or an idempotent same-country repeat), performs country moves transactionally, and merges transactions by `TXN_ID`.

The SQL is a Snowflake reference, not a portable ANSI script. Snowflake standard-table primary/unique constraints are generally informational; enforce keys with deterministic `MERGE` sources and monitor with the included checks. Serialize the country-target apply step (single writer per member domain) so concurrent batches cannot race between reading the current snapshot and moving a member. For large production volumes, use immutable, date-partitioned files, parallel `COPY INTO`, batch-scoped staging, clustering/partition pruning on ingestion and snapshot dates, and incremental `MERGE`; avoid collecting full datasets into a single Python process.

## Data model and operational choices

- **Raw:** preserve source payload, batch, source file, and ingestion timestamp before applying business transformations.
- **Stage:** normalize date/country formats, retain source identity separately from global `MEMBER_ID`, derive the requested fields, and attach validation errors.
- **Current member targets:** one row per global member ID, with a unique row in exactly one country table. A source snapshot date controls recency; `Flight_Date` is a business attribute and must not be used as an update timestamp.
- **Redemptions:** one row per partner `TXN_ID`; `MEMBER_ID` is the foreign key. Validate duplicate transaction IDs before merging.
- **Idempotency:** use stable batch identifiers and source record hashes, and scope retries to the same batch. Rejected rows are observable; do not silently coerce invalid dates or drop records.
- **Security/monitoring:** use least-privilege storage/Snowflake roles, managed identity or a secrets manager for credentials, encrypted transport/storage, restricted access to raw data, and alert on load failures, rejects, duplicate keys, row-count drift, and stale feeds.

## Assumptions and limitations

- A globally stable `Member_Id` is required for member identity and country-change resolution. The country workbooks' local numeric IDs cannot establish cross-country identity.
- The assessment provides no file naming convention or source update timestamp. The local demo uses a filename's `YYYYMMDD` token as snapshot date if present, with the supplied as-of date as fallback. Production feeds should provide an explicit snapshot/effective timestamp in their manifest.
- Same-member records for different countries at the same snapshot date are ambiguous and quarantined. Arrival order is not a trustworthy way to infer a cross-country move.
- `Member_Name` is mandatory but not unique. DOB, flight date, tier, agent, state, postcode, and active flag are optional as specified.
- The country SQL targets cover the supplied markets (AU, US, IN, PH, CA). Add a target and routing merge for each newly onboarded country; canonical country codes use ISO alpha-2.
- Age is an integer as of the selected date. Staleness uses a strict `> 90` day threshold. Missing flight date yields `NULL`.
- A redemption transaction can arrive before its member profile. Keep the transaction with its member ID, monitor unmatched rows, and reconcile after the profile load; do not discard it.

## Complexity

The in-memory reference implementation is intended for small assessment samples: member normalization and transaction flattening are O(n), while latest-wins grouping is O(n) expected time and O(n) memory. For the stated billions-per-day production scale, use Snowflake/warehouse SQL or distributed Spark processing; do not use this local Python implementation as the production execution engine.

## GitHub submission

The local folder is a standalone repository. After reviewing the output and creating an empty public GitHub repository under the GitHub account you intend to use, replace `YOUR_GITHUB_USERNAME` below and push:

```powershell
git remote add origin https://github.com/YOUR_GITHUB_USERNAME/skypoints-data-engineering-assessment.git
git push -u origin main
```

Review the repository visibility and ensure no real member data, secrets, or local output files are committed. The example records above are taken from the assessment's synthetic sample.
