"""ETL bounded context — Spark SQL pipelines over AuditMind's own data.

A pipeline is a medallion (bronze -> silver -> gold) sequence of stages. Each
stage names one stored Spark SQL file (``etl/sql/*.sql``); the same SQL text is
executed by whichever engine is available (see ``application/runner.py``) and is
returned verbatim by the API so the UI can show exactly what ran. Runs are
durable rows (``etl.pipeline_runs``), every stage result and data-quality check
is recorded, and successful runs write lineage edges (``etl.lineage_edges``)
that the catalog lineage graph includes.
"""
