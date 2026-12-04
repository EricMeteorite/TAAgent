param([switch]$PieOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "common.ps1")

Set-TaAgentProcessEnvironment

$runtimeRoot = Get-TaAgentRuntimeRoot
$configDir = Join-Path $runtimeRoot "config"
$configPath = if ($PieOnly) {
    Join-Path $configDir "mcp_config.pie-only.json"
} else {
    Join-Path $configDir "mcp_config.local.json"
}

$python = Join-Path $runtimeRoot ".venv\Scripts\python.exe"
$unrealScript = Join-Path (Get-TaAgentRepoRoot) "mcps\unreal_render_mcp\server.py"
$environment = [ordered]@{
    TAAGENT_ROOT = Get-TaAgentRepoRoot
    TAAGENT_RUNTIME_ROOT = $runtimeRoot
    RENDERDOC_MCP_IPC_DIR = $env:RENDERDOC_MCP_IPC_DIR
    UE_CLI_TEMP_DIR = $env:UE_CLI_TEMP_DIR
    TMP = $env:TMP
    TEMP = $env:TEMP
    PYTHONUTF8 = "1"
    FASTMCP_CHECK_FOR_UPDATES = "off"
}

$config = [ordered]@{
    mcpServers = [ordered]@{
        renderdoc = [ordered]@{
            command = $python
            args = @("-I", "-X", "utf8", "-u", "-m", "mcps.renderdoc_mcp.mcp_server.server")
            env = $environment
        }
        "unreal-render" = [ordered]@{
            command = $python
            args = @("-I", "-X", "utf8", "-u", $unrealScript)
            env = $environment
        }
    }
}
if ($PieOnly) {
    $config.mcpServers = [ordered]@{
        "ue-pie-regression" = [ordered]@{
            command = Join-Path $runtimeRoot ".venv\Scripts\python.exe"
            args = @("-m", "mcps.ue_pie_regression", "serve")
        }
    }
}

$utf8 = [Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 6) + [Environment]::NewLine, $utf8)
if (-not $PieOnly) {
    $servers = [ordered]@{}
    foreach ($name in $config.mcpServers.Keys) {
        $spec = $config.mcpServers[$name]
        $servers[$name] = [ordered]@{ type = "stdio"; command = $spec.command; args = $spec.args; env = $spec.env }
    }
    $generic = @{ servers = $servers } | ConvertTo-Json -Depth 6
    [IO.File]::WriteAllText((Join-Path $configDir "mcp_config.servers.json"), $generic + [Environment]::NewLine, $utf8)
}
Write-Host "[TAAgent] Local MCP config written to: $configPath"
