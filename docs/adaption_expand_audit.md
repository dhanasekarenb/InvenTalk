# Audit of the Adaption "Adapted" dataset version (2026-12-19)

Dataset `inventory-analyst-sql-chart`, adapted version `60a2348b-6287-43ce-b7de-ddeb3040bb6d`, 4,786 rows
(3,286 original + 1,500 from Expand "same task"). Pulled from the Adaption download endpoint (JSONL) and checked row by row.

| Check | Result |
|---|---|
| Adaption's own quality score (Measure tab) | Original **9.0 / grade A**, Adapted **6.7 / grade C** (-25.6%) |
| 1,500 expanded rows | **All 1,500** use a different, invented schema (`products(id, name, cat_id, price)`, `purchase_orders.total_amount`, `suppliers.contact`, ...) and a different output contract (`sql` + `visualization` keys). None of them can run on our database. |
| 3,286 original prompts | Unchanged (3,286 / 3,286) |
| 3,286 rewritten completions | SQL text changed in 3,177; chart spec changed in 2,009 of 2,984 parseable rows |
| Rewritten completions wrapped in a ```json fence | 302 (breaks the "JSON only" output contract) |
| "Cannot answer" rows (`sql: null`) kept | 101 / 102 |

Decision: train AutoScientist on the original, execution-verified 3,286 rows. The expansion was rejected because its rows target a schema that does not exist, and Adaption's own grade drops from A to C.
