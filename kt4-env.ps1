$rt="$env:USERPROFILE/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/Lib/site-packages"
$gp=python -c "import site;print(site.getsitepackages()[-1])"
$env:PYTHONPATH="$gp;$rt;$PSScriptRoot/monitoring/.venv/Lib/site-packages"
$env:PYTHONUTF8='1'
[Console]::OutputEncoding=[Text.Encoding]::UTF8
