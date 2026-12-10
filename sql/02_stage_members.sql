USE SCHEMA SKYPOINTS.ASSESSMENT;

-- Supply the same business as-of date to the Python and SQL paths.
SET assessment_as_of_date = TO_DATE('2024-01-15');
SET assessment_batch_id = 'REPLACE_WITH_BATCH_ID';

MERGE INTO STG_MEMBER target
USING (
WITH parsed AS (
    SELECT
        BATCH_ID,
        RAW_PAYLOAD,
        RAW_PAYLOAD:member_id::VARCHAR AS MEMBER_ID,
        RAW_PAYLOAD:source_member_id::VARCHAR AS SOURCE_MEMBER_ID,
        RAW_PAYLOAD:member_name::VARCHAR AS MEMBER_NAME,
        TRY_TO_DATE(RAW_PAYLOAD:enrollment_date::VARCHAR, 'YYYY-MM-DD') AS ENROLLMENT_DATE,
        TRY_TO_DATE(RAW_PAYLOAD:flight_date::VARCHAR, 'YYYY-MM-DD') AS FLIGHT_DATE,
        RAW_PAYLOAD:tier_code::VARCHAR AS TIER_CODE,
        RAW_PAYLOAD:agent_name::VARCHAR AS AGENT_NAME,
        RAW_PAYLOAD:state::VARCHAR AS STATE,
        RAW_PAYLOAD:country_code::VARCHAR AS COUNTRY_CODE,
        RAW_PAYLOAD:postal_code::VARCHAR AS POSTAL_CODE,
        TRY_TO_DATE(RAW_PAYLOAD:dob::VARCHAR, 'YYYY-MM-DD') AS DOB,
        RAW_PAYLOAD:is_active::VARCHAR AS IS_ACTIVE,
        RAW_PAYLOAD:member_type::VARCHAR AS MEMBER_TYPE,
        RAW_PAYLOAD:source_file::VARCHAR AS SOURCE_FILE,
        TRY_TO_NUMBER(RAW_PAYLOAD:source_row_number::VARCHAR) AS SOURCE_ROW_NUMBER,
        TRY_TO_DATE(RAW_PAYLOAD:source_snapshot_date::VARCHAR, 'YYYY-MM-DD') AS SOURCE_SNAPSHOT_DATE,
        TRY_TO_TIMESTAMP_TZ(RAW_PAYLOAD:ingested_at::VARCHAR) AS INGESTED_AT,
        SHA2(CONCAT_WS('|',
            COALESCE(RAW_PAYLOAD:source_file::VARCHAR, ''),
            COALESCE(RAW_PAYLOAD:source_row_number::VARCHAR, ''),
            COALESCE(RAW_PAYLOAD:source_snapshot_date::VARCHAR, ''),
            TO_JSON(OBJECT_DELETE(RAW_PAYLOAD, 'ingested_at'))
        ), 256) AS SOURCE_RECORD_HASH
    FROM RAW_MEMBER_LANDING
    WHERE BATCH_ID = $assessment_batch_id
),
derived AS (
    SELECT *,
        IFF(DOB IS NULL, NULL,
            DATEDIFF('year', DOB, $assessment_as_of_date)
            - IFF(TO_CHAR($assessment_as_of_date, 'MMDD') < TO_CHAR(DOB, 'MMDD'), 1, 0)
        ) AS AGE,
        IFF(FLIGHT_DATE IS NULL, NULL,
            DATEDIFF('day', FLIGHT_DATE, $assessment_as_of_date) > 90
        ) AS STALE_MEMBER
    FROM parsed
)
SELECT *
FROM (
SELECT
    BATCH_ID, MEMBER_ID, SOURCE_MEMBER_ID, MEMBER_NAME, ENROLLMENT_DATE,
    FLIGHT_DATE, TIER_CODE, AGENT_NAME, STATE, COUNTRY_CODE, POSTAL_CODE,
    DOB, IS_ACTIVE, MEMBER_TYPE, AGE, STALE_MEMBER, RAW_PAYLOAD, SOURCE_FILE,
    SOURCE_ROW_NUMBER, SOURCE_SNAPSHOT_DATE, INGESTED_AT, SOURCE_RECORD_HASH,
    ARRAY_CAT(
      ARRAY_CONSTRUCT_COMPACT(
        IFF(MEMBER_ID IS NULL OR TRIM(MEMBER_ID) = '', 'member_id_required', NULL),
        IFF(MEMBER_NAME IS NULL OR TRIM(MEMBER_NAME) = '', 'member_name_required', NULL),
        IFF(ENROLLMENT_DATE IS NULL, 'enrollment_date_missing_or_invalid', NULL),
        IFF(COUNTRY_CODE IS NULL OR NOT REGEXP_LIKE(COUNTRY_CODE, '^[A-Z]{2}$'), 'country_code_invalid', NULL),
        IFF(COUNTRY_CODE NOT IN ('AU', 'CA', 'IN', 'PH', 'US'), 'country_target_not_configured', NULL),
        IFF(LENGTH(MEMBER_ID) > 18, 'member_id_exceeds_18_characters', NULL),
        IFF(LENGTH(MEMBER_NAME) > 255, 'member_name_exceeds_255_characters', NULL),
        IFF(LENGTH(TIER_CODE) > 5, 'tier_code_exceeds_5_characters', NULL),
        IFF(LENGTH(AGENT_NAME) > 255, 'agent_name_exceeds_255_characters', NULL),
        IFF(LENGTH(STATE) > 5, 'state_exceeds_5_characters', NULL),
        IFF(IS_ACTIVE IS NOT NULL AND LENGTH(IS_ACTIVE) > 1, 'active_flag_exceeds_1_character', NULL),
        IFF(POSTAL_CODE IS NOT NULL AND NOT REGEXP_LIKE(POSTAL_CODE, '^[0-9]{1,5}$'), 'postal_code_invalid', NULL),
        IFF(DOB > $assessment_as_of_date, 'dob_is_in_the_future', NULL),
        IFF(ENROLLMENT_DATE > $assessment_as_of_date, 'enrollment_date_is_in_the_future', NULL),
        IFF(FLIGHT_DATE > $assessment_as_of_date, 'flight_date_is_in_the_future', NULL),
        IFF(SOURCE_SNAPSHOT_DATE IS NULL, 'source_snapshot_date_required_or_invalid', NULL)
      ),
      COALESCE(RAW_PAYLOAD:normalization_errors::ARRAY, ARRAY_CONSTRUCT())
    ) AS VALIDATION_ERRORS
FROM derived
)
QUALIFY ROW_NUMBER() OVER (
    PARTITION BY SOURCE_RECORD_HASH
    ORDER BY INGESTED_AT DESC, SOURCE_FILE DESC, SOURCE_ROW_NUMBER DESC
) = 1
) source
ON target.SOURCE_RECORD_HASH = source.SOURCE_RECORD_HASH
WHEN NOT MATCHED THEN INSERT (
    BATCH_ID, MEMBER_ID, SOURCE_MEMBER_ID, MEMBER_NAME, ENROLLMENT_DATE,
    FLIGHT_DATE, TIER_CODE, AGENT_NAME, STATE, COUNTRY_CODE, POSTAL_CODE,
    DOB, IS_ACTIVE, MEMBER_TYPE, AGE, STALE_MEMBER, RAW_PAYLOAD, SOURCE_FILE,
    SOURCE_ROW_NUMBER, SOURCE_SNAPSHOT_DATE, INGESTED_AT,
    SOURCE_RECORD_HASH, VALIDATION_ERRORS
) VALUES (
    source.BATCH_ID, source.MEMBER_ID, source.SOURCE_MEMBER_ID, source.MEMBER_NAME,
    source.ENROLLMENT_DATE, source.FLIGHT_DATE, source.TIER_CODE, source.AGENT_NAME,
    source.STATE, source.COUNTRY_CODE, source.POSTAL_CODE, source.DOB,
    source.IS_ACTIVE, source.MEMBER_TYPE, source.AGE, source.STALE_MEMBER,
    source.RAW_PAYLOAD, source.SOURCE_FILE, source.SOURCE_ROW_NUMBER,
    source.SOURCE_SNAPSHOT_DATE, source.INGESTED_AT, source.SOURCE_RECORD_HASH,
    source.VALIDATION_ERRORS
);
