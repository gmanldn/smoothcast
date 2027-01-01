# Run windows_link_check.py as an ordinary user made for it, on a disposable hosted worker (#10727).
param([Parameter(Mandatory)][string]$App, [Parameter(Mandatory)][string]$Hostile)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'only on a hosted worker' }
$public = $env:PUBLIC_ADDRESS
$password = ConvertTo-SecureString ([guid]::NewGuid().ToString() + 'aA1!') -AsPlainText -Force
New-LocalUser sc-plain -Password $password | Out-Null
Add-LocalGroupMember -SID S-1-5-32-545 -Member sc-plain
New-NetIPAddress -InterfaceAlias 'Loopback Pseudo-Interface 1' -IPAddress $public -PrefixLength 32 -PolicyStore ActiveStore | Out-Null
$lan = (Get-NetIPConfiguration | Where-Object IPv4DefaultGateway | Select-Object -First 1).IPv4Address.IPAddress
Add-Content "$env:SystemRoot\System32\drivers\etc\hosts" "`n$public open.sc-fixture.test`n$public mixed.sc-fixture.test`n$lan mixed.sc-fixture.test`n$lan private.sc-fixture.test"
Clear-DnsClientCache
New-NetFirewallRule -DisplayName sc-fixture -Direction Inbound -Action Allow -Profile Any | Out-Null
New-Item -ItemType Directory C:\sc-src, C:\sc-out, C:\sc-shared, C:\sc-app | Out-Null
Copy-Item -Recurse src, scripts C:\sc-src
Copy-Item -Recurse "$App\*" C:\sc-app
Copy-Item -Recurse $Hostile C:\sc-src\hostile
foreach ($folder in 'C:\sc-out', 'C:\sc-shared', 'C:\sc-app') { icacls $folder /grant 'sc-plain:(OI)(CI)F' /T /Q | Out-Null }
icacls C:\sc-app /setowner sc-plain /T /Q | Out-Null
$command = @"
`$env:SC_DISPOSABLE = '1'
`$env:USERPROFILE = 'C:\Users\sc-plain'; `$env:LOCALAPPDATA = "`$env:USERPROFILE\AppData\Local"; `$env:APPDATA = "`$env:USERPROFILE\AppData\Roaming"
`$env:TEMP = "`$env:LOCALAPPDATA\Temp"; `$env:TMP = `$env:TEMP; New-Item -ItemType Directory -Force `$env:TEMP | Out-Null
& '$((Get-Command python).Source)' C:\sc-src\scripts\ci\windows_link_check.py --app C:\sc-app --hostile C:\sc-src\hostile --public $public --report C:\sc-out\report.json
Set-Content C:\sc-out\code.txt `$LASTEXITCODE
"@
Set-Content C:\sc-src\run.ps1 $command
$user = New-Object System.Management.Automation.PSCredential('sc-plain', $password)
$run = Start-Process pwsh -ArgumentList '-NoProfile', '-File', 'C:\sc-src\run.ps1' -Credential $user -LoadUserProfile -WorkingDirectory C:\sc-out -RedirectStandardOutput C:\sc-out\out.txt -RedirectStandardError C:\sc-out\err.txt -PassThru
if (-not $run.WaitForExit(900000)) { Stop-Process -Id $run.Id -Force }
Get-Content C:\sc-out\out.txt, C:\sc-out\err.txt
if (-not (Test-Path C:\sc-out\code.txt) -or (Get-Content C:\sc-out\code.txt).Trim() -ne '0') { throw 'the check failed' }
