param(
    [string]$FollowerAddress = "0xf6103b8BA7cF5073324ea728C4cb2a571d85F15f",
    [string]$ApiWalletAddress = "0xd7c57d9f20b28820e19ca11e591f634ca917d9b9",
    [string]$VaultAddress = "",
    [string]$Coin = "BTC",
    [string]$Size = "0.0001",
    [string]$MaxNotionalUsd = "25",
    [string]$MaxGrossExposureUsd = "100",
    [int]$MaxLeverage = 3,
    [string]$ApiPrivateKeyFile = ".secrets\testnet-api-private-key.txt",
    [switch]$SkipSmoke
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$localCli = Join-Path $repoRoot ".venv\Scripts\hl-copytrader.exe"
$cli = if (Test-Path -LiteralPath $localCli) { $localCli } else { "hl-copytrader" }
$envNames = @(
    "HLCT_MODE",
    "HLCT_FOLLOWER_ACCOUNT_ADDRESS",
    "HLCT_API_WALLET_ADDRESS",
    "HLCT_API_PRIVATE_KEY",
    "HLCT_API_PRIVATE_KEY_FILE",
    "HLCT_VAULT_ADDRESS",
    "HLCT_LIVE_ENABLE",
    "HLCT_CONFIRM_MAINNET_LIVE",
    "HLCT_MAX_NOTIONAL_USD",
    "HLCT_MAX_GROSS_EXPOSURE_USD",
    "HLCT_MAX_LEVERAGE"
)
$oldEnv = @{}

function Save-Env {
    foreach ($name in $envNames) {
        $oldEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
    }
}

function Restore-Env {
    foreach ($name in $envNames) {
        [Environment]::SetEnvironmentVariable($name, $oldEnv[$name], "Process")
    }
}

function Set-TestnetEnv {
    param([string]$PrivateKeyFile)
    [Environment]::SetEnvironmentVariable("HLCT_MODE", "testnet", "Process")
    [Environment]::SetEnvironmentVariable("HLCT_FOLLOWER_ACCOUNT_ADDRESS", $FollowerAddress, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_API_WALLET_ADDRESS", $ApiWalletAddress, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_API_PRIVATE_KEY", "", "Process")
    [Environment]::SetEnvironmentVariable("HLCT_API_PRIVATE_KEY_FILE", $PrivateKeyFile, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_VAULT_ADDRESS", $VaultAddress, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_LIVE_ENABLE", "false", "Process")
    [Environment]::SetEnvironmentVariable("HLCT_CONFIRM_MAINNET_LIVE", "false", "Process")
    [Environment]::SetEnvironmentVariable("HLCT_MAX_NOTIONAL_USD", $MaxNotionalUsd, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_MAX_GROSS_EXPOSURE_USD", $MaxGrossExposureUsd, "Process")
    [Environment]::SetEnvironmentVariable("HLCT_MAX_LEVERAGE", [string]$MaxLeverage, "Process")
}

function Invoke-CopyTrader {
    param([string[]]$Arguments)
    Write-Host ""
    Write-Host "==> hl-copytrader $($Arguments -join ' ')"
    $output = & $cli @Arguments 2>&1
    $exitCode = $LASTEXITCODE
    $output | ForEach-Object { Write-Host $_ }
    if ($exitCode -ne 0) {
        throw "hl-copytrader $($Arguments -join ' ') failed with exit code $exitCode"
    }
    $json = ($output | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($json)) {
        return $null
    }
    try {
        return $json | ConvertFrom-Json
    }
    catch {
        throw "hl-copytrader $($Arguments -join ' ') did not return parseable JSON: $($_.Exception.Message)"
    }
}

function Assert-Canary {
    param(
        [bool]$Condition,
        [string]$Message
    )
    if (-not $Condition) {
        throw $Message
    }
}

Push-Location $repoRoot
Save-Env
try {
    $keyPath = if ([IO.Path]::IsPathRooted($ApiPrivateKeyFile)) {
        $ApiPrivateKeyFile
    } else {
        Join-Path $repoRoot $ApiPrivateKeyFile
    }
    if (-not (Test-Path -LiteralPath $keyPath -PathType Leaf)) {
        throw "API private key file does not exist: $keyPath"
    }

    Set-TestnetEnv -PrivateKeyFile $keyPath

    Write-Host "Using API private key file: $keyPath"
    Write-Host "Running testnet preflight/auth probe, readiness, and verify."
    $preflight = Invoke-CopyTrader -Arguments @("preflight", "--mode", "testnet")
    Assert-Canary -Condition ($preflight.passed -eq $true) -Message "testnet preflight did not pass"
    $readiness = Invoke-CopyTrader -Arguments @("readiness", "--mode", "testnet")
    Assert-Canary -Condition ($readiness.ready -eq $true) -Message "testnet readiness did not pass"
    $verify = Invoke-CopyTrader -Arguments @("verify", "--mode", "testnet")
    Assert-Canary -Condition ($verify.preflight.passed -eq $true) -Message "testnet verify preflight did not pass"
    Assert-Canary -Condition ($verify.readiness.ready -eq $true) -Message "testnet verify readiness did not pass"

    if ($SkipSmoke) {
        Write-Host ""
        Write-Host "Smoke order skipped by -SkipSmoke."
        return
    }

    Write-Host ""
    Write-Host "Running automated testnet smoke: placing and canceling one passive testnet $Coin order."
    $smoke = Invoke-CopyTrader -Arguments @("testnet-smoke", "--coin", $Coin, "--size", $Size)
    Assert-Canary -Condition ($smoke.safe_mode.enabled -ne $true) -Message "testnet smoke ended in safe mode"
    Assert-Canary -Condition ($null -ne $smoke.place) -Message "testnet smoke did not attempt placement"
    Assert-Canary -Condition ($smoke.place.status -in @("acked", "filled")) -Message "testnet smoke placement did not ack or fill"
    Assert-Canary -Condition ($null -ne $smoke.cancel) -Message "testnet smoke did not attempt cancel"
    Assert-Canary -Condition ($smoke.cancel.status -eq "canceled") -Message "testnet smoke cancel did not succeed"
    $settlement = Invoke-CopyTrader -Arguments @("settle-pending", "--mode", "testnet")
    Assert-Canary -Condition ([int]$settlement.pending_after -eq 0) -Message "pending intents remain after settlement"
    $finalVerify = Invoke-CopyTrader -Arguments @("verify", "--mode", "testnet")
    Assert-Canary -Condition ($finalVerify.preflight.passed -eq $true) -Message "final verify preflight did not pass"
    Assert-Canary -Condition ($finalVerify.readiness.ready -eq $true) -Message "final verify readiness did not pass"
}
finally {
    Restore-Env
    Pop-Location
}
