# Windows GUI acceptance on an isolated copy of the exact one-file artifact.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Binary,
    [Parameter(Mandatory)][string]$Scratch,
    [Parameter(Mandatory)][string]$ExpectedVersion,
    [Parameter(Mandatory)][string]$ExpectedSha256
)
$ErrorActionPreference = 'Stop'
if (!$IsWindows -or !$PSVersionTable.PSVersion.Major.Equals(7)) { throw 'Use PowerShell 7 on Windows' }
if ($ExpectedSha256 -notmatch '^[a-fA-F0-9]{64}$' -or
    (Get-FileHash -LiteralPath $Binary -Algorithm SHA256).Hash -ne $ExpectedSha256) {
    throw 'Package hash mismatch before GUI test'
}
$base = (Get-Item -LiteralPath $Scratch).FullName
$probe = Join-Path $base ("vt-check-" + [guid]::NewGuid().ToString("N"))
$null = New-Item -ItemType Directory -Path $probe
$appDir = Join-Path $probe 'Видео тест'
$homeDir = Join-Path $probe 'profile'
$settings = Join-Path $appDir 'settings\.video_translator_max_quality_sync.json'
$queuePath = Join-Path $appDir 'translated_texts\Контрольные точки\translation_tasks.json'
$logs = Join-Path $appDir 'Логи проблем'
$exe = Join-Path $appDir 'ZeTer-Video-Translator.exe'
foreach ($folder in @($homeDir, (Split-Path $settings), (Split-Path $queuePath))) {
    $null = [IO.Directory]::CreateDirectory($folder)
}
[IO.File]::Copy((Get-Item -LiteralPath $Binary).FullName, $exe, $false)
if ((Get-FileHash -LiteralPath $exe).Hash -ne $ExpectedSha256) { throw 'Test copy differs' }
@{auto_update_local_ai=$false;show_notifications=$false;volume=27} |
    ConvertTo-Json | Set-Content -LiteralPath $settings -Encoding utf8NoBOM
$batch = @{batch_id='smoke';status='cancellation_requested';output_dir=$probe;settings=@{};
    files=@(@{file_index=1;status='pending';input=@{path=(Join-Path $probe 'missing.mp4')}})}
@{schema_version=1;tasks=@(@{task_id='smoke';status='running';batch_state=$batch})} |
    ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $queuePath -Encoding utf8NoBOM
$previous = @()
$evidence = Join-Path $base 'zeter-packaged-gui-evidence'
$null = New-Item -ItemType Directory -Path $evidence
foreach ($mode in 'classic','modern') {
    $modeEvidence = Join-Path $evidence $mode
    $null = New-Item -ItemType Directory -Path $modeEvidence
    $checkpoint = 'launch'
    $priorSessions = @($previous)
    $ready = $false
    $window = $null
    $info = [Diagnostics.ProcessStartInfo]::new($exe)
    $info.UseShellExecute = $false
    $info.WorkingDirectory = $probe
    $info.WindowStyle = 'Hidden'
    if ($mode -eq 'classic') { $info.ArgumentList.Add('--classic') }
    foreach ($key in 'VIDEO_TRANSLATOR_MODELS_DIR','VIDEO_TRANSLATOR_RUNTIME_DIR','XDG_CACHE_HOME') {
        $null = $info.Environment.Remove($key)
    }
    foreach ($key in 'HOME','USERPROFILE','LOCALAPPDATA','APPDATA','TEMP','TMP','TMPDIR',
            'XDG_CONFIG_HOME','XDG_DATA_HOME','ARGOS_PACKAGES_DIR','ARGOS_TRANSLATE_PACKAGE_DIR',
            'STANZA_RESOURCES_DIR','TORCH_HOME','HF_HOME','WEBVIEW2_USER_DATA_FOLDER') {
        $location = if ($key -in 'HOME','USERPROFILE') { $homeDir } else { Join-Path $homeDir $key }
        $null = [IO.Directory]::CreateDirectory($location)
        $info.Environment[$key] = $location
    }
    $process = [Diagnostics.Process]::Start($info)
    try {
        $deadline = [DateTime]::UtcNow.AddSeconds(120)
        $checkpoint = 'readiness'
        do {
            if ($process.HasExited) { throw "Early exit in $mode (exit code $($process.ExitCode))" }
            $window = Get-Process -Name 'ZeTer-Video-Translator' -ErrorAction SilentlyContinue |
                Where-Object { $_.Path -eq $exe -and $_.MainWindowHandle -ne 0 -and
                    $_.MainWindowTitle -eq 'ZeTer Video Translator' } | Select-Object -First 1
            if (Test-Path -LiteralPath $logs) {
                $events = @(Get-ChildItem -LiteralPath $logs -Filter 'events.jsonl' -File -Recurse |
                    Where-Object { $_.FullName -notin $previous })
                foreach ($file in $events) {
                    # The application still owns an append handle on Windows.
                    $stream = [IO.File]::Open($file.FullName, 'Open', 'Read', [IO.FileShare]::ReadWrite)
                    try {
                        $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8)
                        try { $lines = $reader.ReadToEnd() -split "\n" }
                        finally { $reader.Dispose() }
                    } finally { $stream.Dispose() }
                    if ($mode -eq 'modern' -and ($lines -match '"event"\s*:\s*"(desktop_fallback|desktop_view_failed|desktop_script_error)"')) {
                        throw 'Modern WebView2 reported a failure; see packaged GUI evidence'
                    }
                    $ready = $window -and ($lines -match '"event"\s*:\s*"storage_selected"') -and
                        ($mode -eq 'classic' -or ($lines -match '"event"\s*:\s*"desktop_painted"'))
                    if ($ready) { break }
                }
            }
            if (!$ready) { Start-Sleep -Milliseconds 250 }
        } while (!$ready -and [DateTime]::UtcNow -lt $deadline)
        if (!$ready) { throw "$mode failed to reach an interactive GUI (readiness timeout)" }
        $checkpoint = 'input-idle'
        if (!$window.WaitForInputIdle(15000)) { throw "$mode failed to reach input idle" }
        $checkpoint = 'close-window'
        if (!$window.CloseMainWindow()) { throw "$mode failed to close its main window" }
        $checkpoint = 'process-exit'
        if (!$process.WaitForExit(60000) -or $process.ExitCode -ne 0) { throw "Shutdown failed in $mode" }
        $checkpoint = 'verify-persisted-state'
        $previous += $events.FullName
        $records = @(Get-Content -LiteralPath $file.FullName -Encoding utf8 | ForEach-Object { $_ | ConvertFrom-Json })
        $storage = @($records | Where-Object event -eq 'storage_selected')
        if ($storage.Count -ne 1 -or $storage[0].details.storage_mode -ne 'portable' -or
            $storage[0].details.task_count -ne 1 -or 'app_close_requested' -notin $records.event -or
            $records.event -match '^(application_crashed|desktop_view_failed|batch_file_started|settings_save_failed)$') {
            throw "Incorrect startup, cancellation or close in $mode"
        }
        $build = Get-Content -Raw -LiteralPath (Join-Path $file.DirectoryName 'build_info.json') | ConvertFrom-Json
        if ($build.frozen -ne $true -or $build.version -ne $ExpectedVersion -or
            $build.source -ne 'embedded_build_manifest' -or
            ($env:GITHUB_SHA -and ($build.git_sha -ne $env:GITHUB_SHA -or $build.dirty -ne $false))) {
            throw 'Unexpected build identity'
        }
        $saved = Get-Content -Raw -LiteralPath $settings | ConvertFrom-Json
        $state = Get-Content -Raw -LiteralPath $queuePath | ConvertFrom-Json
        if ($saved.volume -ne 27 -or !$saved.language_default_version -or
            $state.tasks.Count -ne 1 -or $state.tasks[0].task_id -ne 'smoke' -or
            $state.tasks[0].status -ne 'cancelled' -or $state.tasks[0].batch_state.status -ne 'cancelled') {
            throw "Settings or recovered task mismatch in $mode"
        }
        foreach ($name in 'models','work','backups','tts_cache') {
            if (!(Test-Path -LiteralPath (Join-Path $appDir $name) -PathType Container)) { throw "Missing $name" }
        }
        if (Test-Path -LiteralPath (Join-Path $homeDir '.video_translator_max_quality_sync.json')) {
            throw 'Unexpected settings outside portable root'
        }
        $currentHash = (Get-FileHash -LiteralPath $queuePath).Hash
        if ($mode -eq 'classic') { $firstHash = $currentHash }
        elseif ($currentHash -ne $firstHash) { throw 'Cancelled queue rewritten on restart' }
        $checkpoint = 'passed'
        Write-Output "PASS $mode $ExpectedVersion, portable queue, settings and normal close"
    } finally {
        try {
            if (!$process.HasExited) {
                $process.Kill($true)
                if (!$process.WaitForExit(20000)) { throw 'Test process shutdown timed out' }
            }
        } finally {
            # The probe uses only synthetic input and a fresh isolated profile.
            # Preserve even failed startup sessions, not only model self-tests.
            try {
                @{mode=$mode; checkpoint=$checkpoint; ready=[bool]$ready;
                  window_found=[bool]$window; exited=$process.HasExited;
                  exit_code=$(if ($process.HasExited) { $process.ExitCode } else { $null })} |
                    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $modeEvidence 'probe.json') -Encoding utf8NoBOM
                if (Test-Path -LiteralPath $logs) {
                    $sessions = @(Get-ChildItem -LiteralPath $logs -Filter 'events.jsonl' -File -Recurse |
                        Where-Object { $_.FullName -notin $priorSessions })
                    $number = 0
                    foreach ($session in $sessions) {
                        $number++
                        $sessionDir = Join-Path $modeEvidence "session-$number"
                        $null = New-Item -ItemType Directory -Path $sessionDir
                        foreach ($name in 'events.jsonl','problems.jsonl','summary.json','build_info.json','diagnostic_health.json','fatal.log') {
                            $source = Join-Path $session.DirectoryName $name
                            if (Test-Path -LiteralPath $source -PathType Leaf) {
                                Copy-Item -LiteralPath $source -Destination $sessionDir
                            }
                        }
                    }
                }
            } catch {
                Write-Warning "Unable to preserve GUI diagnostic evidence: $($_.Exception.Message)"
            }
            $process.Dispose()
        }
    }
}
if ((Get-FileHash -LiteralPath $exe).Hash -ne $ExpectedSha256) { throw 'Package changed during GUI test' }
