$procs = @("runserver","collect_ticks","build_candles","run_scan","run_brain",
           "run_monitor","run_calendar_sync","run_maintenance --with-files")
foreach ($p in $procs) {
  Start-Process powershell -ArgumentList "-NoExit","-Command","python manage.py $p"
}