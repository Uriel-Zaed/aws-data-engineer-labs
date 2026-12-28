-- Turn a full copy and the changes after it into the table as it is now.
-- Every row says what happened (Op: I, U or D) and when (change_seq, which only grows).
-- Rows of the full copy have no change_seq, so they sort before all changes.
WITH history AS (
    SELECT
        *,
        row_number() OVER (
            PARTITION BY {key}
            ORDER BY coalesce(change_seq, '') DESC
        ) AS age
    FROM read_parquet($files, union_by_name = true)
)
SELECT {columns}
FROM history
WHERE age = 1                    -- only the newest state of each row counts
  AND coalesce(Op, 'I') <> 'D'   -- and if that is a delete, the row is gone
ORDER BY {key}
