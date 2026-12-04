# Performance Harness — Baseline (BE-33)

`baseline-run-local-reduction.json` is the archived **first baseline run** of the
S1–S7 harness (`run_scenarios.py`, local-reduction scale) against the local
compose stack at commit `5c944fd` (BE-33, 2026-12-04). It is the reference
point the approved thresholds in `.docs/development/performance-test-plan.md`
§2 were calibrated against and the comparison base for future regression runs.

Reproduce with:

```powershell
$env:READHEAD_FULL_INTEGRATION="1"
$env:DATABASE_URL="postgresql+asyncpg://readhead_user:readhead_password@localhost:5432/readhead_db"
$env:REDIS_URL="redis://localhost:6379/0"
.venv\Scripts\python.exe tests\performance\run_scenarios.py --out .test-reports\perf
# add --full for the approved scenario sizes (50 VUs / 200 rps / 30-min soak)
```

Raw per-run reports stay in `.test-reports/perf/` (not version-controlled);
only the archived baseline belongs in this folder.
