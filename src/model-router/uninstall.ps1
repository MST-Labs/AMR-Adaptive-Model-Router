# AMR uninstaller. Removes the hook, the AMR-001 block, the AMR agents, the skill and the amr command.
# Keeps the database and backups unless you add -PurgeData. Add -DryRun to preview.
param([switch]$DryRun, [switch]$PurgeData)
$ErrorActionPreference = 'Stop'
$py = (Get-Command python -ErrorAction Stop).Source
$args2 = @("$PSScriptRoot\install.py", '--uninstall')
if ($DryRun) { $args2 += '--dry-run' }
if ($PurgeData) { $args2 += '--purge-data' }
& $py @args2
exit $LASTEXITCODE
