[CmdletBinding()]
param(
    [switch]$InstallOrcaAutomations,
    [string]$BotName = "",
    [string]$BotHome = "",
    [switch]$SkipPip
)

$ErrorActionPreference = "Stop"

try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
    # Ignore console encoding error in non-interactive hosts
}

$RepoRoot = (Resolve-Path $PSScriptRoot).Path
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$RequirementsFile = Join-Path $RepoRoot "requirements.txt"
$QueueFile = Join-Path $RepoRoot "queue.json"
$QueueExample = Join-Path $RepoRoot "queue.example.json"
$EnvFile = Join-Path $RepoRoot ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
$BlueprintPath = Join-Path $RepoRoot "docs\automations_blueprint.json"

function Write-Section([string]$Title) {
    Write-Host ""
    Write-Host ("=== " + $Title + " ===") -ForegroundColor Cyan
}

function Write-Ok([string]$Msg) {
    Write-Host ("[OK]   " + $Msg) -ForegroundColor Green
}

function Write-Warn([string]$Msg) {
    Write-Host ("[WARN] " + $Msg) -ForegroundColor Yellow
}

function Write-Err([string]$Msg) {
    Write-Host ("[ERR]  " + $Msg) -ForegroundColor Red
}

function Get-PythonVersion([string]$ExePath, [string[]]$PrefixArgs = @()) {
    try {
        $args = @()
        $args += $PrefixArgs
        $args += @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')")
        $out = & $ExePath @args 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) {
            $verStr = ($out | Select-Object -First 1).ToString().Trim()
            if ($verStr -match '^(\d+)\.(\d+)\.(\d+)$') {
                return [PSCustomObject]@{
                    Major = [int]$matches[1]
                    Minor = [int]$matches[2]
                    Patch = [int]$matches[3]
                    Text  = $verStr
                }
            }
        }
    } catch {
        return $null
    }
    return $null
}

Write-Host "============================================================" -ForegroundColor Magenta
Write-Host "  TikTokAutoStudio - Portable One-Command Setup (Windows)" -ForegroundColor Magenta
Write-Host "  Thu muc cai dat: $RepoRoot" -ForegroundColor Magenta
Write-Host "============================================================" -ForegroundColor Magenta

# 1. Verify Python 3.10+
Write-Section "1. Kiem tra Python 3.10+ va FFmpeg/ffprobe"

$BasePythonExe = $null
$BasePythonPrefix = @()
$DetectedPyVer = $null

if (Test-Path $VenvPython) {
    $v = Get-PythonVersion -ExePath $VenvPython
    if ($v -and ($v.Major -gt 3 -or ($v.Major -eq 3 -and $v.Minor -ge 10))) {
        $BasePythonExe = $VenvPython
        $DetectedPyVer = $v.Text
        Write-Ok "Da co san .venv voi Python $DetectedPyVer"
    }
}

if (-not $BasePythonExe) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $v = Get-PythonVersion -ExePath $pyCmd.Source
        if ($v -and ($v.Major -gt 3 -or ($v.Major -eq 3 -and $v.Minor -ge 10))) {
            $BasePythonExe = $pyCmd.Source
            $DetectedPyVer = $v.Text
        }
    }
}

if (-not $BasePythonExe) {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $v = Get-PythonVersion -ExePath $pyLauncher.Source -PrefixArgs @("-3")
        if ($v -and ($v.Major -gt 3 -or ($v.Major -eq 3 -and $v.Minor -ge 10))) {
            $BasePythonExe = $pyLauncher.Source
            $BasePythonPrefix = @("-3")
            $DetectedPyVer = $v.Text
        }
    }
}

if (-not $BasePythonExe) {
    Write-Err "Khong tim thay Python 3.10 tro len trong PATH!"
    Write-Host "Hay cai Python 3.12 bang lenh sau, roi mo lai PowerShell va chay lai setup.bat:" -ForegroundColor Yellow
    Write-Host "  winget install Python.Python.3.12" -ForegroundColor White
    exit 1
} else {
    Write-Ok "Tim thay Python $DetectedPyVer ($BasePythonExe)"
}

# Verify FFmpeg & ffprobe
$FfmpegCmd = Get-Command ffmpeg -ErrorAction SilentlyContinue
$FfprobeCmd = Get-Command ffprobe -ErrorAction SilentlyContinue
$HasFfmpeg = ($null -ne $FfmpegCmd) -and ($null -ne $FfprobeCmd)

if ($HasFfmpeg) {
    $ffFirstLine = (& ffmpeg -version 2>$null | Select-Object -First 1)
    Write-Ok "FFmpeg & ffprobe san sang ($ffFirstLine)"
} else {
    Write-Warn "Chua tim thay ffmpeg hoac ffprobe trong PATH (can thiet de render video MP4)."
    Write-Host "  -> Cai nhanh bang winget:" -ForegroundColor Yellow
    Write-Host "     winget install Gyan.FFmpeg" -ForegroundColor White
    Write-Host "  -> Sau khi cai xong, dong va mo lai terminal de cap nhat PATH." -ForegroundColor Yellow
}

# 2. Create .venv and install requirements.txt
Write-Section "2. Khoi tao moi truong ao (.venv) va cai thu vien"

if (-not (Test-Path $VenvPython)) {
    Write-Host "Dang tao .venv tai $VenvDir ..."
    $venvArgs = @()
    $venvArgs += $BasePythonPrefix
    $venvArgs += @("-m", "venv", $VenvDir)
    & $BasePythonExe @venvArgs
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPython)) {
        Write-Err "Khong the tao .venv. Kiem tra lai quyen thu muc hoac cai dat Python."
        exit 1
    }
    Write-Ok "Da tao .venv thanh cong."
} else {
    Write-Ok "Giu nguyen .venv hien co: $VenvDir"
}

if (-not $SkipPip) {
    if (Test-Path $RequirementsFile) {
        Write-Host "Dang cai dat/dong bo cac goi trong requirements.txt ..."
        & $VenvPython -m pip install -r $RequirementsFile --disable-pip-version-check --quiet
        if ($LASTEXITCODE -ne 0) {
            Write-Err "Cai dat requirements.txt that bai (exit code $LASTEXITCODE)."
            exit 1
        }
        Write-Ok "Da cai dat day du thu vien Python tu requirements.txt."
    } else {
        Write-Warn "Khong tim thay requirements.txt."
    }
} else {
    Write-Warn "Bo qua buoc pip install do co co -SkipPip."
}

# 3. Runtime folders, queue.json, .env
Write-Section "3. Khoi tao thu muc runtime va file cau hinh cuc bo"

$RuntimeDirs = @(
    (Join-Path $RepoRoot "inbox"),
    (Join-Path $RepoRoot "inbox\_done"),
    (Join-Path $RepoRoot "jobs"),
    (Join-Path $RepoRoot "assets\bgm")
)

foreach ($dir in $RuntimeDirs) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Write-Ok "Da tao thu muc: $dir"
    } else {
        Write-Ok "Thu muc da ton tai: $dir"
    }
}

if (-not (Test-Path $QueueFile)) {
    if (Test-Path $QueueExample) {
        Copy-Item $QueueExample $QueueFile
        Write-Ok "Da khoi tao queue.json tu queue.example.json."
    } else {
        Set-Content -Path $QueueFile -Value "[]" -Encoding UTF8
        Write-Ok "Da khoi tao queue.json rong ([])."
    }
} else {
    Write-Ok "Giu nguyen queue.json hien co (khong ghi de lich dang)."
}

if (-not (Test-Path $EnvFile)) {
    if (Test-Path $EnvExample) {
        Copy-Item $EnvExample $EnvFile
        Write-Ok "Da tao .env tu .env.example (nho dien TikTok API key/token)."
    } else {
        Write-Warn "Khong tim thay .env.example."
    }
} else {
    Write-Ok "Giu nguyen .env hien co (khong ghi de credentials)."
}

# Optional local git sslBackend config on Windows
$GitCmd = Get-Command git -ErrorAction SilentlyContinue
if ($GitCmd -and (Test-Path (Join-Path $RepoRoot ".git"))) {
    try {
        $currentBackend = (& git -C $RepoRoot config --local --get http.sslBackend 2>$null)
        if (-not $currentBackend) {
            & git -C $RepoRoot config --local http.sslBackend openssl 2>$null
            Write-Ok "Da cau hinh git cuc bo http.sslBackend=openssl (tranh loi schannel tren Windows)."
        }
    } catch {
        # Non-fatal
    }
}

# 4. Health check
Write-Section "4. Kiem tra suc khoe he thong (Health Check)"

$helpOut = & $VenvPython (Join-Path $RepoRoot "cli.py") --help 2>&1
if ($LASTEXITCODE -ne 0) {
    Write-Err "cli.py --help that bai!"
    Write-Host ($helpOut | Out-String)
    exit 1
}
Write-Ok "cli.py --help PASS."

& $VenvPython -m py_compile (Join-Path $RepoRoot "cli.py") (Join-Path $RepoRoot "precheck_due.py")
if ($LASTEXITCODE -ne 0) {
    Write-Err "Kiem tra cu phap cli.py / precheck_due.py that bai!"
    exit 1
}
Write-Ok "Kiem tra cu phap cli.py va precheck_due.py PASS."

& $VenvPython (Join-Path $RepoRoot "precheck_due.py") 2>$null
if ($LASTEXITCODE -eq 0) {
    Write-Ok "precheck_due.py hoat dong tot (hien co job den han dang)."
} elseif ($LASTEXITCODE -eq 1) {
    Write-Ok "precheck_due.py hoat dong tot (hien chua co job den han dang)."
} else {
    Write-Warn "precheck_due.py tra ve ma $LASTEXITCODE (kiem tra dinh dang queue.json)."
}

# 5. Optional: Install skill & rules into Orca BotHome
if ($BotHome) {
    Write-Section "5a. Cai dat Skill va Creative Rules vao BotHome"
    $targetSkillDir = Join-Path $BotHome "skills\tiktok-product-video"
    $targetMemoryDir = Join-Path $BotHome "memory"
    New-Item -ItemType Directory -Path $targetSkillDir -Force | Out-Null
    New-Item -ItemType Directory -Path $targetMemoryDir -Force | Out-Null

    $srcSkill = Join-Path $RepoRoot "skills\tiktok-product-video\SKILL.md"
    $srcRules = Join-Path $RepoRoot "docs\tiktok_creative_rules.md"

    if (Test-Path $srcSkill) {
        $skillContent = Get-Content -Path $srcSkill -Raw -Encoding UTF8
        $skillContent = $skillContent.Replace("<REPO_ROOT>", $RepoRoot)
        [System.IO.File]::WriteAllText((Join-Path $targetSkillDir "SKILL.md"), $skillContent, [System.Text.UTF8Encoding]::new($false))
        Write-Ok "Da cai SKILL.md vao $targetSkillDir\SKILL.md"
    }
    if (Test-Path $srcRules) {
        Copy-Item $srcRules (Join-Path $targetMemoryDir "tiktok_creative_rules.md") -Force
        Write-Ok "Da cai tiktok_creative_rules.md vao $targetMemoryDir\tiktok_creative_rules.md"
    }
}

# 5. Build portable Orca Automations commands (auto-filled with current RepoRoot)
Write-Section "5. Lenh Orca Automations (da tu dong dien duong dan may nay)"

$DisplayBot = if ($BotName) { $BotName } else { "<TEN_BOT_ORCA>" }
$Automations = @()

if (Test-Path $BlueprintPath) {
    $blueprint = Get-Content -Path $BlueprintPath -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($auto in $blueprint.automations) {
        $promptResolved = $auto.prompt.Replace("<REPO_ROOT>", $RepoRoot)
        $precheckResolved = if ($auto.precheck) { $auto.precheck.Replace("<REPO_ROOT>", $RepoRoot) } else { $null }
        $Automations += [PSCustomObject]@{
            Name            = $auto.name
            Trigger         = $auto.trigger
            Timezone        = $auto.timezone
            RunsIn          = $auto.runs_in
            ResultsTo       = $auto.results_to
            Precheck        = $precheckResolved
            PrecheckTimeout = $auto.precheck_timeout_seconds
            Prompt          = $promptResolved
        }
    }
}

foreach ($a in $Automations) {
    $escapedPrompt = $a.Prompt.Replace('"', '\"')
    Write-Host ""
    Write-Host ("# Automation: " + $a.Name) -ForegroundColor Yellow
    $cmdLine = "orca automations create --name `"$($a.Name)`" --bot `"$DisplayBot`" --trigger `"$($a.Trigger)`" --timezone `"$($a.Timezone)`" --runs-in $($a.RunsIn) --results-to $($a.ResultsTo)"
    if ($a.Precheck) {
        $cmdLine += " --precheck `"$($a.Precheck)`" --precheck-timeout $($a.PrecheckTimeout)"
    }
    $cmdLine += " --prompt `"$escapedPrompt`""
    Write-Host $cmdLine -ForegroundColor Gray
}

if ($InstallOrcaAutomations) {
    Write-Section "Dang cai dat 2 Orca Automations"
    $OrcaCmd = Get-Command orca -ErrorAction SilentlyContinue
    if (-not $OrcaCmd) {
        Write-Warn "Khong tim thay lenh 'orca' trong PATH. Hay cai Orca truoc roi copy-paste 2 lenh o tren."
    } elseif (-not $BotName) {
        Write-Warn "Thieu tham so -BotName. Hay chay lai: .\setup.ps1 -InstallOrcaAutomations -BotName `"<ten-bot>`""
    } else {
        foreach ($a in $Automations) {
            $orcaArgs = @(
                "automations", "create",
                "--name", $a.Name,
                "--bot", $BotName,
                "--trigger", $a.Trigger,
                "--timezone", $a.Timezone,
                "--runs-in", $a.RunsIn,
                "--results-to", $a.ResultsTo
            )
            if ($a.Precheck) {
                $orcaArgs += @("--precheck", $a.Precheck, "--precheck-timeout", "$($a.PrecheckTimeout)")
            }
            $orcaArgs += @("--prompt", $a.Prompt)
            Write-Host "Dang tao automation: $($a.Name) ..."
            & orca @orcaArgs
            if ($LASTEXITCODE -eq 0) {
                Write-Ok "Da tao thanh cong automation: $($a.Name)"
            } else {
                Write-Warn "Tao automation '$($a.Name)' tra ve exit code $LASTEXITCODE."
            }
        }
    }
}

# 7. Vietnamese Summary of Next Steps
Write-Section "HOAN TAT CAI DAT - CAC BUOC TIEP THEO"
Write-Host "1. Cau hinh TikTok Open API trong file .env:" -ForegroundColor White
Write-Host "   - Dan file .env tu may cu sang $EnvFile (KHONG bao gio commit len Git)," -ForegroundColor Gray
Write-Host "   - Hoac dien TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET roi chay:" -ForegroundColor Gray
Write-Host "     .\.venv\Scripts\python.exe cli.py tiktok-auth-url" -ForegroundColor Cyan
Write-Host "     .\.venv\Scripts\python.exe cli.py tiktok-exchange-code --code `"<MA_CODE>`"" -ForegroundColor Cyan
Write-Host ""
Write-Host "2. Bat dau san xuat video tu dong:" -ForegroundColor White
Write-Host "   - Tha thu muc san pham (anh + link.txt) vao: $RepoRoot\inbox\" -ForegroundColor Gray
Write-Host "   - Hoac mo thu muc $RepoRoot bang Orca / Antigravity / Claude Code / Cursor:" -ForegroundColor Gray
Write-Host "     AI se tu dong doc AGENTS.md, CLAUDE.md, skills/tiktok-product-video/SKILL.md va docs/tiktok_creative_rules.md" -ForegroundColor Gray
Write-Host "     (khong can giai thich lai bat ky luat dung video nao!)." -ForegroundColor Gray
Write-Host ""
Write-Host "3. (Tuy chon) Cai 2 lich tu dong Orca & copy Skill vao Bot:" -ForegroundColor White
Write-Host "   .\setup.ps1 -InstallOrcaAutomations -BotName `"<ten-bot>`" -BotHome `"$env:USERPROFILE\.orca\bots\<ten-bot>`"" -ForegroundColor Cyan
if (-not $HasFfmpeg) {
    Write-Host ""
    Write-Warn "NHO CAI FFMPEG TRUOC KHI RENDER VIDEO: winget install Gyan.FFmpeg"
}
Write-Host ""
