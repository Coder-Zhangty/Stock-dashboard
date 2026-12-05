param([Parameter(Mandatory=$true)][string]$Path)
$ErrorActionPreference = 'Stop'
$signTool = (Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" |
  Sort-Object FullName -Descending | Select-Object -First 1).FullName
if (!$signTool -or !$env:WINDOWS_SIGN_THUMBPRINT) { throw 'Windows signing is not configured.' }
& $signTool sign /sha1 $env:WINDOWS_SIGN_THUMBPRINT /fd SHA256 /tr 'https://timestamp.digicert.com' /td SHA256 $Path
if ($LASTEXITCODE -ne 0) { throw 'Authenticode signing failed.' }
& $signTool verify /pa /v $Path
if ($LASTEXITCODE -ne 0) { throw 'Authenticode verification failed.' }
