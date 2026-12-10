USE SCHEMA SKYPOINTS.ASSESSMENT;
SET assessment_batch_id = 'REPLACE_WITH_BATCH_ID';

-- Every query returns violating keys/counts; wire non-zero results to the
-- orchestrator as a failed or quarantined batch, rather than silently loading.
SELECT 'missing_required_member_fields' AS CHECK_NAME, COUNT(*) AS FAILURE_COUNT
FROM STG_MEMBER
WHERE BATCH_ID = $assessment_batch_id
  AND (MEMBER_ID IS NULL OR TRIM(MEMBER_ID) = ''
   OR MEMBER_NAME IS NULL OR TRIM(MEMBER_NAME) = ''
   OR ENROLLMENT_DATE IS NULL);

SELECT BATCH_ID, SOURCE_SNAPSHOT_DATE, MEMBER_ID, COUNT(*) AS ROW_COUNT
FROM STG_MEMBER
WHERE BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(VALIDATION_ERRORS) = 0
GROUP BY BATCH_ID, SOURCE_SNAPSHOT_DATE, MEMBER_ID
HAVING COUNT(*) > 1;

SELECT SOURCE_FILE, SOURCE_ROW_NUMBER, MEMBER_ID, VALIDATION_ERRORS
FROM STG_MEMBER
WHERE BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(VALIDATION_ERRORS) > 0;

SELECT MEMBER_ID, COUNT(*) AS ROW_COUNT
FROM (
    SELECT MEMBER_ID FROM MEMBER_AU
    UNION ALL SELECT MEMBER_ID FROM MEMBER_US
    UNION ALL SELECT MEMBER_ID FROM MEMBER_IN
    UNION ALL SELECT MEMBER_ID FROM MEMBER_PH
    UNION ALL SELECT MEMBER_ID FROM MEMBER_CA
)
GROUP BY MEMBER_ID
HAVING COUNT(*) > 1;

SELECT TXN_ID, COUNT(*) AS ROW_COUNT
FROM STG_REDEMPTION
WHERE BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(VALIDATION_ERRORS) = 0
GROUP BY BATCH_ID, TXN_ID
HAVING COUNT(*) > 1;

SELECT TXN_ID, COUNT(*) AS ROW_COUNT
FROM FACT_REDEMPTION
GROUP BY TXN_ID
HAVING COUNT(*) > 1;

SELECT MEMBER_ID, TXN_ID, VALIDATION_ERRORS
FROM STG_REDEMPTION
WHERE BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(VALIDATION_ERRORS) > 0;

-- Detect an ID that appears in more than one country in the latest snapshot:
-- it is ambiguous, not a valid deterministic "latest wins" update.
SELECT MEMBER_ID, SOURCE_SNAPSHOT_DATE,
       COUNT(DISTINCT COUNTRY_CODE) AS COUNTRY_COUNT
FROM STG_MEMBER
WHERE BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(VALIDATION_ERRORS) = 0
GROUP BY MEMBER_ID, SOURCE_SNAPSHOT_DATE
HAVING COUNT(DISTINCT COUNTRY_CODE) > 1;

-- Surface delayed snapshots and equal-date country changes against current targets.
WITH current_members AS (
    SELECT MEMBER_ID, COUNTRY_CODE, SOURCE_SNAPSHOT_DATE FROM MEMBER_AU
    UNION ALL SELECT MEMBER_ID, COUNTRY_CODE, SOURCE_SNAPSHOT_DATE FROM MEMBER_US
    UNION ALL SELECT MEMBER_ID, COUNTRY_CODE, SOURCE_SNAPSHOT_DATE FROM MEMBER_IN
    UNION ALL SELECT MEMBER_ID, COUNTRY_CODE, SOURCE_SNAPSHOT_DATE FROM MEMBER_PH
    UNION ALL SELECT MEMBER_ID, COUNTRY_CODE, SOURCE_SNAPSHOT_DATE FROM MEMBER_CA
),
current_state AS (
    SELECT
        current_members.MEMBER_ID,
        latest_dates.SOURCE_SNAPSHOT_DATE,
        COUNT(DISTINCT current_members.COUNTRY_CODE) AS COUNTRY_COUNT,
        MIN(current_members.COUNTRY_CODE) AS COUNTRY_CODE
    FROM current_members
    JOIN (
        SELECT MEMBER_ID, MAX(SOURCE_SNAPSHOT_DATE) AS SOURCE_SNAPSHOT_DATE
        FROM current_members
        GROUP BY MEMBER_ID
    ) latest_dates
        ON latest_dates.MEMBER_ID = current_members.MEMBER_ID
       AND latest_dates.SOURCE_SNAPSHOT_DATE = current_members.SOURCE_SNAPSHOT_DATE
    GROUP BY current_members.MEMBER_ID, latest_dates.SOURCE_SNAPSHOT_DATE
)
SELECT
    incoming.MEMBER_ID,
    incoming.COUNTRY_CODE AS INCOMING_COUNTRY,
    incoming.SOURCE_SNAPSHOT_DATE AS INCOMING_SNAPSHOT_DATE,
    current_state.COUNTRY_CODE AS CURRENT_COUNTRY,
    current_state.SOURCE_SNAPSHOT_DATE AS CURRENT_SNAPSHOT_DATE,
    CASE
        WHEN incoming.SOURCE_SNAPSHOT_DATE < current_state.SOURCE_SNAPSHOT_DATE
            THEN 'stale_snapshot'
        WHEN incoming.SOURCE_SNAPSHOT_DATE = current_state.SOURCE_SNAPSHOT_DATE
            AND (
                current_state.COUNTRY_COUNT <> 1
                OR incoming.COUNTRY_CODE <> current_state.COUNTRY_CODE
            )
            THEN 'ambiguous_equal_snapshot_country'
    END AS REJECTION_REASON
FROM STG_MEMBER incoming
JOIN current_state
    ON current_state.MEMBER_ID = incoming.MEMBER_ID
WHERE incoming.BATCH_ID = $assessment_batch_id
  AND ARRAY_SIZE(incoming.VALIDATION_ERRORS) = 0
  AND (
      incoming.SOURCE_SNAPSHOT_DATE < current_state.SOURCE_SNAPSHOT_DATE
      OR (
          incoming.SOURCE_SNAPSHOT_DATE = current_state.SOURCE_SNAPSHOT_DATE
          AND (
              current_state.COUNTRY_COUNT <> 1
              OR incoming.COUNTRY_CODE <> current_state.COUNTRY_CODE
          )
      )
  );

SELECT BATCH_ID, COUNT(*) AS MALFORMED_FEED_COUNT
FROM RAW_REDEMPTION_LANDING
WHERE BATCH_ID = $assessment_batch_id
  AND COALESCE(TYPEOF(RAW_PAYLOAD:redemptions), 'NULL') <> 'ARRAY'
GROUP BY BATCH_ID;
