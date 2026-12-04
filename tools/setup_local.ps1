param([switch]$ConnectClients)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

function Find-BootstrapPython {
    if ($env:TAAGENT_BOOTSTRAP_PYTHON) {
        return (Get-Item -LiteralPath $env:TAAGENT_BOOTSTRAP_PYTHON -ErrorAction Stop).FullName
    }
    foreach ($candidate in @("py", "python", "python3")) {
        $app = Get-Command $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $app -or $app.Source -like "*\Microsoft\WindowsApps\*") { continue }
        $switches = if ($candidate -eq "py") { "-3" }
        $probeArgs = @($switches | Where-Object { $_ }) + @("-I", "-c",
            "import sys, venv, ensurepip; print(sys.executable) if sys.version_info >= (3,10) else sys.exit(1)")
        try {
            $found = & $app.Source @probeArgs 2>$null
            if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath $found -PathType Leaf)) { return $found }
        } catch { continue }
    }
}

function Get-SetupHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace("-", "") }
    finally { $sha.Dispose(); $stream.Dispose() }
}

function Install-PrivatePython([string]$Runtime) {
    $architecture = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    # The Python Software Foundation's Windows NuGet packages include venv and ensurepip.
    $version = "3.13.17"
    switch ($architecture) {
        "AMD64" { $package = "python"; $hash = "dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5" }
        "ARM64" { $package = "pythonarm64"; $hash = "aaa8c60c0adffde214ebd13e19bd79289aedb6452b4883eb08a59592c008456b" }
        default { throw "Automatic Python installation supports Windows x64 and ARM64. Detected: $architecture" }
    }
    $destination = Join-Path $Runtime "$package-$version"
    $binary = Join-Path $destination "tools\python.exe"
    if (Test-Path -LiteralPath $binary -PathType Leaf) { return $binary }
    $tempRoot = [IO.Path]::GetFullPath((Join-Path $Runtime "tmp"))
    $stage = Join-Path $tempRoot ("python-" + [guid]::NewGuid().ToString("N"))
    $archive = "$stage.nupkg"
    try {
        Write-Host "[TAAgent] Downloading a private Python $version ($architecture)..."
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $url = "https://api.nuget.org/v3-flatcontainer/$package/$version/$package.$version.nupkg"
        $client = [Net.WebClient]::new()
        try { $client.DownloadFile([uri]$url, $archive) } finally { $client.Dispose() }
        if ((Get-SetupHash $archive) -ne $hash) {
            throw "Python download failed its SHA-256 check. Run setup again."
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($archive, $stage)
        if (-not (Test-Path -LiteralPath (Join-Path $stage "tools\python.exe") -PathType Leaf)) { throw "Incomplete Python package" }
        if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($destination)) -ne $Runtime) { throw "Invalid runtime folder" }
        [IO.Directory]::Move($stage, $destination)
    } finally {
        if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
        if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($stage)) -eq $tempRoot -and (Test-Path -LiteralPath $stage)) {
            Remove-Item -LiteralPath $stage -Recurse -Force
        }
    }
    return $binary
}

function Invoke-Python([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python step failed (exit $LASTEXITCODE). See the message above." }
}

function Clear-NewEggInfo([string[]]$Directories) {
    # pip installs the usable distribution metadata in the venv. Only clean directories
    # that were absent before this install.
    $generated = @("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "entry_points.txt", "requires.txt", "top_level.txt")
    foreach ($directory in $Directories) {
        if (-not [IO.Directory]::Exists($directory)) { continue }
        if ([IO.File]::GetAttributes($directory) -band [IO.FileAttributes]::ReparsePoint) { continue }
        $files = @(Get-ChildItem -LiteralPath $directory -Force)
        if ($files | Where-Object { $_.PSIsContainer -or $_.Name -notin $generated -or ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) }) { continue }
        foreach ($file in $files) { [IO.File]::Delete($file.FullName) }
        [IO.Directory]::Delete($directory)
    }
}

Set-TaAgentProcessEnvironment
Write-Host "正在准备 TAAgent。首次安装需要联网。"
$repo = Get-TaAgentRepoRoot
$runtime = Get-TaAgentRuntimeRoot
$venv = Join-Path $runtime ".venv"
$python = Join-Path $venv "Scripts\python.exe"
$env:PYTHONUTF8 = "1"

# Serialize installs from separate downloads that may configure the same user's clients.
$mutex = [Threading.Mutex]::new($false, "Local\TAAgent-Setup-" + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw "Another TAAgent setup is running. Wait for it to finish, then retry." }
    $venvWorks = $false
    if (Test-Path -LiteralPath $python -PathType Leaf) {
        try {
            & $python -I -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" 2>$null
            $venvWorks = $LASTEXITCODE -eq 0
        } catch { $venvWorks = $false }
    }
    if (-not $venvWorks) {
        $bootstrap = Find-BootstrapPython
        if (-not $bootstrap) { $bootstrap = Install-PrivatePython $runtime }
        Write-Host "[TAAgent] Creating the local environment..."
        Invoke-Python $bootstrap @("-I", "-m", "venv", $venv)
    }
    & $python -I -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('pip') is None)"
    if ($LASTEXITCODE -ne 0) { Invoke-Python $python @("-I", "-m", "ensurepip", "--upgrade") }

    $inputs = @("pyproject.toml", "unreal\agent-harness\setup.py", "mcps\unreal_render_mcp\requirements.txt")
    $fingerprint = (@($repo) + @(foreach ($file in $inputs) { Get-SetupHash (Join-Path $repo $file) })) -join "|"
    $stamp = Join-Path $venv "taagent-install.txt"
    $installed = (Test-Path -LiteralPath $stamp) -and [IO.File]::ReadAllText($stamp) -ceq $fingerprint
    if ($installed) {
        & $python -I -c "import fastmcp, mcp, tomlkit, cli_anything.unreal, mcps.ue_niagara_ui"
        $installed = $LASTEXITCODE -eq 0
        if ($installed) {
            & $python -m pip check
            $installed = $LASTEXITCODE -eq 0
        }
    }
    if (-not $installed) {
        Write-Host "[TAAgent] Installing workspace packages..."
        $metadata = @("ta_agent_workspace.egg-info", "unreal\agent-harness\cli_anything_unreal.egg-info")
        $newMetadata = @($metadata | ForEach-Object { Join-Path $repo $_ } | Where-Object { -not (Test-Path -LiteralPath $_) })
        Push-Location -LiteralPath $repo
        try {
            Invoke-Python $python @("-m", "pip", "install", "-e", ".", "-e", "./unreal/agent-harness",
                "-r", "./mcps/unreal_render_mcp/requirements.txt")
        } finally {
            Pop-Location
            Clear-NewEggInfo $newMetadata
        }
        Invoke-Python $python @("-m", "pip", "check")
    }
    & (Join-Path $PSScriptRoot "generate_local_mcp_config.ps1")
    [IO.File]::WriteAllText($stamp, $fingerprint)
    if ($ConnectClients) {
        Invoke-Python $python @("-X", "utf8", (Join-Path $PSScriptRoot "setup_ai_clients.py"), "connect")
    } else {
        Write-Host "[TAAgent] Local environment ready."
    }
} catch {
    Write-Host "安装或连接尚未完成。请根据上方信息检查网络、文件夹权限或客户端配置，再双击重试。"
    throw
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
