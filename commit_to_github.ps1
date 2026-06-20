# ==============================================================================
# One-click commit to GitHub repository
# Usage: open PowerShell, cd to E:\bid-information-collect, then run:
#         .\commit_to_github.ps1
# ==============================================================================

$ErrorActionPreference = "Stop"
$projectDir = "E:\bid-information-collect"
Set-Location $projectDir

function Write-Step($n, $total, $title) {
    Write-Host ""
    Write-Host "[$n/$total] $title" -ForegroundColor Yellow
}

function Write-OK($msg)    { Write-Host "  OK  $msg" -ForegroundColor Green }
function Write-Warn($msg)  { Write-Host "  ??  $msg" -ForegroundColor Yellow }
function Write-Err($msg)   { Write-Host "  XX  $msg" -ForegroundColor Red }
function Write-Info($msg)  { Write-Host "  --  $msg" -ForegroundColor Gray }

Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  One-click commit to GitHub" -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "Project: $projectDir"
Write-Host ""

# 1. Check git
Write-Step 1 10 "Check git installation"
$gitExe = (Get-Command git -ErrorAction SilentlyContinue).Source
if (-not $gitExe) {
    Write-Err "git not found. Install: https://git-scm.com/download/win"
    exit 1
}
Write-OK "git: $gitExe"
Write-Info "version: $(git --version)"

# 2. Clean temp diagnostic files
Write-Step 2 10 "Clean temp diagnostic files"
$tempFiles = @(
    "_diag_run.vbs", "_ps_test.ps1", "_run_backfill.vbs",
    "_test.bat", "_vbs_test.vbs",
    "restart_trace.ps1", "restart_web.ps1", "restart_web.vbs"
)
$removed = 0
foreach ($f in $tempFiles) {
    $full = Join-Path $projectDir $f
    if (Test-Path $full) {
        Remove-Item $full -Force -ErrorAction SilentlyContinue
        Write-Info "removed: $f"
        $removed++
    }
}
Write-Info "cleaned $removed files"

# 3. Update .gitignore (prevent new scripts from being excluded)
Write-Step 3 10 "Update .gitignore"
$gi = Join-Path $projectDir ".gitignore"
$exceptions = @("!reclassify_jiangxi_bid_phase.py", "!backfill_jiangxi_open_bid_time.py")
$giContent = Get-Content $gi -Raw
foreach ($exc in $exceptions) {
    if ($giContent -notmatch [regex]::Escape($exc)) {
        Add-Content $gi $exc
        Write-Info "added exception: $exc"
    } else {
        Write-Info "exception already exists: $exc"
    }
}

# 4. Init repo if needed
Write-Step 4 10 "Check git repo"
if (Test-Path (Join-Path $projectDir ".git")) {
    Write-OK "repo already initialized"
} else {
    Write-Warn "no .git folder, initializing..."
    git init | Out-Null
    git branch -M main
    Write-OK "initialized main branch"
}

# 5. Configure remote
Write-Step 5 10 "Configure remote"
$remoteUrl = git remote get-url origin 2>$null
if ($remoteUrl) {
    Write-OK "existing remote: $remoteUrl"
    $changeRemote = Read-Host "  Change it? (y/N)"
    if ($changeRemote -eq "y") {
        $newUrl = Read-Host "  Enter GitHub repo URL (e.g. https://github.com/user/repo.git)"
        if ($newUrl) {
            git remote set-url origin $newUrl
            Write-OK "remote updated"
        }
    }
} else {
    Write-Warn "no remote configured"
    $newUrl = Read-Host "  Enter GitHub repo URL (e.g. https://github.com/user/repo.git)"
    if ($newUrl) {
        git remote add origin $newUrl
        Write-OK "remote added: $newUrl"
    } else {
        Write-Warn "no remote set, you can do it later: git remote add origin <url>"
    }
}

# 6. Configure user info
Write-Step 6 10 "Configure user info"
$userName = git config user.name 2>$null
$userEmail = git config user.email 2>$null
if (-not $userName) {
    $userName = Read-Host "  Enter Git user name"
    if ($userName) { git config user.name $userName }
}
if (-not $userEmail) {
    $userEmail = Read-Host "  Enter Git email"
    if ($userEmail) { git config user.email $userEmail }
}
Write-Info "name=$userName email=$userEmail"

# 7. Add files
Write-Step 7 10 "git add ."
git add .
Write-OK "git add . done"

# 8. Show staged content
Write-Step 8 10 "Staged content preview"
Write-Host "  ----------------------------------------" -ForegroundColor Gray
$status = git status --short
if ($status) {
    $status | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
} else {
    Write-Warn "no changes"
}
Write-Host "  ----------------------------------------" -ForegroundColor Gray

$files = git diff --cached --stat
if ($files) {
    Write-Host ""
    Write-Host "  File stats:" -ForegroundColor Gray
    $files | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
}

# 9. Commit
Write-Step 9 10 "Commit"
$confirm = Read-Host "  Confirm commit? (y/N)"
if ($confirm -ne "y") {
    Write-Warn "commit cancelled"
    exit 0
}

$commitMsg = @"
fix: jiangxi bid_phase wrong-label + open_bid_time extraction missing

- jiangxi_spider: explicitly set bid_phase, avoid reverse-inferring to
  "Winning" from "Other Notice"
- jiangxi_spider: add new regex for "[Section], Open 2026-MM-DD HH:mm" format
- startup: do not auto-call init_database(); use verify_database_connection()
  (shared DB with other programs, must not change schema on restart)
- remove dangerous DROP COLUMN logic from init_database()
- add reclassify_jiangxi_bid_phase.py (fix wrong labels in history)
- add backfill_jiangxi_open_bid_time.py (backfill script)
- add /api/v1/collector/backfill_open_bid_time web endpoint
"@

git commit -m $commitMsg
if ($LASTEXITCODE -ne 0) {
    Write-Err "commit failed"
    exit 1
}
Write-OK "committed"

# 10. Push
Write-Step 10 10 "Push to GitHub"
$currentBranch = git branch --show-current
Write-Info "current branch: $currentBranch"

$pushConfirm = Read-Host "  Confirm push to origin/$currentBranch ? (y/N)"
if ($pushConfirm -ne "y") {
    Write-Warn "push skipped. You can do it later: git push -u origin $currentBranch"
    exit 0
}

$hasUpstream = git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Info "no upstream, will use -u for first push"
    git push -u origin $currentBranch
} else {
    git push origin $currentBranch
}

if ($LASTEXITCODE -ne 0) {
    Write-Err "push failed, may need authentication"
    Write-Warn "Tip: use Personal Access Token for private repos or 2FA"
    exit 1
}

Write-Host ""
Write-Host "==================================================" -ForegroundColor Green
Write-Host "  All done!" -ForegroundColor Green
Write-Host "==================================================" -ForegroundColor Green
Write-Host "  Last commit:" -ForegroundColor Gray
git log -1 --stat | ForEach-Object { Write-Host "  $_" -ForegroundColor Gray }
Write-Host ""
Write-Host "  Next steps:" -ForegroundColor Cyan
Write-Host "  1. Verify on GitHub repo page"
Write-Host "  2. Run: python backfill_jiangxi_open_bid_time.py --dry-run"
Write-Host "  3. If OK, add --yes to actually backfill"
Write-Host "  4. Same for: reclassify_jiangxi_bid_phase.py --dry-run / --yes"
