# Git status helper for Hermes workspace
$ErrorActionPreference = 'SilentlyContinue'

$branch = git rev-parse --abbrev-ref HEAD 2>$null
if (-not $branch) { Write-Host 'Not a git repository'; exit 1 }

$ahead = (git rev-list --count origin/$branch..HEAD 2>$null).Trim()
$behind = (git rev-list --count HEAD..origin/$branch 2>$null).Trim()

Write-Host ''
Write-Host '== Git Status Snapshot ==' -ForegroundColor Cyan
Write-Host ''
Write-Host "Branch       : $branch"
Write-Host "Remote URL   : $(git remote get-url origin 2>$null)"
Write-Host "Ahead        : $ahead commit(s) not pushed"
Write-Host "Behind       : $behind commit(s) to pull"
Write-Host ''
Write-Host '-- Recent commits --' -ForegroundColor Yellow
git log --oneline -n 3
Write-Host ''
Write-Host '-- Untracked files --' -ForegroundColor Yellow
git ls-files --others --exclude-standard
Write-Host ''

if ([int]$ahead -gt 0) {
  Write-Host 'Reminder: you have unpushed commits. Run: git gp' -ForegroundColor Magenta
}
