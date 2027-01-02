# Run windows_link_check.py as an ordinary user made for it, on a disposable hosted worker (#10727).
# With -Msi that user first installs the package and uses YouTube in it, against a local stand-in.
param([string]$App, [string]$Msi, [Parameter(Mandatory)][string]$Hostile)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'only on a hosted worker' }
$public = $env:PUBLIC_ADDRESS
$name = 'Zoë Ünï'  # like the MSI check: a space and letters outside ASCII in every path
$plain = [guid]::NewGuid().ToString() + 'aA1!'
$password = ConvertTo-SecureString $plain -AsPlainText -Force
New-LocalUser $name -Password $password | Out-Null
Add-LocalGroupMember -SID S-1-5-32-545 -Member $name
$other = 'sc-other'  # a second ordinary account, which must not see what the first one has
New-LocalUser $other -Password $password | Out-Null
Add-LocalGroupMember -SID S-1-5-32-545 -Member $other
# A small disk of its own, which the stand-in may fill up to the app's real limit.
Set-Content "$env:RUNNER_TEMP\small.txt" "create vdisk file=`"$env:RUNNER_TEMP\small.vhdx`" maximum=6144 type=expandable`nattach vdisk`ncreate partition primary`nformat fs=ntfs quick label=small`nassign letter=S"
diskpart /s "$env:RUNNER_TEMP\small.txt" | Out-Null
if ($LASTEXITCODE -or -not (Test-Path S:\)) { throw 'no small disk' }
icacls S:\ /grant "${name}:(OI)(CI)F" /Q | Out-Null
# A public address of this machine itself, which the worker must leave alone.
New-NetIPAddress -InterfaceAlias 'Loopback Pseudo-Interface 1' -IPAddress 192.31.196.21 -PrefixLength 32 -PolicyStore ActiveStore | Out-Null
# Not Get-NetIPConfiguration: it fails on a machine whose connection has two adapters.
$route = Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object { $_.RouteMetric + $_.InterfaceMetric } | Select-Object -First 1
$lan = (Get-NetIPAddress -InterfaceIndex $route.ifIndex -AddressFamily IPv4 | Select-Object -First 1).IPAddress
Add-Content "$env:SystemRoot\System32\drivers\etc\hosts" "`n$public open.sc-fixture.test`n$public mixed.sc-fixture.test`n$lan mixed.sc-fixture.test`n$lan private.sc-fixture.test"
Clear-DnsClientCache
New-NetFirewallRule -DisplayName sc-fixture -Direction Inbound -Action Allow -Profile Any | Out-Null
New-Item -ItemType Directory C:\sc-src, C:\sc-out, C:\sc-shared, C:\sc-app, C:\sc-fixture, C:\sc-ask | Out-Null
Copy-Item -Recurse src, scripts, tests C:\sc-src
Copy-Item -Recurse $Hostile C:\sc-src\hostile
$python = (Get-Command python).Source
# The stand-in's address belongs to a container, as a site's belongs to another computer. It passes
# everything on to this machine's side of the container network, where the checks listen.
Start-Service docker
$build = [Environment]::OSVersion.Version.Build
$image = 'mcr.microsoft.com/windows/servercore:' + $(if ($build -ge 26100) { 'ltsc2025' } else { 'ltsc2022' })
docker run --detach --name sc-relay --isolation process --volume "$(Split-Path $python):C:\python:ro" --volume 'C:\sc-src\scripts\ci:C:\sc:ro' $image powershell -NoProfile -Command 'Start-Sleep 7200' | Out-Null
if ($LASTEXITCODE) { throw 'the container did not start' }
$at = (docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{.Gateway}}{{end}}' sc-relay).Trim().Split(' ')
$near = $at[1]
docker exec --detach sc-relay cmd /c "C:\python\python.exe -IS C:\sc\address_relay.py $public $near > C:\relay.txt 2>&1"
New-NetRoute -DestinationPrefix "$public/32" -InterfaceIndex (Get-NetIPAddress -IPAddress $near).InterfaceIndex -NextHop $at[0] -PolicyStore ActiveStore | Out-Null
$reached = $false
for ($i = 0; $i -lt 60 -and -not $reached; $i++) {
  $client = [Net.Sockets.TcpClient]::new()
  try { $reached = $client.ConnectAsync($public, 443).Wait(1000) -and $client.Connected } catch { Start-Sleep 1 } finally { $client.Dispose() }
}
if (-not $reached) { docker exec sc-relay cmd /c 'type C:\relay.txt & ipconfig'; Get-NetRoute -AddressFamily IPv4 | Out-String; throw 'the relay does not answer' }
$install = 'C:\sc-app'
$youtube = ''
if ($Msi) {
  $install = "C:\Users\$name\AppData\Local\Programs\smoothcast"
  Copy-Item $Msi C:\sc-src\package.msi
  # Windows Server allows no package of an ordinary user; Windows 10 and 11 do.
  New-Item -Force HKLM:\SOFTWARE\Policies\Microsoft\Windows\Installer | Out-Null
  Set-ItemProperty HKLM:\SOFTWARE\Policies\Microsoft\Windows\Installer DisableMSI 0 -Type DWord
  $names = (& $python -c "import sys; sys.path.insert(0, 'scripts/ci'); import fixture_youtube as f; print(*f.HOSTS)").Split(' ')
  Add-Content "$env:SystemRoot\System32\drivers\etc\hosts" ("`n" + (($names | ForEach-Object { "$public $_" }) -join "`n"))
  Clear-DnsClientCache
  $ffmpeg = 'build\windows-ffmpeg\ffmpeg.exe'
  & $ffmpeg -hide_banner -loglevel error -nostdin -f lavfi -i 'testsrc2=size=640x360:rate=25:duration=8' -c:v libx264 -preset veryfast -pix_fmt yuv420p C:\sc-fixture\video.mp4
  & $ffmpeg -hide_banner -loglevel error -nostdin -f lavfi -i 'sine=frequency=440:sample_rate=48000:duration=8' -c:a aac C:\sc-fixture\audio.m4a
  $env:MSYS2_ARG_CONV_EXCL = '*'
  & 'C:\Program Files\Git\usr\bin\openssl.exe' req -x509 -newkey rsa:2048 -nodes -days 2 -keyout C:\sc-fixture\key.pem -out C:\sc-fixture\cert.pem -subj '/CN=SmoothCast fixture' -addext ('subjectAltName=' + (($names | ForEach-Object { "DNS:$_" }) -join ','))
  $server = Start-Process $python -ArgumentList 'scripts/ci/fixture_youtube.py', '--address', $near, '--folder', 'C:\sc-fixture' -PassThru -RedirectStandardError C:\sc-out\fixture.txt
  for ($i = 0; $i -lt 60 -and -not (Test-Path C:\sc-fixture\ready); $i++) { Start-Sleep -Milliseconds 500 }
  if (-not (Test-Path C:\sc-fixture\ready)) { Get-Content C:\sc-out\fixture.txt; throw 'the stand-in did not start' }
  $youtube = @"
`$p = Start-Process msiexec.exe -ArgumentList '/i', 'C:\sc-src\package.msi', '/qn', '/norestart', '/L*v', 'C:\sc-out\install.log' -Wait -PassThru
if (`$p.ExitCode) { "msiexec `$(`$p.ExitCode)"; Get-Content C:\sc-out\install.log -Tail 40; exit 1 }
& '$python' C:\sc-src\scripts\ci\packaged_youtube_windows.py --app '$install' --fixture C:\sc-fixture --report C:\sc-out\youtube.json
Set-Content C:\sc-out\youtube.txt `$LASTEXITCODE
New-Item C:\sc-fixture\stop | Out-Null
Start-Sleep 5
"@
} else { Copy-Item -Recurse "$App\*" C:\sc-app }
foreach ($folder in 'C:\sc-out', 'C:\sc-shared', 'C:\sc-app', 'C:\sc-fixture', 'C:\sc-ask') { icacls $folder /grant "${name}:(OI)(CI)F" /T /Q | Out-Null }
icacls C:\sc-app /setowner $name /T /Q | Out-Null
$command = @"
`$env:SC_DISPOSABLE = '1'
`$env:USERPROFILE = 'C:\Users\$name'; `$env:LOCALAPPDATA = "`$env:USERPROFILE\AppData\Local"; `$env:APPDATA = "`$env:USERPROFILE\AppData\Roaming"
`$env:TEMP = "`$env:LOCALAPPDATA\Temp"; `$env:TMP = `$env:TEMP; New-Item -ItemType Directory -Force `$env:TEMP | Out-Null
$youtube
& '$python' C:\sc-src\scripts\ci\windows_link_check.py --app '$install' --hostile C:\sc-src\hostile --public $public --near $near --small S:\ --report C:\sc-out\report.json
Set-Content C:\sc-out\code.txt `$LASTEXITCODE
"@
Set-Content C:\sc-src\run.ps1 $command
$user = New-Object System.Management.Automation.PSCredential(".\$name", $password)
$run = Start-Process pwsh -ArgumentList '-NoProfile', '-File', 'C:\sc-src\run.ps1' -Credential $user -LoadUserProfile -WorkingDirectory C:\sc-out -RedirectStandardOutput C:\sc-out\out.txt -RedirectStandardError C:\sc-out\err.txt -PassThru
for ($i = 0; $i -lt 1500 -and -not $run.HasExited; $i++) {
  Start-Sleep 1
  foreach ($question in @(Get-ChildItem C:\sc-ask\*.json)) {
    $env:SC_OTHER_PASSWORD = $plain
    & $python scripts/ci/windows_other_account.py $other $question.FullName | Set-Content C:\sc-out\answer.tmp
    Remove-Item env:SC_OTHER_PASSWORD
    Remove-Item $question.FullName
    Copy-Item C:\sc-out\answer.tmp "C:\sc-ask\$($question.BaseName).part"
    Rename-Item "C:\sc-ask\$($question.BaseName).part" "$($question.BaseName).answer"
  }
  # The attack check needs the stand-in's address for itself.
  if ($Msi -and (Test-Path C:\sc-fixture\stop) -and -not $server.HasExited) { Stop-Process -Id $server.Id -Force }
}
if (-not $run.HasExited) { Stop-Process -Id $run.Id -Force }
Get-Content C:\sc-out\out.txt, C:\sc-out\err.txt
if (-not (Test-Path C:\sc-out\code.txt) -or (Get-Content C:\sc-out\code.txt).Trim() -ne '0') { throw 'the check failed' }
if ($Msi -and (Get-Content C:\sc-out\youtube.txt).Trim() -ne '0') { throw 'YouTube in the installed package failed' }
