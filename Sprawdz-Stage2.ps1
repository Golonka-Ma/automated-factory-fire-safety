#Requires -Version 5.1
# Uruchom w katalogu projektu zawierającym pyproject.toml.
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = (Get-Location).ProviderPath
foreach ($file in 'pyproject.toml','uv.lock','docker-compose.yaml','config/llm.yaml','tests/integration/test_llm_zone_smoke.py','tests/integration/test_bench_batch.py') {
    if (-not (Test-Path -LiteralPath (Join-Path $root $file) -PathType Leaf)) {
        throw "Brakuje $file. Uruchom skrypt w katalogu projektu z wdrożeniem Stage 2."
    }
}

$started = Get-Date
$runId = $started.ToString('yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,8)
$reports = Join-Path $root 'results/weryfikacja-RTX'
$outDir = Join-Path $reports $runId
$null = [IO.Directory]::CreateDirectory($outDir)
$summary = Join-Path $outDir 'podsumowanie.txt'
$baseline = Join-Path $root 'results/det-baseline'
$snapshot = Join-Path $outDir 'det-baseline'
$stages = [ordered]@{}
$details = New-Object 'System.Collections.Generic.List[string]'
$toStop = @()
$previouslyLoaded = @()
$lock = $null
$baseReady = $false
$env:PYTHONUTF8 = '1'
$env:PYTHONUNBUFFERED = '1'
$env:PYTEST_ADDOPTS = ''
$env:MQTT_HOST = '127.0.0.1'
$env:MQTT_PORT = '1883'
$env:DECISION_ENGINE = 'deterministic'
$env:CONFIG_DIR = Join-Path $root 'config'
$env:OLLAMA_BASE_URL = 'http://127.0.0.1:11434'
$env:OLLAMA_HOST = $env:OLLAMA_BASE_URL
$env:LLM_PROVIDER = 'ollama'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Invoke-Logged([string]$id, [string]$program, [string[]]$argv, [switch]$AllowFailure) {
    $bin = (Get-Command $program -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $log = Join-Path $outDir "$id.log"
    Write-Host "[$id] $program $($argv -join ' ')"
    $writer = [IO.StreamWriter]::new($log, $true, [Text.UTF8Encoding]::new($false))
    try {
        $writer.AutoFlush = $true
        # PowerShell 5.1 opakowuje stderr programów natywnych w ErrorRecord.
        $ErrorActionPreference = 'Continue'
        & $bin @argv 2>&1 | ForEach-Object {
            $line = $_.ToString()
            $writer.WriteLine($line)
            Write-Host $line
        }
        $code = $LASTEXITCODE
    } finally { $writer.Dispose() }
    if ($code -ne 0 -and -not $AllowFailure) { throw "$program zwrócił kod $code. Log: $id.log" }
    return $code
}

function Invoke-Step([string]$name, [scriptblock]$action) {
    try {
        $result = & $action
        $stages[$name] = ('OK ' + ($result -join ' ')).TrimEnd()
        return $true
    } catch {
        $stages[$name] = "BŁĄD  $($_.Exception.Message)"
        Write-Host "[$name] $($stages[$name])" -ForegroundColor Yellow
        return $false
    }
}

function Read-Suite([string]$id, [string[]]$selection) {
    $xmlFile = Join-Path $outDir "$id.xml"
    $opts = @('run','--no-sync','pytest','-v','-rs','--color=no','-o','junit_logging=system-out',"--junitxml=$xmlFile")
    $code = Invoke-Logged $id uv ($opts + $selection) -AllowFailure
    if (-not (Test-Path -LiteralPath $xmlFile)) { throw "Brak raportu JUnit. Kod pytest $code. Zobacz $id.log." }
    $xml = [xml]::new()
    $xml.Load($xmlFile)
    $cases = @($xml.SelectNodes('//testcase'))
    $skips = @($xml.SelectNodes('//testcase/skipped')).Count
    $fails = @($xml.SelectNodes('//testcase/failure')).Count
    $errors = @($xml.SelectNodes('//testcase/error')).Count
    $passed = @($xml.SelectNodes('//testcase[not(failure or error or skipped)]')).Count
    $counts = "zaliczone=$passed, pominięte=$skips, niezaliczone=$fails, błędy=$errors"
    [pscustomobject]@{
        Cases = $cases; Counts = $counts
        OK = ($code -eq 0 -and $passed -gt 0 -and ($skips + $fails + $errors) -eq 0)
        Message = "$counts. Kod pytest $code. Zobacz $id.log."
    }
}

function Test-Suite([string]$id, [string[]]$selection) {
    $suite = Read-Suite $id $selection
    if (-not $suite.OK) { throw $suite.Message }
    return $suite.Counts
}

function Test-Services {
    $until = (Get-Date).AddSeconds(120)
    do {
        $client = [Net.Sockets.TcpClient]::new()
        try {
            $client.Connect('127.0.0.1',1883)
            $ui = Invoke-WebRequest 'http://127.0.0.1:1880/ui/index.html' -TimeoutSec 3 -UseBasicParsing
            if ($ui.StatusCode -eq 200) { return }
        } catch { Start-Sleep -Seconds 2 }
        finally { $client.Dispose() }
    } while ((Get-Date) -lt $until)
    throw 'Po 120 s Mosquitto na porcie 1883 lub panel Node-RED na porcie 1880 jest niedostępny.'
}

function Read-Baseline {
    $rows = @(Import-Csv -LiteralPath (Join-Path $baseline 'runs.csv') -Encoding UTF8)
    $expected = @{}
    foreach ($scenario in 'S0','S1','S2','S2-veto','S3','S4') {
        foreach ($seed in 1..10) { $expected["$scenario/$seed"] = $true }
    }
    $pass = 0
    $rejections = 0
    foreach ($row in $rows) {
        $key = "$($row.scenario_id)/$($row.seed)"
        if (-not $expected.ContainsKey($key)) { throw "Powtórzony lub nieoczekiwany scenariusz/seed: $key." }
        $expected.Remove($key)
        if ($row.passed -eq 'True') { $pass++ }
        if ($row.guard_rejections -notmatch '^\d+$') { throw "Brak liczby guard_rejections dla $key." }
        $rejections += [long]$row.guard_rejections
    }
    $stats = "$pass/60 zaliczonych, odrzucenia reguł ochronnych=$rejections, brakujące przebiegi=$($expected.Count)"
    if ($expected.Count -or $pass -ne 60 -or $rejections) { throw $stats }
    $logs = @(Get-Content -LiteralPath (Join-Path $baseline 'runs.txt') -Encoding UTF8 | Where-Object { $_.Trim() })
    if ($logs.Count -ne 60) { throw "$stats. runs.txt zawiera $($logs.Count) wpisów." }
    foreach ($path in $logs) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Brak śladu $path" }
    }
    Copy-Item -LiteralPath $baseline -Destination $snapshot -Recurse
    return $stats
}

function Read-Decisions([string]$size, [string]$tag) {
    $id = "qwen-$size"
    $suite = Read-Suite $id @('tests/integration/test_llm_zone_smoke.py')
    $recorded = @()
    foreach ($variant in 'replay','tools') {
        $name = "test_real_zone_decision[$variant]"
        $case = @($suite.Cases | Where-Object { $_.GetAttribute('name') -ceq $name })
        if ($case.Count -ne 1 -or $case[0].SelectSingleNode('./skipped|./error|./failure')) { continue }
        $stdout = $case[0].SelectSingleNode('./system-out')
        if (-not $stdout) { continue }
        $flag = if ($variant -eq 'tools') { 'True' } else { 'False' }
        $pattern = '(?m)^' + [regex]::Escape($tag) + " tools=$flag wall_s=([0-9.]+) (\{[^\r\n]*\})\s*$"
        $match = [regex]::Match($stdout.InnerText, $pattern)
        if (-not $match.Success) { continue }
        $proposal = ConvertFrom-Json -InputObject $match.Groups[2].Value
        $cmds = ConvertTo-Json -InputObject $proposal.commands -Depth 10 -Compress
        $mode = if ($variant -eq 'tools') { 'z narzędziami' } else { 'bez narzędzi' }
        $details.Add("Qwen $size ($mode, $($match.Groups[1].Value) s)  stan=$($proposal.next_state), komendy=$cmds")
        $details.Add("  Uzasadnienie: $($proposal.reason)")
        $recorded += $variant
    }
    if (-not $suite.OK -or $suite.Cases.Count -ne 2 -or $recorded.Count -ne 2) {
        throw "Odczytane decyzje $($recorded.Count)/2. $($suite.Message)"
    }
    return $suite.Counts
}

function Read-Replay([string]$size, [string]$tag) {
    $id = "replay-$size"
    $code = Invoke-Logged $id uv @('run','--no-sync','python','-m','firesafety.bench','replay',
        '--runs',$snapshot,'--agent','zone','--engine','langgraph','--scenarios','S1','--changes-only','--limit','1') -AllowFailure
    $marker = Select-String -LiteralPath (Join-Path $outDir "$id.log") -Encoding UTF8 -Pattern '^CSV: (.+)$' | Select-Object -Last 1
    if (-not $marker) { throw "Brak pliku replay. Kod $code. Zobacz $id.log." }
    $path = $marker.Matches[0].Groups[1].Value.Trim()
    $meta = Get-Content -LiteralPath (Join-Path (Split-Path -Parent $path) 'replay.meta.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $data = @(Import-Csv -LiteralPath $path -Encoding UTF8)
    if ($meta.model -cne $tag -or $data.Count -ne 1) { throw "Nieoczekiwany model lub liczba decyzji. Zobacz $id.log." }
    $row = $data[0]
    if ($code -ne 0 -or $row.valid -ne 'True' -or $row.error) { throw "Replay S1: $($row.error) (kod $code). Zobacz $id.log." }
    $details.Add("Replay Qwen $size / S1  przebieg=$($row.run_id), agent=$($row.agent_id), t=$($row.sim_time) s")
    $details.Add("  Stage 1=$($row.recorded), Qwen=$($row.replayed), zgodność=$($row.agree), czas=$($row.wall_ms) ms")
    return "1/1 poprawna decyzja, zgodność ze Stage 1=$($row.agree)"
}

$phaseNames = @('Python i uv','Ruff','Stage 1 / jednostkowe','Mosquitto i Node-RED','Stage 1 / integracyjne',
    'Stage 1 / długie','Stage 1 / baza 60 przebiegów','Zależności LangGraph','Testy LangGraph','RTX 5070 i Ollama')
foreach ($size in '7B','3B') {
    $phaseNames += @("Qwen $size / model","Qwen $size / decyzje","Qwen $size / GPU","Qwen $size / replay S1")
}
foreach ($phase in $phaseNames) { $stages[$phase] = 'NIE WYKONANO' }

try {
    try {
        $lock = [IO.File]::Open((Join-Path $reports '.run.lock'),'OpenOrCreate','ReadWrite','None')
    } catch { throw "Nie można zająć blokady w $reports. Sprawdź, czy trwa inne uruchomienie. $($_.Exception.Message)" }
    Write-Host "Raporty: $outDir"
    $py = Invoke-Step 'Python i uv' {
        $null = Invoke-Logged 'python' uv @('python','install','3.12')
        $null = Invoke-Logged 'sync-stage1' uv @('sync','--python','3.12','--locked','--group','dev')
    }
    if (-not $py) { throw 'Brak środowiska Pythona dla testów.' }
    $null = Invoke-Step 'Ruff' {
        $lint = Invoke-Logged 'ruff-check' uv @('run','--no-sync','ruff','check','.') -AllowFailure
        $format = Invoke-Logged 'ruff-format' uv @('run','--no-sync','ruff','format','--check','.') -AllowFailure
        if ($lint -ne 0 -or $format -ne 0) { throw "ruff check=$lint, format --check=$format. Zobacz ruff-*.log." }
    }
    $scope = @('--ignore-glob=*test_llm_*.py','-m')
    $null = Invoke-Step 'Stage 1 / jednostkowe' { Test-Suite 'stage1-unit' ($scope + 'not integration and not slow and not llm') }
    $compose = @('compose','--profile','ui')
    $infra = Invoke-Step 'Mosquitto i Node-RED' {
        $null = Invoke-Logged 'docker-ps' docker ($compose + @('ps','--services','--status','running'))
        $running = @(Get-Content -LiteralPath (Join-Path $outDir 'docker-ps.log') -Encoding UTF8)
        $busy = @('runtime','simulator','recorder' | Where-Object { $running -contains $_ })
        if ($busy.Count) { throw "Broker zajęty. Zatrzymaj usługi przed ponownym testem: docker compose stop $($busy -join ' ')" }
        $script:toStop = @('mosquitto','node-red' | Where-Object { $running -notcontains $_ })
        $null = Invoke-Logged 'docker-up' docker ($compose + @('up','-d','--no-recreate','mosquitto','node-red'))
        Test-Services
    }
    if ($infra) {
        $null = Invoke-Step 'Stage 1 / integracyjne' { Test-Suite 'stage1-integration' ($scope + 'integration and not slow and not llm') }
        $fresh = $false
        $null = Invoke-Step 'Stage 1 / długie' {
            if (Test-Path -LiteralPath $baseline) {
                $saved = Join-Path $outDir 'poprzedni-det-baseline'
                Move-Item -LiteralPath $baseline -Destination $saved
                $details.Add("Poprzednia baza: $saved")
            }
            $script:fresh = $true
            Test-Suite 'stage1-slow' ($scope + 'slow and not llm')
        }
        if ($fresh) { $baseReady = Invoke-Step 'Stage 1 / baza 60 przebiegów' { Read-Baseline } }
    }
    $llm = Invoke-Step 'Zależności LangGraph' {
        $null = Invoke-Logged 'sync-llm' uv @('sync','--python','3.12','--locked','--extra','llm','--group','dev')
        $null = Invoke-Logged 'uv-lock' uv @('lock','--check')
    }
    if ($llm) {
        $null = Invoke-Step 'Testy LangGraph' {
            Test-Suite 'langgraph' @('tests/unit/test_llm_zone_config.py','tests/unit/test_llm_graph.py')
        }
        $gpu = Invoke-Step 'RTX 5070 i Ollama' {
            $null = Invoke-Logged 'nvidia' nvidia-smi @('--query-gpu=name,driver_version,memory.total','--format=csv,noheader')
            $card = Select-String -LiteralPath (Join-Path $outDir 'nvidia.log') -Pattern 'RTX\s+5070\b' | Select-Object -First 1
            if (-not $card) { throw 'nvidia-smi nie wykrywa RTX 5070. Zobacz nvidia.log.' }
            $null = Invoke-Logged 'ollama-version' ollama @('--version')
            try { $null = Invoke-RestMethod "$env:OLLAMA_BASE_URL/api/tags" -TimeoutSec 5 }
            catch { throw "Uruchom aplikację Ollama na porcie 11434. $($_.Exception.Message)" }
            $resident = (Invoke-RestMethod "$env:OLLAMA_BASE_URL/api/ps" -TimeoutSec 5).models
            $script:previouslyLoaded = @($resident | ForEach-Object { $_.name })
            return $card.Line
        }
        if ($gpu) {
            foreach ($size in '7B','3B') {
                $tag = 'qwen2.5:' + $size.ToLowerInvariant() + '-instruct-q4_K_M'
                $env:LLM_MODEL = $tag
                $model = Invoke-Step "Qwen $size / model" {
                    $tags = (Invoke-RestMethod "$env:OLLAMA_BASE_URL/api/tags" -TimeoutSec 5).models
                    if (@($tags | Where-Object { $_.name -ceq $tag }).Count -eq 0) {
                        $null = Invoke-Logged "pull-$size" ollama @('pull',$tag)
                    }
                    return $tag
                }
                if (-not $model) { continue }
                try {
                    $null = Invoke-Step "Qwen $size / decyzje" { Read-Decisions $size $tag }
                    $null = Invoke-Step "Qwen $size / GPU" {
                        $models = (Invoke-RestMethod "$env:OLLAMA_BASE_URL/api/ps" -TimeoutSec 5).models
                        $active = $models | Where-Object { $_.name -ceq $tag } | Select-Object -First 1
                        if (-not $active -or [long]$active.size_vram -le 0) { throw 'Ollama nie potwierdziła użycia VRAM dla tego modelu.' }
                        return ('Ollama raportuje {0:N0} MiB w VRAM' -f ($active.size_vram / 1MB))
                    }
                    if ($baseReady) { $null = Invoke-Step "Qwen $size / replay S1" { Read-Replay $size $tag } }
                } finally {
                    if ($previouslyLoaded -notcontains $tag) {
                        $null = Invoke-Step "Zwolnienie modelu $size" { $null = Invoke-Logged "stop-$size" ollama @('stop',$tag) }
                    }
                }
            }
        }
    }
} catch {
    $stages['Uruchomienie'] = "BŁĄD  $($_.Exception.Message)"
} finally {
    if ($toStop.Count) {
        $null = Invoke-Step 'Zatrzymanie usług uruchomionych do testu' {
            $null = Invoke-Logged 'docker-stop' docker ($compose + @('stop') + $toStop)
        }
    }
    if ($lock) { $lock.Dispose() }
    $stage1Names = @('Python i uv','Stage 1 / jednostkowe','Mosquitto i Node-RED','Stage 1 / integracyjne','Stage 1 / długie','Stage 1 / baza 60 przebiegów')
    $stage1OK = @($stage1Names | Where-Object { $stages[$_] -notlike 'OK*' }).Count -eq 0
    $allOK = @($stages.Values | Where-Object { $_ -notlike 'OK*' }).Count -eq 0
    $stage1Label = if ($stage1OK) { 'ZALICZONY' } else { 'NIEZALICZONY LUB NIEPEŁNY' }
    $label = if ($allOK) { 'ZALICZONA' } else { 'NIEZALICZONA LUB NIEPEŁNA' }
    $lines = @("WERYFIKACJA: $label","STAGE 1: $stage1Label","Czas: $((Get-Date) - $started)","Raporty: $outDir",'')
    $lines += foreach ($key in $stages.Keys) { "$key  |  $($stages[$key])" }
    $lines += @('') + $details.ToArray()
    [IO.File]::WriteAllLines($summary,[string[]]$lines,[Text.UTF8Encoding]::new($true))
    Write-Host ([Environment]::NewLine + ($lines -join [Environment]::NewLine))
}
if (-not $allOK) { exit 1 }
exit 0
