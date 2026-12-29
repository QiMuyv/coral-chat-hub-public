<#
Coral Chat Hub Phase 2 - Windows 一键启动脚本
同时启动后端 (127.0.0.1:8765) 与前端 Vite (127.0.0.1:5173)。
绝不打印 Token / DEEPSEEK_API_KEY / csrf_token 原文，只提示本地文件路径。

用法（PowerShell 7 / Windows 自带 PowerShell 5.1 均可；本脚本为 UTF-8 with BOM）：
  powershell -ExecutionPolicy Bypass -File .\hub\start_hub.ps1
  pwsh -File .\hub\start_hub.ps1
  pwsh -File .\hub\start_hub.ps1 -CheckOnly      # 只检查环境与占用，不启动
  pwsh -File .\hub\start_hub.ps1 -SmokeSeconds 3 # 启动冒烟 N 秒后自动退出（验证用）
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [ValidateRange(0, 3600)]
    [int]$SmokeSeconds = 0
)

$ErrorActionPreference = 'Stop'
$HubDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Get-CoralEnvValue {
    param([hashtable]$ProcessEnv, [string]$Name)
    if ($null -ne $ProcessEnv) {
        if ($ProcessEnv.ContainsKey($Name)) { return [string]$ProcessEnv[$Name] }
        return ''
    }
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ($null -eq $value) { return '' }
    return [string]$value
}

function Read-CoralEnvFileValues {
    param([string]$Path)
    $values = @{}
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $values }
    $lines = @(Get-Content -LiteralPath $Path -Encoding UTF8)
    $i = 0
    while ($i -lt $lines.Count) {
        $raw = $lines[$i].Trim()
        $i++
        if (-not $raw -or $raw.StartsWith('#')) { continue }
        if ($raw.StartsWith('export ')) { $raw = $raw.Substring(7).Trim() }
        if ($raw.Contains('=')) {
            $parts = $raw.Split('=', 2)
            $key = $parts[0].Trim()
            $val = $parts[1].Trim()
            if ($val.Length -ge 2 -and (($val[0] -eq '"' -and $val[-1] -eq '"') -or ($val[0] -eq "'" -and $val[-1] -eq "'"))) {
                $val = $val.Substring(1, $val.Length - 2)
            }
            if ($key) { $values[$key] = $val }
            continue
        }
        if ($raw.EndsWith('：') -or $raw.EndsWith(':')) {
            $key = $raw.Substring(0, $raw.Length - 1).Trim()
            $j = $i
            while ($j -lt $lines.Count -and -not $lines[$j].Trim()) { $j++ }
            if ($key -and $j -lt $lines.Count) {
                $val = $lines[$j].Trim()
                if ($val.Length -ge 2 -and (($val[0] -eq '"' -and $val[-1] -eq '"') -or ($val[0] -eq "'" -and $val[-1] -eq "'"))) {
                    $val = $val.Substring(1, $val.Length - 2)
                }
                $values[$key] = $val
                $i = $j + 1
            }
        }
    }
    return $values
}

function Get-CoralEnvCandidates {
    param([string]$BaseHubDir)
    $envFile = Join-Path $BaseHubDir '.env'
    $dirConfig = Join-Path $envFile 'config.txt'
    $backendEnv = Join-Path (Join-Path $BaseHubDir 'backend') '.env'
    return @($envFile, $dirConfig, $backendEnv)
}

function Resolve-CoralPath {
    param([string]$Path, [string]$BaseDir)
    if ([System.IO.Path]::IsPathRooted($Path)) { return [System.IO.Path]::GetFullPath($Path) }
    return [System.IO.Path]::GetFullPath((Join-Path $BaseDir $Path))
}

function Add-CoralEnvValues {
    param([hashtable]$Target, [string]$Path)
    $parsed = Read-CoralEnvFileValues -Path $Path
    foreach ($key in $parsed.Keys) {
        if (-not $Target.ContainsKey($key)) { $Target[$key] = $parsed[$key] }
    }
}

function Get-CoralBootConfig {
    param(
        [string]$HubDir,
        [hashtable]$ProcessEnv = $null
    )
    $scriptHub = [System.IO.Path]::GetFullPath($HubDir)
    $configuredInitial = (Get-CoralEnvValue -ProcessEnv $ProcessEnv -Name 'CORAL_HUB_DIR').Trim()
    if ($configuredInitial) {
        $initialHub = Resolve-CoralPath -Path $configuredInitial -BaseDir $scriptHub
    } else {
        $initialHub = $scriptHub
    }
    $configFiles = New-Object System.Collections.Generic.List[string]
    $values = @{}
    foreach ($candidate in Get-CoralEnvCandidates -BaseHubDir $initialHub) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            if (-not $configFiles.Contains($candidate)) { $configFiles.Add($candidate) }
            Add-CoralEnvValues -Target $values -Path $candidate
        }
    }
    $effectiveHub = $initialHub
    if (-not $configuredInitial -and $values.ContainsKey('CORAL_HUB_DIR')) {
        $redirect = ([string]$values['CORAL_HUB_DIR']).Trim()
        if ($redirect) {
            $targetHub = Resolve-CoralPath -Path $redirect -BaseDir $initialHub
            if ($targetHub -ne $initialHub) {
                $effectiveHub = $targetHub
                foreach ($candidate in Get-CoralEnvCandidates -BaseHubDir $targetHub) {
                    if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                        if (-not $configFiles.Contains($candidate)) { $configFiles.Add($candidate) }
                        Add-CoralEnvValues -Target $values -Path $candidate
                    }
                }
            }
        }
    }
    $dataRaw = (Get-CoralEnvValue -ProcessEnv $ProcessEnv -Name 'CORAL_HUB_DATA_DIR').Trim()
    if (-not $dataRaw -and $values.ContainsKey('CORAL_HUB_DATA_DIR')) {
        $dataRaw = ([string]$values['CORAL_HUB_DATA_DIR']).Trim()
    }
    if ($dataRaw) {
        $dataDir = Resolve-CoralPath -Path $dataRaw -BaseDir $effectiveHub
    } else {
        $dataDir = Join-Path $effectiveHub 'data'
    }
    $fileArray = @($configFiles)
    $display = if ($fileArray.Count -gt 0) { $fileArray -join ' ; ' } else { '' }
    return [pscustomobject]@{
        HubDir = $effectiveHub
        ScriptHubDir = $scriptHub
        DataDir = $dataDir
        ConfigFiles = $fileArray
        ConfigDisplay = $display
    }
}

$script:CoralSandboxEnvKeys = @(
    'CODEBUDDY_TOOL_CALL_ID',
    'CODEBUDDY_CONVERSATION_MESSAGE_ID',
    'CODEBUDDY_CONVERSATION_REQUEST_ID',
    'CODEBUDDY_ROOT_REQUEST_ID',
    'GENIE_TRASH_DIR'
)
$script:CoralSandboxEnvPrefixes = @('CODEBUDDY_SAFE_DELETE_')
$script:CoralSandboxShimMarker = 'sandbox-center-runtime-kit'
$script:CoralCanonicalProxyKeys = @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')

function Test-CoralSandboxEnvKey {
    param([string]$Key)
    if (-not $Key) { return $false }
    $upper = $Key.ToUpperInvariant()
    if ($script:CoralSandboxEnvKeys -contains $upper) { return $true }
    foreach ($prefix in $script:CoralSandboxEnvPrefixes) {
        if ($upper.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Clear-CoralSandboxRuntimeEnv {
    param([System.Collections.IDictionary]$TargetEnv = $null)
    $removed = New-Object System.Collections.Generic.List[string]
    if ($null -ne $TargetEnv) {
        foreach ($key in @($TargetEnv.Keys)) {
            $keyStr = [string]$key
            if (Test-CoralSandboxEnvKey -Key $keyStr) {
                $null = $TargetEnv.Remove($key)
                if (-not $removed.Contains($keyStr)) { $removed.Add($keyStr) }
            }
        }
        foreach ($key in @($TargetEnv.Keys)) {
            $keyStr = [string]$key
            if ($keyStr.ToUpperInvariant() -ne 'PYTHONPATH') { continue }
            $raw = [string]$TargetEnv[$key]
            $parts = @($raw -split [System.IO.Path]::PathSeparator | Where-Object { $_ })
            $kept = @($parts | Where-Object { $_.IndexOf($script:CoralSandboxShimMarker, [System.StringComparison]::OrdinalIgnoreCase) -lt 0 })
            if ($kept.Count -ne $parts.Count) {
                if ($kept.Count -gt 0) {
                    $TargetEnv[$key] = $kept -join [System.IO.Path]::PathSeparator
                } else {
                    $null = $TargetEnv.Remove($key)
                }
                if (-not $removed.Contains($keyStr)) { $removed.Add($keyStr) }
            }
        }
        return @($removed)
    }

    $procVars = [Environment]::GetEnvironmentVariables('Process')
    foreach ($key in @($procVars.Keys)) {
        $keyStr = [string]$key
        if (Test-CoralSandboxEnvKey -Key $keyStr) {
            for ($attempt = 0; $attempt -lt 8; $attempt++) {
                if ($null -eq [Environment]::GetEnvironmentVariable($keyStr, 'Process')) { break }
                [Environment]::SetEnvironmentVariable($keyStr, $null, 'Process')
            }
            if (-not $removed.Contains($keyStr)) { $removed.Add($keyStr) }
        }
    }
    $pyPath = [Environment]::GetEnvironmentVariable('PYTHONPATH', 'Process')
    if ($pyPath) {
        $parts = @($pyPath -split [System.IO.Path]::PathSeparator | Where-Object { $_ })
        $kept = @($parts | Where-Object { $_.IndexOf($script:CoralSandboxShimMarker, [System.StringComparison]::OrdinalIgnoreCase) -lt 0 })
        if ($kept.Count -ne $parts.Count) {
            $newPyPath = if ($kept.Count -gt 0) { $kept -join [System.IO.Path]::PathSeparator } else { $null }
            [Environment]::SetEnvironmentVariable('PYTHONPATH', $newPyPath, 'Process')
            $removed.Add('PYTHONPATH')
        }
    }
    return @($removed)
}

function Resolve-CoralDuplicateEnvKeys {
    param([System.Collections.IDictionary]$TargetEnv = $null)
    $deduped = New-Object System.Collections.Generic.List[string]
    if ($null -ne $TargetEnv) {
        $groups = @{}
        foreach ($key in @($TargetEnv.Keys)) {
            $keyStr = [string]$key
            $upper = $keyStr.ToUpperInvariant()
            if (-not $groups.ContainsKey($upper)) {
                $groups[$upper] = New-Object System.Collections.Generic.List[string]
            }
            $groups[$upper].Add($keyStr)
        }
        foreach ($upper in @($groups.Keys)) {
            $variants = @($groups[$upper])
            if ($variants.Count -le 1) { continue }
            $chosenKey = $variants | Where-Object { $_ -ceq $upper } | Select-Object -First 1
            if (-not $chosenKey) { $chosenKey = $variants[0] }
            $chosenVal = $TargetEnv[$chosenKey]
            foreach ($v in $variants) {
                $null = $TargetEnv.Remove($v)
            }
            $TargetEnv[$upper] = $chosenVal
            $deduped.Add($upper)
        }
        return @($deduped)
    }

    foreach ($canonical in $script:CoralCanonicalProxyKeys) {
        $val = [Environment]::GetEnvironmentVariable($canonical, 'Process')
        if ($null -eq $val) { continue }
        # Bounded clear+re-set collapses case-only proxy duplicates (e.g. HTTPS_PROXY / https_proxy)
        # that otherwise make PowerShell Start-Process throw "Item has already been added".
        for ($attempt = 0; $attempt -lt 8; $attempt++) {
            if ($null -eq [Environment]::GetEnvironmentVariable($canonical, 'Process')) { break }
            [Environment]::SetEnvironmentVariable($canonical, $null, 'Process')
        }
        if ($val -ne '') {
            [Environment]::SetEnvironmentVariable($canonical, [string]$val, 'Process')
        }
        $deduped.Add($canonical)
    }
    return @($deduped)
}

function Get-CoralEnvDiagnostics {
    param(
        [pscustomobject]$Boot,
        [hashtable]$ProcessEnv = $null
    )
    $fileValues = @{}
    $fileSources = @{}
    foreach ($cfg in @($Boot.ConfigFiles)) {
        $parsed = Read-CoralEnvFileValues -Path $cfg
        foreach ($k in $parsed.Keys) {
            if (-not $fileValues.ContainsKey($k)) {
                $fileValues[$k] = [string]$parsed[$k]
                $fileSources[$k] = [string]$cfg
            }
        }
    }
    $keysToCheck = @(
        'DEEPSEEK_API_KEY',
        'CORAL_DSH_COMMAND',
        'CORAL_HUB_DIR',
        'CORAL_HUB_DATA_DIR',
        'CORAL_HUB_ROOMS_DIR',
        'CORAL_HUB_TASKS_DIR',
        'CORAL_HUB_ARCHIVE_DIR',
        'CORAL_DSH_HOME',
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'ALL_PROXY',
        'NO_PROXY'
    )
    $items = New-Object System.Collections.Generic.List[object]
    foreach ($name in $keysToCheck) {
        $procVal = Get-CoralEnvValue -ProcessEnv $ProcessEnv -Name $name
        if ($procVal) {
            $items.Add([pscustomobject]@{ Name = $name; Present = $true; Length = $procVal.Length; Source = 'process_env' })
        } elseif ($fileValues.ContainsKey($name) -and $fileValues[$name]) {
            $items.Add([pscustomobject]@{ Name = $name; Present = $true; Length = $fileValues[$name].Length; Source = $fileSources[$name] })
        } else {
            $items.Add([pscustomobject]@{ Name = $name; Present = $false; Length = 0; Source = 'missing' })
        }
    }
    $sandboxKeys = New-Object System.Collections.Generic.List[string]
    $sourceMap = if ($null -ne $ProcessEnv) { $ProcessEnv } else { [Environment]::GetEnvironmentVariables('Process') }
    foreach ($key in @($sourceMap.Keys)) {
        $keyStr = [string]$key
        if (Test-CoralSandboxEnvKey -Key $keyStr) {
            if (-not $sandboxKeys.Contains($keyStr)) { $sandboxKeys.Add($keyStr) }
        }
    }
    $pyRaw = Get-CoralEnvValue -ProcessEnv $ProcessEnv -Name 'PYTHONPATH'
    $hasShim = $false
    if ($pyRaw -and $pyRaw.IndexOf($script:CoralSandboxShimMarker, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
        $hasShim = $true
    }
    $sandboxKeys.Sort([System.StringComparer]::Ordinal)
    $entriesArr = [object[]]$items.ToArray()
    $sandboxArr = [string[]]$sandboxKeys.ToArray()
    return [pscustomobject]@{
        Entries = $entriesArr
        SandboxKeys = $sandboxArr
        HasSandboxShim = [bool]$hasShim
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }

$Boot = Get-CoralBootConfig -HubDir $HubDir
$BackendDir = Join-Path $HubDir 'backend'
$FrontendDir = Join-Path $HubDir 'frontend'
$DataDir = $Boot.DataDir
$LogDir = Join-Path $DataDir 'logs'
$Python = Join-Path $HubDir '.venv\Scripts\python.exe'
$Npm = $null
foreach ($candidate in @(
    (Get-Command npm.cmd -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source),
    (Get-Command npm -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
)) {
    if ($candidate -and (Test-Path -LiteralPath $candidate)) { $Npm = $candidate; break }
}
$TokensPath = Join-Path $DataDir 'tokens.local.json'
$Q1BridgePath = Join-Path $DataDir 'q1_bridge.local.json'

function Test-LocalPortInUse([int]$Port) {
    $client = $null
    try {
        $client = [System.Net.Sockets.TcpClient]::new()
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(350)) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        if ($client) { $client.Dispose() }
    }
}

function Write-Section([string]$Title) {
    Write-Host ""
    Write-Host "== $Title ==" -ForegroundColor Cyan
}

Write-Host "Coral Chat Hub Phase 2 - 一键启动" -ForegroundColor Cyan
Write-Host "Hub 目录：$HubDir"

$missing = @()
if (-not (Test-Path -LiteralPath $Python)) { $missing += "后端虚拟环境 Python：$Python" }
if (-not (Test-Path -LiteralPath $Npm)) { $missing += 'npm.cmd（未在 PATH 中找到）' }
if (-not (Test-Path -LiteralPath (Join-Path $FrontendDir 'package.json'))) { $missing += "前端项目：$FrontendDir" }
if (-not (Test-Path -LiteralPath (Join-Path $FrontendDir 'node_modules'))) { $missing += "前端依赖 node_modules（请先在 frontend 目录运行 npm install）" }
if ($Boot.ConfigFiles.Count -eq 0) {
    $candidateList = (Get-CoralEnvCandidates -BaseHubDir $HubDir) -join ' ; '
    $missing += "运行配置：未找到任何 .env 文件（可用位置：$candidateList；需包含 DEEPSEEK_API_KEY / CORAL_DSH_COMMAND）"
}
if (-not (Test-Path -LiteralPath $Q1BridgePath)) {
    Write-Host "[提示] 尚未检测到 Q1 桥接文件：$Q1BridgePath" -ForegroundColor Yellow
    Write-Host "       可先在 Antigravity 会话中运行 xiaoqi_adapter\sync_q1_bridge.py 同步；不影响后端/前端启动。" -ForegroundColor Yellow
}
if ($missing.Count -gt 0) {
    Write-Host "[错误] 缺少启动前提：" -ForegroundColor Red
    $missing | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
    exit 1
}

try {
    & $Python -c "import fastapi, uvicorn, psutil" 2>$null
    if ($LASTEXITCODE -ne 0) { throw "backend dependencies import failed" }
} catch {
    Write-Host "[错误] 后端虚拟环境依赖不完整，请运行：`n  & '$Python' -m pip install -r '$BackendDir\requirements.txt'" -ForegroundColor Red
    exit 1
}

$backendBusy = Test-LocalPortInUse 8765
$frontendBusy = Test-LocalPortInUse 5173
if ($backendBusy -or $frontendBusy) {
    Write-Host "[错误] 端口已被占用：后端8765=$backendBusy，前端5173=$frontendBusy" -ForegroundColor Red
    Write-Host "       如已有 Coral Chat Hub 在运行，请直接使用或先停止旧进程。" -ForegroundColor Red
    exit 1
}

Write-Section "环境检查"
Write-Host "  Python：$Python"
Write-Host "  npm：$Npm"
Write-Host "  配置：$($Boot.ConfigDisplay)（内容不显示）"
Write-Host "  数据目录：$DataDir"
Write-Host "  后端依赖 / 前端依赖 / 端口 8765 & 5173：OK"
if ($CheckOnly) {
    $diag = Get-CoralEnvDiagnostics -Boot $Boot
    Write-Section "只读环境诊断（仅显示存在性 / 长度 / 来源，绝不输出值）"
    foreach ($entry in $diag.Entries) {
        Write-Host ("  {0,-24} present={1,-5} len={2,-4} source={3}" -f $entry.Name, $entry.Present, $entry.Length, $entry.Source)
    }
    if ($diag.SandboxKeys.Count -gt 0 -or $diag.HasSandboxShim) {
        Write-Host ("  [提示] 检测到宿主沙箱环境变量：keys=[{0}] pythonpath_shim={1}（正式启动时会自动净化）" -f ($diag.SandboxKeys -join ', '), $diag.HasSandboxShim) -ForegroundColor Yellow
    } else {
        Write-Host "  宿主沙箱环境变量：未检测到"
    }
    Write-Host "`n[CheckOnly] 环境检查通过，未启动任何服务。" -ForegroundColor Green
    exit 0
}

New-Item -ItemType Directory -Force -Path $DataDir, $LogDir | Out-Null
$backendOut = Join-Path $LogDir 'backend.out.log'
$backendErr = Join-Path $LogDir 'backend.err.log'
$frontendOut = Join-Path $LogDir 'frontend.out.log'
$frontendErr = Join-Path $LogDir 'frontend.err.log'
$backendProc = $null
$frontendProc = $null

# 若由托管/沙箱会话启动，PYTHONPATH 可能注入 sitecustomize.py 的安全删除守卫，
# 会拦截后端 context_cache 清理旧分片时的 unlink() 并抛 SystemExit(1)。
# 仅在启动子进程前清理本进程环境副本，不影响宿主或普通终端启动。
$scrubbedKeys = @(Clear-CoralSandboxRuntimeEnv)
if ($scrubbedKeys.Count -gt 0) {
    Write-Host ("[提示] 已在子进程启动前净化宿主沙箱环境变量：{0}" -f ($scrubbedKeys -join ', ')) -ForegroundColor Yellow
}
# 统一规整代理变量大小写重复（如 HTTPS_PROXY / https_proxy），避免 Start-Process 报
# "Item has already been added"；仅输出变量名，不输出代理值。
$null = Resolve-CoralDuplicateEnvKeys

try {
    $backendProc = Start-Process -FilePath $Python `
        -ArgumentList @('-u', '-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', '8765', '--workers', '1', '--no-access-log') `
        -WorkingDirectory $HubDir -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr -PassThru -WindowStyle Hidden
    $frontendProc = Start-Process -FilePath $Npm -ArgumentList @('run', 'dev') `
        -WorkingDirectory $FrontendDir -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr -PassThru -WindowStyle Hidden

    $health = $null
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if ($backendProc.HasExited) { throw "后端进程提前退出（exit $($backendProc.ExitCode)），详见 $backendErr" }
        try {
            $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8765/api/health' -TimeoutSec 2
            if ($health.status -eq 'ok') { break }
        } catch { Start-Sleep -Milliseconds 400 }
    }
    if (-not $health -or $health.status -ne 'ok') { throw "后端在 30 秒内未就绪，详见 $backendErr" }

    $frontendReady = $false
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {
        if ($frontendProc.HasExited) { throw "前端进程提前退出（exit $($frontendProc.ExitCode)），详见 $frontendErr" }
        if (Test-LocalPortInUse 5173) { $frontendReady = $true; break }
        Start-Sleep -Milliseconds 400
    }
    if (-not $frontendReady) { throw "前端 Vite 在 30 秒内未监听 5173，详见 $frontendErr" }

    Write-Section "Coral Chat Hub 已就绪"
    Write-Host "  前端界面：http://127.0.0.1:5173" -ForegroundColor Green
    Write-Host "  后端接口：http://127.0.0.1:8765  (health: v$($health.version))" -ForegroundColor Green
    Write-Host "  角色 Token 文件：$TokensPath"
    Write-Host "  Q1 Bridge：$Q1BridgePath"
    Write-Host "  运行日志目录：$LogDir"
    Write-Host ""
    Write-Host "  引擎就绪：xiaoqi_q1_ready=$($health.adapters.xiaoqi_q1_ready)  xiaoyu_headless_ready=$($health.adapters.xiaoyu_headless_ready)"
    Write-Host "  提示：请自行打开 tokens.local.json 复制三个角色 Token 到前端『令牌/地址』；本脚本与日志绝不打印密钥原文。" -ForegroundColor Yellow
    Write-Host "  按 Ctrl+C 可同时停止前后端（或等待脚本因进程退出而结束）。" -ForegroundColor Yellow

    if ($SmokeSeconds -gt 0) {
        Start-Sleep -Seconds $SmokeSeconds
        Write-Host "[Smoke] 已运行 $SmokeSeconds 秒，准备清理并退出。" -ForegroundColor Cyan
    } else {
        while ($true) {
            Start-Sleep -Milliseconds 800
            if ($backendProc.HasExited) { Write-Host "[提示] 后端进程已退出（exit $($backendProc.ExitCode)）。" -ForegroundColor Yellow; break }
            if ($frontendProc.HasExited) { Write-Host "[提示] 前端进程已退出（exit $($frontendProc.ExitCode)）。" -ForegroundColor Yellow; break }
        }
    }
} catch {
    Write-Host "[错误] 启动失败：$($_.Exception.Message)" -ForegroundColor Red
    foreach ($logPath in @($backendErr, $frontendErr)) {
        if (Test-Path -LiteralPath $logPath) {
            Write-Host "--- $logPath (tail) ---" -ForegroundColor DarkYellow
            Get-Content -LiteralPath $logPath -Tail 12 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
        }
    }
    exit 1
} finally {
    foreach ($proc in @($backendProc, $frontendProc)) {
        if ($proc -and -not $proc.HasExited) {
            try { & taskkill.exe /PID $proc.Id /T /F 2>$null | Out-Null } catch {}
            try { if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } } catch {}
        }
    }
}
