# AMR installer. Safe to run more than once. Add -DryRun to preview without changing anything.
param([switch]$DryRun)
$ErrorActionPreference = 'Stop'
$py = (Get-Command python -ErrorAction Stop).Source
$args2 = @("$PSScriptRoot\install.py")
if ($DryRun) { $args2 += '--dry-run' }
& $py @args2
exit $LASTEXITCODE
