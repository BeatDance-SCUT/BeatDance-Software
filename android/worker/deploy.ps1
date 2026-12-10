$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    function Invoke-Wrangler([Parameter(ValueFromRemainingArguments)][string[]] $CliArguments) {
        & wrangler @CliArguments
        if ($LASTEXITCODE -ne 0) { throw "Wrangler failed during $($CliArguments[0])." }
    }

    $databases = Invoke-Wrangler d1 list --json | Out-String | ConvertFrom-Json
    $database = $databases | Where-Object name -eq 'beatdance-studio'
    if (-not $database) {
        Invoke-Wrangler d1 create beatdance-studio | Out-Host
        $databases = Invoke-Wrangler d1 list --json | Out-String | ConvertFrom-Json
        $database = $databases | Where-Object name -eq 'beatdance-studio'
    }
    if (-not $database.uuid) { throw 'Could not resolve the BeatDance D1 database.' }

    $buckets = Invoke-Wrangler r2 bucket list | Out-String
    if ($buckets -notmatch '(?m)\bbeatdance-studio-private\b') {
        Invoke-Wrangler r2 bucket create beatdance-studio-private | Out-Host
    }

    $configuration = Get-Content -Raw -Encoding utf8 'wrangler.jsonc' | ConvertFrom-Json -AsHashtable
    $configuration.d1_databases[0].database_id = $database.uuid
    $configuration.routes = @(@{pattern = 'api.anota.best'; custom_domain = $true})
    $configuration.workers_dev = $false
    $configuration.preview_urls = $false
    $configuration | ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 'wrangler.production.json'

    Invoke-Wrangler d1 migrations apply beatdance-studio --remote --config wrangler.production.json
    if (Test-Path -LiteralPath '.deploy-secrets.json') {
        Invoke-Wrangler deploy --config wrangler.production.json --secrets-file .deploy-secrets.json
    } else {
        $bindings = & wrangler secret list --config wrangler.production.json --format json 2>$null
        if ($LASTEXITCODE -eq 0 -and ($bindings | Out-String) -match '"AUTH_PEPPER"') {
            Invoke-Wrangler deploy --config wrangler.production.json
        } else {
            $bytes = [byte[]]::new(48)
            [Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
            @{AUTH_PEPPER = [Convert]::ToHexString($bytes)} | ConvertTo-Json -Compress |
                Set-Content -Encoding utf8 '.deploy-secrets.json'
            Invoke-Wrangler deploy --config wrangler.production.json --secrets-file .deploy-secrets.json
        }
    }
} finally {
    Pop-Location
}
