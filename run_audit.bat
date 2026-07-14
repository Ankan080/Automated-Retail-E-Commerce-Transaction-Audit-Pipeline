@echo off
echo ==========================================
echo Starting E-Commerce Transaction Audit...
echo ==========================================

echo 1. Running Reconciliation Pipeline...
curl -X POST http://localhost:8000/reconcile/run
echo.
echo.

echo 2. Fetching Reconciliation Summary...
curl http://localhost:8000/reconcile/summary
echo.
echo.

echo 3. Checking for High Severity Anomalies...
curl http://localhost:8000/reconcile/anomalies?severity=HIGH
echo.
echo.

echo 4. Downloading Audit Report...
curl -o report.xlsx http://localhost:8000/reconcile/report
echo.
echo.

echo 5. Fetching Active Security/Data Alerts...
curl http://localhost:8000/reconcile/alert?min_severity=HIGH
echo.
echo ==========================================
echo Audit Workflow Complete!
pause