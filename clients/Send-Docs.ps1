# Send-Docs.ps1 - Windows client: upload each document through SSLO.
#
#   .\Send-Docs.ps1 -Repo https://repo.lab.local -Folder C:\lab\corpus -Pause 2
#
# Uses curl.exe, which ships with Windows 10/11 and Server 2019+.
# Import the SSLO CA certificate into "Trusted Root Certification Authorities"
# first, or add -k to the curl call for a quick smoke test.
param(
    [string]$Repo = "https://repo.lab.local",
    [string]$Folder = ".\corpus",
    [int]$Pause = 1
)

Get-ChildItem -Path $Folder -File | Where-Object { $_.Name -ne "manifest.csv" } | ForEach-Object {
    $out = New-TemporaryFile
    # -w prints only the HTTP status code; the response body goes to $out
    $code = & curl.exe -s -o $out.FullName -w "%{http_code}" -F "file=@$($_.FullName)" "$Repo/upload"
    if ($code -eq "403") {
        Write-Host ("{0,-34} BLOCKED (403)" -f $_.Name) -ForegroundColor Red
    } else {
        $tag = (Get-Content $out.FullName -Raw | ConvertFrom-Json -ErrorAction SilentlyContinue).x_data_class
        Write-Host ("{0,-34} {1}  tag: {2}" -f $_.Name, $code, $tag) -ForegroundColor Green
    }
    Remove-Item $out.FullName
    Start-Sleep -Seconds $Pause
}
