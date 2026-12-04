# Send-Docs.ps1 - Windows client: upload each document through SSLO.
#
#   .\Send-Docs.ps1 -Repo https://repo.lab.local -Folder C:\lab\sample_corpus -Pause 2
#   .\Send-Docs.ps1 -Folder C:\lab\sample_corpus -Insecure      # skip certificate checks
#
# Uses curl.exe, which ships with Windows 10/11 and Server 2019+.
#
# Certificates are verified against the Windows trust store (import the SSLO
# signing CA first). Revocation checking is skipped (--ssl-no-revoke): the
# certificates SSLO issues name no CRL/OCSP server, so Windows curl would
# otherwise fail every upload with CRYPT_E_NO_REVOCATION_CHECK.
#
# -Insecure adds curl's -k (don't verify the certificate at all). Use it only
# while the client doesn't trust the certificate SSLO presents (for example
# SSLO signing with its built-in "Unknown CA"). Classification, tagging and
# blocking work the same either way.
param(
    [string]$Repo = "https://repo.lab.local",
    [string]$Folder = ".\sample_corpus",
    [int]$Pause = 1,
    [switch]$Insecure
)

# Extra curl options: -m 30 gives up on a stuck upload instead of hanging.
$curlOpts = @("-s", "-m", "30", "--ssl-no-revoke")
if ($Insecure) { $curlOpts += @("-k") }

if (-not (Test-Path $Folder)) {
    Write-Host "Folder not found: $Folder" -ForegroundColor Yellow
    exit 1
}

Get-ChildItem -Path $Folder -File | Where-Object { $_.Name -ne "manifest.csv" } | ForEach-Object {
    $out = New-TemporaryFile
    # -w prints only the HTTP status code; the response body goes to $out
    $code = & curl.exe @curlOpts -o $out.FullName -w "%{http_code}" -F "file=@$($_.FullName)" "$Repo/upload"
    if ($code -eq "403") {
        Write-Host ("{0,-34} BLOCKED (403)" -f $_.Name) -ForegroundColor Red
    } elseif ($code -eq "000") {
        Write-Host ("{0,-34} FAILED (no HTTP response - TLS or network; try -Insecure)" -f $_.Name) -ForegroundColor Yellow
    } else {
        $tag = (Get-Content $out.FullName -Raw | ConvertFrom-Json -ErrorAction SilentlyContinue).x_data_class
        Write-Host ("{0,-34} {1}  tag: {2}" -f $_.Name, $code, $tag) -ForegroundColor Green
    }
    Remove-Item $out.FullName
    Start-Sleep -Seconds $Pause
}
