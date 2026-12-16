# Stack Query Regression Tools

This directory contains the regression and analysis tools used to test Rubicon with the Stack query workload.

The main regression verifies the path from SQL input to a physical query plan received by Grouper:

```text
SQL
-> logical optimizer
-> physical optimizer
-> Translator
-> protobuf
-> TCP
-> Grouper
```

Notice: The ComputeUnit execution is not part of this test.

## Quick Start

Run the complete regression:

```bash
cd ~/stack_queries
./stack-check
```

Run a single query group:

```bash
./stack-check q9
```

Run the offline operator scan:

```bash
./stack-check operators all
```

Rebuild reports from existing operator scan results:

```bash
./stack-check reports
```

It is assumed that the required Rubicon binaries must already be built:

```text
~/Rubicon/build/bin/optimizer-unit
~/Rubicon/build/bin/grouper
```

## Pipeline Regression

The main regression is implemented in `scripts/check_pipeline.py`.

Each query is sent through the normal Optimizer to Grouper path.

A successful query looks like:

```text
PASS [L=OK P=OK G=OK]
```

| Status | Meaning |
| --- | --- |
| `L=OK` | The optimizer reached the logical plan stage. |
| `P=OK` | Grouper received a nonempty physical `QueryPlan`. |
| `G=OK` | Grouper received and parsed the plan for the current query. |

For `q9` and `q10`, the regression also validates correlated `NOT EXISTS` and `EXISTS`:

```text
q9  → ANTI=OK
q10 → SEMI=OK
```

Rubicon represents these operations as:

```text
EXISTS     → SEMI join
NOT EXISTS → ANTI join
```

For SEMI and ANTI joins, Grouper checks:

* the expected join mode
* at least one correlated key
* matching inner and outer key counts
* inner output disabled
* outer output enabled
* valid join metadata

A correlated key connects a subquery column to a column from the outer query.

For example:

```sql
SELECT q.id
FROM question q
WHERE EXISTS (
    SELECT 1
    FROM comment c
    WHERE c.site_id = q.site_id
      AND c.post_id = q.id
);
```

The correlated key pairs are:

```text
c.site_id  ↔ q.site_id
c.post_id  ↔ q.id
```

All pairs are preserved because together they define the correlation condition.

## Grouper Validation

The received plan is checked in Grouper after calling:

```cpp
DagCollection::add(plan::PlanDAG&& dag)
```

At this point the plan has already passed through serialization, TCP transport, deserialization, and `PlanDAG` construction.

Grouper prints one marker for each received plan:

```text
[GROUPER_PLAN] items=17 semi=0 anti=0 invalid=0
```

SEMI and ANTI joins also produce additional markers e.g.:

```text
[GROUPER_JOIN] mode=JOIN_SEMI innerKeys=2 outerKeys=2 innerOut=0 outerOut=1 valid=1
```

`check_pipeline.py` uses these markers to validate each query.

## Scripts

The following scripts can be called seperately and are called in a bundle when calling stack-check

| Script | Purpose |
| --- | --- |
| `check_pipeline.py` | Runs the Optimizer to Grouper regression. |
| `scan_operators.py` | Runs the optimizer offline and reads physical operators from `dag.dot`. |
| `run_analysis.py` | Runs the analysis workflow. |
| `analyze_features.py` | Finds SQL features and relates them to operator scan results. |
| `summarize_keywords.py` | Creates keyword summaries by query group. |
| `create_group_summary.py` | Creates the group result summary. |
| `create_summary.py` | Creates the Markdown analysis report. |
| `add_logical_summary.py` | Adds logical and physical result information to the group summary. |

## Output

Pipeline results are stored under `operator_scan/`:

```text
operator_scan/
├── pipeline_all.tsv
├── pipeline_q9.tsv
├── pipeline_q10.tsv
├── pipeline_logs/
└── grouper_logs/
```

The offline operator scan also creates:

```text
operator_scan/
├── queries.tsv
├── operators.tsv
├── class_matrix.tsv
├── dags/
└── logs/
```

Reports are rebuilt with:

```bash
./stack-check reports
```

Main report files:

```text
operator_scan/
├── group_summary.tsv
├── feature_summary.tsv
├── feature_matrix.tsv
└── summary.md
```

The reports use the offline operator scan results. They are separate from the `pipeline_*.tsv` integration results.

## Paths

The scripts expect:

```text
~/Rubicon/
~/stack_queries/
```

Required Rubicon binaries:

```text
~/Rubicon/build/bin/optimizer-unit
~/Rubicon/build/bin/grouper
```

The Stack workload is expected under:

```text
~/stack_queries/q1
...
~/stack_queries/q16
```

## Verified Baseline

To compare the full pipeline regression result is the following:

```text
Queries:   6189
Logical:   6189/6189
Physical:  6189/6189
Grouper:   6189/6189
PASS:      6189/6189
FAIL:      0
```

All 6,189 Stack queries reached Grouper as nonempty physical plans.

For `q9` and `q10`, the regression also validated the SEMI and ANTI metadata used for correlated `EXISTS` and `NOT EXISTS`.
