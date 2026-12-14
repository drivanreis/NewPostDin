$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($env:GITHUB_TOKEN)) {
    throw 'Defina GITHUB_TOKEN no ambiente antes de executar este script.'
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$templateDir = Join-Path $repoRoot '.github/ISSUE_TEMPLATE'
$headers = @{ Authorization = "Bearer $env:GITHUB_TOKEN"; Accept = 'application/vnd.github+json'; 'X-GitHub-Api-Version' = '2022-11-28' }

Get-ChildItem -Path $templateDir -Filter '*.md' | Sort-Object Name | ForEach-Object {
    $raw = Get-Content -Raw -LiteralPath $_.FullName
    if ($raw -notmatch '(?s)^---\r?\n(.*?)\r?\n---\r?\n(.*)$') { throw "Front matter inválido em $($_.Name)" }
    $metadata = $Matches[1]
    $body = $Matches[2].Trim()
    $titleMatch = [regex]::Match($metadata, '(?m)^title:\s*"?(.*?)"?\s*$')
    $labelsMatch = [regex]::Match($metadata, '(?m)^labels:\s*(.*?)\s*$')
    if (-not $titleMatch.Success) { throw "Título ausente em $($_.Name)" }
    $labels = @()
    if ($labelsMatch.Success) { $labels = @($labelsMatch.Groups[1].Value.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
    $payload = @{ title = $titleMatch.Groups[1].Value; body = $body; labels = $labels } | ConvertTo-Json -Depth 5
    $result = Invoke-RestMethod -Method Post -Uri 'https://api.github.com/repos/drivanreis/NewPostDin/issues' -Headers $headers -ContentType 'application/json' -Body $payload
    Write-Output $result.html_url
}
