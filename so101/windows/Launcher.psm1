# Windows PowerShell 5.1. No Python or PowerShell 7 required on the host.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:UsbClassCache = @()
$script:UsbUnknownKey = $null
$script:UsbClassCacheTime = [DateTime]::MinValue
$script:LastUsbRawSnapshot = @()
$script:UsbRoles = @('leader','follower','top','front')

function ConvertTo-NativeArgument([string]$Value) {
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
    $escaped = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

function Test-UsbipdAvailable {
    if (Get-Command usbipd.exe -CommandType Application -ErrorAction SilentlyContinue) { return $true }
    # Windows Installer updates the machine PATH. This PowerShell keeps its original PATH.
    $machinePath=[Environment]::GetEnvironmentVariable('Path','Machine')
    foreach ($entry in ($machinePath -split ';')) {
        $directory=[Environment]::ExpandEnvironmentVariables($entry.Trim().Trim('"'))
        if ($directory -and [IO.Path]::IsPathRooted($directory) -and
            (Test-Path -LiteralPath (Join-Path $directory 'usbipd.exe') -PathType Leaf)) {
            $env:Path="$directory;$env:Path"
            return $true
        }
    }
    return $false
}

function Ensure-Usbipd {
    if (Test-UsbipdAvailable) { return }
    $version='5.3.0'
    $sha256='1C984914AEC944DE19B64EFF232421439629699F8138E3DDC29301175BC6D938'
    $installer=Join-Path ([IO.Path]::GetTempPath()) ("so101-usbipd-"+[Guid]::NewGuid().ToString('N')+'.msi')
    try {
        Write-Host 'Загрузка usbipd-win...' -ForegroundColor Cyan
        $url="https://github.com/dorssel/usbipd-win/releases/download/v$version/usbipd-win_${version}_x64.msi"
        Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $installer -TimeoutSec 120
        if ((Get-So101FileHash $installer) -ne $sha256) { throw 'Контрольная сумма установщика usbipd-win не совпадает.' }
        Write-Host 'Установка usbipd-win. Windows может запросить права администратора.' -ForegroundColor Cyan
        $msiexec=Join-Path $env:SystemRoot 'System32\msiexec.exe'
        $arguments=@('/i',$installer,'/passive','/norestart')
        $quoted=(($arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
        $process=Start-Process -FilePath $msiexec -ArgumentList $quoted -Verb RunAs -Wait -PassThru
        if ($process.ExitCode -eq 3010) { throw 'Для завершения установки usbipd-win требуется перезагрузка Windows.' }
        if ($process.ExitCode -ne 0) { throw "Установка usbipd-win завершилась с кодом $($process.ExitCode)." }
        if (-not (Test-UsbipdAvailable)) { throw 'Команда usbipd не найдена после установки.' }
        Write-Host 'usbipd-win установлен.' -ForegroundColor Green
    } finally {
        if (Test-Path -LiteralPath $installer) { Remove-Item -LiteralPath $installer -Force }
    }
}

function Invoke-Native {
    param([string]$Program, [string[]]$Arguments, [string]$InputText = '',
          [int]$TimeoutSeconds = 30, [switch]$AllowFailure)
    $command = Get-Command $Program -CommandType Application -ErrorAction Stop | Select-Object -First 1
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $command.Source
    $info.Arguments = (($Arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.RedirectStandardInput = $true
    $info.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $info.StandardErrorEncoding = New-Object System.Text.UTF8Encoding($false)
    if ($Program -eq 'wsl') { $info.EnvironmentVariables['WSL_UTF8'] = '1' }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        [void]$process.Start()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        # .NET Framework's StandardInput writer inherits the console's OEM
        # encoding. Send explicit UTF-8 bytes, independent of Windows locale.
        $inputBytes=(New-Object System.Text.UTF8Encoding($false)).GetBytes($InputText)
        $inputStream=$process.StandardInput.BaseStream
        $inputStream.Write($inputBytes,0,$inputBytes.Length)
        $inputStream.Close()
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            $process.Kill()
            throw "Время ожидания $Program превышено: $TimeoutSeconds секунд."
        }
        $result = [pscustomobject]@{ Code=$process.ExitCode; Out=$stdout.Result; Err=$stderr.Result }
        if ($result.Code -ne 0 -and -not $AllowFailure) {
            throw "Ошибка $Program (код $($result.Code)): $($result.Err.Trim()) $($result.Out.Trim())"
        }
        return $result
    } finally { $process.Dispose() }
}

function Enter-LauncherLock([string]$Directory) {
    [void][IO.Directory]::CreateDirectory($Directory)
    $until = [DateTime]::UtcNow.AddSeconds(120)
    $announced = $false
    while ($true) {
        try {
            return [IO.File]::Open((Join-Path $Directory 'launcher.lock'),
                [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
        } catch [IO.IOException] {
            if ([DateTime]::UtcNow -gt $until) { throw 'Другой экземпляр SO-101 занят подготовкой.' }
            if (-not $announced) { Write-Host 'Ожидание завершения подготовки в другом экземпляре SO-101...' -ForegroundColor Yellow; $announced=$true }
            Start-Sleep -Milliseconds 500
        }
    }
}

function Test-DockerReady {
    try {
        $result = Invoke-Native docker @('info','--format','{{.OSType}}') -AllowFailure -TimeoutSeconds 10
        return ($result.Code -eq 0 -and $result.Out.Trim() -eq 'linux')
    } catch { return $false }
}

function Disable-DockerStartupDashboard {
    $settingsPath=Join-Path $env:APPDATA 'Docker\settings-store.json'
    if (-not (Test-Path -LiteralPath $settingsPath -PathType Leaf)) {
        $settingsPath=Join-Path $env:APPDATA 'Docker\settings.json'
    }
    if (-not (Test-Path -LiteralPath $settingsPath -PathType Leaf)) { return }
    try {
        $settings=Get-Content -LiteralPath $settingsPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $setting=$settings.PSObject.Properties['openUIOnStartup']
        # Docker uses false when the setting is absent. Change only an explicit true.
        if ($setting -and $setting.Value -eq $true) {
            $setting.Value=$false
            Save-UsbConfig $settingsPath $settings -Depth 100
        }
    } catch { Write-Warning 'Не удалось отключить Dashboard при запуске Docker Desktop.' }
}

function Start-DockerEngine {
    if (-not (Test-DockerReady)) {
        Write-Host 'Запуск Docker Desktop в фоне...' -ForegroundColor Cyan
        Disable-DockerStartupDashboard
        $result = Invoke-Native docker @('desktop','start','--detach') -AllowFailure -TimeoutSeconds 20
        if ($result.Code -ne 0) {
            $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
            if (-not (Test-Path -LiteralPath $desktop)) {
                throw 'Docker Desktop не найден.'
            }
            Start-Process -FilePath $desktop -WindowStyle Hidden
        }
        $until = [DateTime]::UtcNow.AddSeconds(120)
        while (-not (Test-DockerReady)) {
            if ([DateTime]::UtcNow -gt $until) { throw 'Docker не запустился за отведённое время.' }
            Start-Sleep -Seconds 2
        }
    }
    $endpoint = (Invoke-Native docker @('context','inspect','--format','{{.Endpoints.docker.Host}}')).Out.Trim()
    if ($endpoint -notlike 'npipe:*') { throw 'Текущий контекст Docker не является локальным контекстом Docker Desktop.' }
}

function Get-ManagedContainer([string]$Name, [string]$Root) {
    $list = Invoke-Native docker @('container','ls','-a','--format','{{.Names}}')
    if (@($list.Out -split '\r?\n') -notcontains $Name) { return $null }
    $item = @((Invoke-Native docker @('inspect',$Name)).Out | ConvertFrom-Json)[0]
    $labels = $item.Config.Labels
    if (-not $labels -or -not $labels.PSObject.Properties['io.so101.project'] -or
        $labels.'io.so101.project' -ne 'so101-docker' -or
        -not $labels.PSObject.Properties['io.so101.launcher-root'] -or
        $labels.'io.so101.launcher-root' -ne $Root) {
        throw "Контейнер '$Name' не принадлежит этому проекту. Он не будет остановлен или удалён."
    }
    return $item
}

function Stop-ManagedContainer($Item) {
    if ($Item.State.Running) {
        Write-Host 'Остановка контейнера...' -ForegroundColor Cyan
        [void](Invoke-Native docker @('stop','--time','20',$Item.Id) -TimeoutSeconds 40)
        $stopped = @((Invoke-Native docker @('inspect',$Item.Id)).Out | ConvertFrom-Json)[0]
        if ($stopped.State.Running) { throw 'Контейнер не остановился.' }
        if ($stopped.State.ExitCode -eq 137) {
            Write-Warning 'Контейнер завершился с кодом 137. Процессы могли быть завершены принудительно; несохранённые данные могли потеряться.'
        }
        Write-Host 'Контейнер остановлен.' -ForegroundColor Red
    }
}

function Remove-ManagedContainer($Item) {
    Stop-ManagedContainer $Item
    [void](Invoke-Native docker @('rm',$Item.Id))
    $ids = (Invoke-Native docker @('container','ls','-aq','--no-trunc')).Out -split '\r?\n'
    if ($ids -contains $Item.Id) { throw 'Старый контейнер не удалён. Создание нового отменено.' }
}

function Read-UsbConfig([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try {
        $config=Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($config.Schema -notin @(1,2) -or @($config.Devices).Count -notin @(1,2,3,4)) { throw 'Неверная версия или число устройств.' }
        if ($config.Schema -eq 1 -and @($config.Devices).Count -ne 4) { throw 'В старом формате ожидаются четыре устройства.' }
        $ids=@{}; $roles=@{}; $devices=@()
        foreach ($device in $config.Devices) {
            if ($device.InstanceId -notmatch '^USB\\VID_[0-9A-F]{4}&PID_[0-9A-F]{4}[^\\]*\\[^\r\n]+$' -or
                $device.Kind -notin @('serial','camera') -or $ids.ContainsKey($device.InstanceId)) { throw 'Неверное или повторное устройство.' }
            $role=''
            if ($device.PSObject.Properties['Role']) { $role=[string]$device.Role }
            $allowed=@('leader','follower'); if ($device.Kind -eq 'camera') { $allowed=@('top','front') }
            if ($role -and ($role -notin $allowed -or $roles.ContainsKey($role))) { throw 'Неверная или повторная роль.' }
            if ($role) { $roles[$role]=$true }
            $ids[$device.InstanceId]=$true
            $devices += [pscustomobject]@{InstanceId=$device.InstanceId; Kind=$device.Kind; Role=$role;
                Vid=$device.Vid; Pid=$device.Pid; Description=$device.Description}
        }
        if (@($devices | Where-Object Kind -eq 'serial').Count -gt 2) { throw 'В конфигурации больше двух рук.' }
        if (@($devices | Where-Object Kind -eq 'camera').Count -gt 2) { throw 'В конфигурации больше двух камер.' }
        return [pscustomobject]@{Schema=2; Devices=$devices}
    } catch { throw "Не удалось прочитать USB-конфигурацию '$Path': $($_.Exception.Message)" }
}

function Save-UsbConfig([string]$Path, $Config, [int]$Depth=8) {
    $temporary = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [IO.File]::WriteAllText($temporary, ($Config | ConvertTo-Json -Depth $Depth), (New-Object Text.UTF8Encoding($false)))
        if (Test-Path -LiteralPath $Path) { [IO.File]::Replace($temporary, $Path, [NullString]::Value) }
        else { [IO.File]::Move($temporary, $Path) }
    } finally { if (Test-Path -LiteralPath $temporary) { [IO.File]::Delete($temporary) } }
}

function Get-UsbSnapshot {
    $state = (Invoke-Native usbipd @('state')).Out | ConvertFrom-Json
    $script:LastUsbRawSnapshot = @($state.Devices | Where-Object BusId)
    # A full PnP scan takes >1 second on some laptops. Do not perform it on
    # every poll; common serial/camera names are recognized immediately.
    $unknownKey = (@($script:LastUsbRawSnapshot | Where-Object {
        $_.Description -notmatch '(?i)camera|webcam|video|serial|uart|\bCOM\d+\b|\u043a\u0430\u043c\u0435\u0440|\u043f\u043e\u0441\u043b\u0435\u0434\u043e\u0432\u0430\u0442\u0435\u043b\u044c'
    } | ForEach-Object { $_.InstanceId + '|' + $_.Description } | Sort-Object) -join ';')
    if ($unknownKey -and ($unknownKey -ne $script:UsbUnknownKey -or
        ([DateTime]::UtcNow - $script:UsbClassCacheTime).TotalSeconds -ge 30)) {
        $script:UsbClassCache = @(Get-CimInstance Win32_PnPEntity | Where-Object { $_.PNPClass -in @('Camera','Image','Ports') })
        $script:UsbUnknownKey = $unknownKey
        $script:UsbClassCacheTime = [DateTime]::UtcNow
    }
    $classes = $script:UsbClassCache
    foreach ($item in $state.Devices) {
        if (-not $item.BusId) { continue } # persisted but unplugged
        $kind = $null
        if ($item.Description -match '(?i)camera|webcam|video|\u043a\u0430\u043c\u0435\u0440') { $kind = 'camera' }
        elseif ($item.Description -match '(?i)serial|uart|\bCOM\d+\b|\u043f\u043e\u0441\u043b\u0435\u0434\u043e\u0432\u0430\u0442\u0435\u043b\u044c') { $kind = 'serial' }
        else {
            $prefix = ($item.InstanceId -split '\\')[1]
            $matching = @($classes | Where-Object { $_.PNPDeviceID -like "USB\$prefix*" })
            if (@($matching | Where-Object { $_.PNPClass -in @('Camera','Image') }).Count) { $kind='camera' }
            elseif (@($matching | Where-Object { $_.PNPClass -eq 'Ports' }).Count) { $kind='serial' }
        }
        if (-not $kind) { continue }
        $match = [regex]::Match($item.InstanceId, '(?i)VID_([0-9A-F]{4})&PID_([0-9A-F]{4})')
        if (-not $match.Success) { continue }
        [pscustomobject]@{ InstanceId=$item.InstanceId; Kind=$kind; Vid=$match.Groups[1].Value.ToUpperInvariant()
            Pid=$match.Groups[2].Value.ToUpperInvariant(); Description=$item.Description; BusId=$item.BusId
            PersistedGuid=$item.PersistedGuid; ClientIPAddress=$item.ClientIPAddress }
    }
}

# Pure event tracker, also used by hardware-free tests.
function Update-UsbSelection($Tracker, [object[]]$Snapshot) {
    $completed = $null
    $present = @{}
    foreach ($device in $Snapshot) { $present[$device.InstanceId] = $device }
    $gone = @($Tracker.Seen.Keys | Where-Object { -not $present.ContainsKey($_) -and $Tracker.Seen[$_].Present })
    $arrived=@($Snapshot | Where-Object { -not $Tracker.Seen.ContainsKey($_.InstanceId) -or -not $Tracker.Seen[$_.InstanceId].Present })
    $expectedReturn=$false
    if ($gone.Count -eq 0 -and $arrived.Count -eq 1 -and $Tracker.Seen.ContainsKey($arrived[0].InstanceId)) {
        $expectedReturn=$Tracker.Seen[$arrived[0].InstanceId].Disconnected
    }
    if (($gone.Count -or $arrived.Count) -and -not $expectedReturn) {
        foreach ($entry in $Tracker.Seen.Values) { $entry.Disconnected=$false }
    }
    foreach ($id in $gone) {
        $Tracker.Seen[$id].Present = $false
        $Tracker.Seen[$id].Disconnected = ($gone.Count -eq 1 -and $arrived.Count -eq 0)
    }
    foreach ($device in $Snapshot) {
        $id = $device.InstanceId
        if (-not $Tracker.Seen.ContainsKey($id)) {
            $port=''; if ($device.PSObject.Properties['BusId']) { $port=[string]$device.BusId }
            $Tracker.Seen[$id] = @{ Present=$true; Disconnected=$false; Port=$port }
        } elseif (-not $Tracker.Seen[$id].Present) {
            if ($Tracker.Seen[$id].Disconnected -and -not $Tracker.Selected.Contains($id) -and -not $completed -and
                (-not $Tracker.Seen[$id].Port -or $Tracker.Seen[$id].Port -eq $device.BusId)) {
                $Tracker.Selected[$id] = $device
                $completed = $device
            }
            $Tracker.Seen[$id].Present = $true
            $Tracker.Seen[$id].Disconnected = $false
            if ($device.PSObject.Properties['BusId']) { $Tracker.Seen[$id].Port=[string]$device.BusId }
        }
    }
    # Always finish the snapshot: another camera can appear in the same poll.
    return $completed
}

function Select-UsbDevices([string]$Group='all', [string]$LogPath='', [string]$CameraRole='', [string]$ArmRole='') {
    $roles=@('leader','follower','top','front')
    if ($Group -eq 'arms') { $roles=@('leader','follower') }
    if ($Group -eq 'cameras') { $roles=@('top','front') }
    if ($CameraRole) { $roles=@($roles | Where-Object { $_ -notin @('top','front') -or $_ -eq $CameraRole }) }
    if ($ArmRole) { $roles=@($roles | Where-Object { $_ -notin @('leader','follower') -or $_ -eq $ArmRole }) }
    $names=@{leader='ведущей руки leader'; follower='ведомой руки follower'; top='верхней камеры top'; front='фронтальной камеры front'}
    Write-Host 'Определение USB-устройств. Ctrl+C отменяет настройку без замены конфигурации.' -ForegroundColor White
    $chosen=[ordered]@{}; $result=@()
    if ($LogPath) { [IO.File]::WriteAllText($LogPath,'',(New-Object Text.UTF8Encoding($false))) }
    foreach ($role in $roles) {
        $kind='serial'; if ($role -in @('top','front')) { $kind='camera' }
        $tracker=@{Seen=@{}; Selected=[ordered]@{}}
        foreach ($id in $chosen.Keys) { $tracker.Selected[$id]=$chosen[$id] }
        $previous=$null; $lastLogKey=$null; $selected=$null
        while (-not $selected) {
            $snapshot=@(Get-UsbSnapshot | Where-Object Kind -eq $kind)
            $current=@{}; foreach ($device in $snapshot) { $current[$device.InstanceId]=$device }
            if ($null -eq $previous) {
                Write-Host "`nОжидание $($names[$role]). " -ForegroundColor Cyan -NoNewline
                Write-Host 'Отключите её USB-кабель, дождитесь сообщения и подключите обратно.' -ForegroundColor White
                Write-Host 'Если устройство пока не подключено: подключите, дождитесь обнаружения, затем отключите и подключите снова.' -ForegroundColor White
            } else {
                $removed=@($previous.Keys | Where-Object { -not $current.ContainsKey($_) })
                $added=@($snapshot | Where-Object { -not $previous.ContainsKey($_.InstanceId) })
                foreach ($id in $removed) {
                    Write-Host ("Отключено: {0} [{1}]. Ожидание подключения в тот же разъём." -f $previous[$id].Description,$previous[$id].BusId) -ForegroundColor Yellow
                }
                if (($removed.Count+$added.Count) -gt 1) {
                    Write-Warning 'Состояние нескольких USB-устройств изменилось одновременно. Порядок не определён.'
                }
                foreach ($device in $added) {
                    if ($chosen.Contains($device.InstanceId)) {
                        Write-Host "Устройство уже назначено роли $($chosen[$device.InstanceId].Role)." -ForegroundColor Yellow
                    } elseif (-not $tracker.Seen.ContainsKey($device.InstanceId)) {
                        Write-Host "Обнаружено USB: $($device.Description) [$($device.BusId)]" -ForegroundColor Yellow
                    } elseif ($tracker.Seen[$device.InstanceId].Port -ne $device.BusId) {
                        Write-Warning 'Устройство подключено в другой разъём. Цикл не засчитан.'
                    } else {
                        Write-Host "Подключено обратно: $($device.Description) [$($device.BusId)]" -ForegroundColor Yellow
                    }
                }
            }
            $selected=Update-UsbSelection $tracker $snapshot
            $logKey=(@($script:LastUsbRawSnapshot | ForEach-Object { $_.InstanceId+'|'+$_.BusId+'|'+$_.Description } | Sort-Object)-join ';')
            if ($LogPath -and ($logKey -ne $lastLogKey -or $selected)) {
                $event=[ordered]@{Time=[DateTime]::UtcNow.ToString('o'); ExpectedRole=$role; Candidates=$snapshot; ConnectedUsb=$script:LastUsbRawSnapshot}
                [IO.File]::AppendAllText($LogPath,(($event | ConvertTo-Json -Depth 8 -Compress)+[Environment]::NewLine),(New-Object Text.UTF8Encoding($false)))
                $lastLogKey=$logKey
            }
            $previous=$current
            if (-not $selected) { Start-Sleep -Milliseconds 200 }
        }
        $assigned=[pscustomobject]@{InstanceId=$selected.InstanceId; Kind=$kind; Role=$role;
            Vid=$selected.Vid; Pid=$selected.Pid; Description=$selected.Description}
        $chosen[$assigned.InstanceId]=$assigned; $result+=$assigned
        Write-Host "Назначено: $role — $($assigned.Description)" -ForegroundColor Green
    }
    Write-Host
    return $result
}

function Merge-UsbRoles($Existing, [object[]]$Selected, [string]$Group, [string]$CameraRole='', [string]$ArmRole='') {
    $keep=@()
    if ($Existing) {
        # An empty role replaces the whole group. An omitted group keeps existing settings.
        $replace=@{}
        if ($Group -ne 'cameras') { $replace['serial']=$ArmRole }
        if ($Group -ne 'arms') { $replace['camera']=$CameraRole }
        $selectedIds=@($Selected | ForEach-Object InstanceId)
        $keep=@(foreach ($device in $Existing.Devices) {
            if ($device.InstanceId -in $selectedIds) { continue }
            $role=$replace[$device.Kind]
            if (-not $replace.ContainsKey($device.Kind) -or ($role -and $device.Role -and $device.Role -ne $role)) {
                $device
            }
        })
    }
    return [pscustomobject]@{Schema=2; Devices=$keep+@($Selected)}
}

function Invoke-UsbProbe([string]$Mode, [object[]]$Payload, [string]$Image, [string]$Root, [object[]]$Nodes=@()) {
    $name = 'so101-usb-probe-' + [Guid]::NewGuid().ToString('N')
    $arguments = @('run','--rm','-i','--name',$name,'--label','io.so101.probe=true','--network','none')
    if ($Mode -in @('scan','nodes')) {
        $arguments += @('--privileged','--user','0:0','--mount','type=bind,source=/dev,target=/host-dev')
    } else {
        foreach ($node in $Nodes) { $arguments += @('--device',($node.Source+':'+$node.Target+':rwm')) }
    }
    $arguments += @('--entrypoint','python',$Image,'-',$Mode)
    if ($Mode -ne 'scan') {
        $json = ConvertTo-Json -InputObject @($Payload) -Depth 8 -Compress
        $arguments += [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
    }
    try {
        $script = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'windows_usb.py') -Raw -Encoding UTF8
        $result = Invoke-Native docker $arguments -InputText $script -TimeoutSeconds 90
        return ($result.Out | ConvertFrom-Json)
    } finally {
        [void](Invoke-Native docker @('rm','-f',$name) -AllowFailure -TimeoutSeconds 15)
    }
}

function Get-CurrentUsbDevice($Saved) {
    $state=(Invoke-Native usbipd @('state')).Out | ConvertFrom-Json
    $devices=@($state.Devices | Where-Object { $_.BusId -and $_.InstanceId -eq $Saved.InstanceId })
    if ($devices.Count -gt 1) { throw "Несколько USB-устройств имеют один сохранённый идентификатор: $($Saved.Description). Подключение отменено." }
    if ($devices.Count -eq 1) {
        if ($devices[0].BusId -notmatch '^\d+-\d+$') { throw 'Неверный формат USB BUSID.' }
        return $devices[0]
    }
    return $null
}

function Wait-UsbDeviceReady($Saved, [int]$TimeoutSeconds=15, [switch]$AfterDetach) {
    $until=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $stableBus=''; $stableSince=[DateTime]::MinValue
    do {
        $current=Get-CurrentUsbDevice $Saved
        if ($current -and (-not $AfterDetach -or -not $current.ClientIPAddress)) {
            if (-not $AfterDetach) { return $current }
            # Windows resets/re-enumerates the port after detach. Linux node
            # removal alone is not proof that Windows is ready for attach.
            if ($current.BusId -ne $stableBus) { $stableBus=$current.BusId; $stableSince=[DateTime]::UtcNow }
            if (([DateTime]::UtcNow-$stableSince).TotalMilliseconds -ge 1000) { return $current }
        } else { $stableBus=''; $stableSince=[DateTime]::MinValue }
        if ([DateTime]::UtcNow -ge $until) { break }
        Start-Sleep -Milliseconds 300
    } while ($true)
    throw "Windows не вернула устройство за $TimeoutSeconds секунд: $($Saved.Description)."
}

function Invoke-UsbAttachWithRetry($Saved,[string]$Distro) {
    $lastError=''
    for ($attempt=1; $attempt -le 6; $attempt++) {
        # Never reuse a BUSID captured before a reset or a failed attach.
        $device=Wait-UsbDeviceReady $Saved
        if ($device.ClientIPAddress) { return $device }
        $attached=Invoke-Native usbipd @('attach','--wsl',$Distro,'--busid',$device.BusId) -AllowFailure -TimeoutSeconds 45
        if ($attached.Code -eq 0) { return $device }
        $lastError=($attached.Err+' '+$attached.Out).Trim()
        if ($lastError -notmatch '(?i)no device with busid|device.+not found|device.+not connected') {
            throw "Не удалось подключить $($Saved.Description): $lastError"
        }
        if ($attempt -lt 6) {
            Write-Host "Windows ещё переопределяет USB: $($Saved.Description). Повторное подключение ($attempt/6)..." -ForegroundColor Yellow
            Start-Sleep -Milliseconds 700
        }
    }
    throw "Устройство не стало доступно после повторных попыток: $($Saved.Description). $lastError"
}

function Get-UsbDeviceMapping($Saved, [string]$Distro, [string]$Image, [string]$Root, [switch]$AllowPartial) {
    if ($AllowPartial) {
        $device=Get-CurrentUsbDevice $saved
        if (-not $device) { return $null }
    } else { $device=Wait-UsbDeviceReady $saved }
    if (-not $device.PersistedGuid) {
        Write-Host "Разрешение общего доступа к USB: $($saved.Description). Windows может запросить права администратора." -ForegroundColor Cyan
        $bind = Invoke-Native usbipd @('bind','--busid',$device.BusId) -AllowFailure
        if ($bind.Code -ne 0) {
            $executable = (Get-Command usbipd -CommandType Application).Source
            $elevated = Start-Process -FilePath $executable -ArgumentList @('bind','--busid',$device.BusId) -Verb RunAs -WindowStyle Hidden -Wait -PassThru
            if ($elevated.ExitCode -ne 0) { throw 'Общий доступ к USB не разрешён. Старая конфигурация сохранена.' }
        }
    }
    $device=Wait-UsbDeviceReady $saved
    $before = @(Invoke-UsbProbe scan @() $Image $Root)
    if ($device.ClientIPAddress -and $saved.Kind -eq 'serial') {
        $serial=($saved.InstanceId -split '\\')[-1]
        $existing=@($before | Where-Object {
            $_.Vid -eq $saved.Vid -and $_.Pid -eq $saved.Pid -and $_.Serial -eq $serial -and
            @($_.Nodes | Where-Object Kind -eq 'serial').Count -eq 1
        })
        if ($existing.Count -eq 1) {
            return [pscustomobject]@{Key=$existing[0].Key; DeviceNumber=$existing[0].DeviceNumber;
                Vid=$saved.Vid; Pid=$saved.Pid; Kind=$saved.Kind; Role=$saved.Role}
        }
    }
    if ($device.ClientIPAddress) {
        # Only during explicit recreation/setup; never on "enter existing".
        [void](Invoke-Native usbipd @('detach','--busid',$device.BusId))
        $count = @($before | Where-Object { $_.Vid -eq $saved.Vid -and $_.Pid -eq $saved.Pid }).Count
        $until = [DateTime]::UtcNow.AddSeconds(15)
        do {
            $before = @(Invoke-UsbProbe scan @() $Image $Root)
            if (@($before | Where-Object { $_.Vid -eq $saved.Vid -and $_.Pid -eq $saved.Pid }).Count -lt $count) { break }
            if ([DateTime]::UtcNow -gt $until) { throw 'Docker не обнаружил отключение USB.' }
            Start-Sleep -Milliseconds 500
        } while ($true)
        [void](Wait-UsbDeviceReady $saved -AfterDetach)
    }
    $knownKeys = @($before | ForEach-Object { $_.Key })
    if (-not $AllowPartial) { Write-Host "Подключение USB: $($saved.Description)" -ForegroundColor Cyan }
    [void](Invoke-UsbAttachWithRetry $saved $Distro)
    $until = [DateTime]::UtcNow.AddSeconds(20)
    do {
        $after = @(Invoke-UsbProbe scan @() $Image $Root)
        $new = @($after | Where-Object { $_.Key -notin $knownKeys -and $_.Vid -eq $saved.Vid -and $_.Pid -eq $saved.Pid })
        if ($new.Count -gt 1) { throw 'Одновременно появилось несколько USB-устройств.' }
        if ($new.Count -eq 1) { break }
        if ([DateTime]::UtcNow -gt $until) { throw 'Устройство USB подключено к WSL и недоступно в Docker.' }
        Start-Sleep -Milliseconds 500
    } while ($true)
    return [pscustomobject]@{Key=$new[0].Key; DeviceNumber=$new[0].DeviceNumber;
        Vid=$saved.Vid; Pid=$saved.Pid; Kind=$saved.Kind; Role=$saved.Role}
}

function Get-AvailableUsbNodes($Saved, [string]$Distro, [string]$Image, [string]$Root) {
    try {
        $deviceMap=Get-UsbDeviceMapping $Saved $Distro $Image $Root -AllowPartial
        if (-not $deviceMap) { return }
        $candidates=@(Invoke-UsbProbe nodes @($deviceMap) $Image $Root)
        $seen=@(Invoke-UsbProbe check-nodes $candidates $Image $Root $candidates)
        if ($seen.Count -eq 0) { throw 'Драйвер не предоставил доступный порт или видеовход.' }
        if (-not $deviceMap.Role) { return $seen }
        if ($deviceMap.Kind -eq 'serial' -and $seen.Count -ne 1) { throw 'Найдено несколько последовательных портов для одной роли.' }
        $selected=$seen | Sort-Object { [int]($_.Target -replace '^.*?(\d+)$','$1') } | Select-Object -First 1
        $selected.Target='/dev/so101-'+$deviceMap.Role
        return $selected
    } catch {
        $description=$Saved.Description
        if ($Saved.Role) { $description=$Saved.Role }
        Write-Warning "${description}: $($_.Exception.Message)"
    }
}

function Connect-UsbDevices($Config, [string]$Distro, [string]$Image, [string]$Root, [switch]$AllowPartial) {
    Ensure-Usbipd
    $kernel = (Invoke-Native docker @('info','--format','{{.KernelVersion}}')).Out
    if ($kernel -notmatch '(?i)WSL2') { throw 'Для USB требуется Docker Desktop с движком WSL2.' }
    if (-not $Distro) {
        $names = (Invoke-Native wsl @('--list','--quiet')).Out.Replace([string][char]0,'') -split '\r?\n'
        $Distro = @($names | Where-Object { $_.Trim() -and $_ -notlike 'docker-desktop*' } | Select-Object -First 1) -join ''
    }
    if (-not $Distro) { throw 'Дистрибутив WSL для проброса USB не найден.' }
    $wslKernel = (Invoke-Native wsl @('--distribution',$Distro,'--exec','uname','-r') -TimeoutSeconds 30).Out
    if ($wslKernel -notmatch '(?i)WSL2') { throw "Дистрибутив '$Distro' должен использовать WSL2." }
    if ($AllowPartial) {
        # Report each role as soon as its device is visible to Docker.
        $byRole=@{}
        foreach ($saved in $Config.Devices) {
            if ($saved.Role) { $byRole[$saved.Role]=$saved }
        }
        foreach ($role in $script:UsbRoles) {
            if (-not $byRole.ContainsKey($role)) {
                Write-UsbStatus $role 'конфигурация не найдена'
                continue
            }
            $nodes=@(Get-AvailableUsbNodes $byRole[$role] $Distro $Image $Root)
            if ($nodes.Count) {
                Write-UsbStatus $role 'подключено'
                $nodes
            } else {
                Write-UsbStatus $role 'не удалось подключить'
            }
        }
        foreach ($saved in $Config.Devices | Where-Object { -not $_.Role }) {
            Get-AvailableUsbNodes $saved $Distro $Image $Root
        }
        return
    }
    $mapped=@(foreach ($saved in $Config.Devices) { Get-UsbDeviceMapping $saved $Distro $Image $Root })
    $nodes = @(Invoke-UsbProbe nodes $mapped $Image $Root)
    $verified = Invoke-UsbProbe verify $nodes $Image $Root $nodes

    $expectedSerial=@($Config.Devices | Where-Object Kind -eq 'serial').Count
    $expectedCameras=@($Config.Devices | Where-Object Kind -eq 'camera').Count
    if ($verified.SerialDevices -ne $expectedSerial -or $verified.Cameras -ne $expectedCameras) { throw 'Проверка USB не подтвердила доступ ко всем выбранным устройствам.' }
    $usable=@()
    foreach ($node in $nodes) {
        if ($node.Kind -eq 'camera' -and $node.Role) {
            $active=@($verified.ActiveCameras | Where-Object { $_.Key -eq $node.Key -and $_.Target -eq $node.Target })
            if (-not $active.Count) { continue }
            if ($active[0].PSObject.Properties['Fourcc']) {
                $node | Add-Member -NotePropertyName Fourcc -NotePropertyValue $active[0].Fourcc
            }
        }
        if ($node.Role) { $node.Target='/dev/so101-'+$node.Role }
        $usable+=$node
    }
    return $usable
}

function Test-So101Image([string]$Image) {
    $result=Invoke-Native docker @('image','inspect',$Image) -AllowFailure
    if ($result.Code -ne 0) { return $false }
    $imageInfo=@($result.Out | ConvertFrom-Json)[0]
    $labels=$imageInfo.Config.Labels
    return ($labels -and $labels.PSObject.Properties['io.so101.interface'] -and $labels.'io.so101.interface' -eq '19')
}

function Ensure-So101Image([string]$Image,[string]$Root) {
    if (Test-So101Image $Image) { return }
    if ($Image -ne 'so101:cpu-v1') { throw 'Для указанного образа требуется интерфейс SO-101 версии 19.' }

    $archive=Join-Path $Root 'so101-windows.tar'
    if (Test-Path -LiteralPath $archive -PathType Leaf) {
        Write-Host 'Загрузка образа SO-101 из архива...' -ForegroundColor Cyan
        [void](Invoke-Native docker @('image','load','--input',$archive) -TimeoutSeconds 600)
        if (-not (Test-So101Image $Image)) { throw 'В архиве нет совместимого образа SO-101.' }
        Write-Host 'Образ SO-101 загружен.' -ForegroundColor Green
        return
    }

    Write-Host 'Сборка или обновление образа SO-101. Первая сборка может занять несколько минут.' -ForegroundColor Cyan
    & docker build --tag $Image $Root
    if ($LASTEXITCODE -ne 0) { throw 'Сборка образа завершилась ошибкой. Контейнер не удалён.' }
}

function Write-RoleManifest([string]$Workspace,[object[]]$Nodes,[string[]]$ConfiguredRoles=@(),[string]$CameraFormat='') {
    [void][IO.Directory]::CreateDirectory((Join-Path $Workspace 'config'))
    $manifest=[pscustomobject]@{ConfiguredRoles=$ConfiguredRoles; Devices=@($Nodes | Where-Object Role | ForEach-Object {
        $entry=[ordered]@{Role=$_.Role; Kind=$_.Kind; Path=$_.Target}
        if ($_.PSObject.Properties['Key']) { $entry.Key=$_.Key; $entry.DeviceNumber=$_.DeviceNumber }
        if ($_.Kind -eq 'camera' -and $CameraFormat) { $entry.Fourcc=$CameraFormat }
        elseif ($_.PSObject.Properties['Fourcc']) { $entry.Fourcc=$_.Fourcc }
        [pscustomobject]$entry
    })}
    Save-UsbConfig (Join-Path $Workspace 'config\devices.json') $manifest
}

function Write-UsbStatus([string]$Role, [string]$Status) {
    $color='Yellow'
    if ($Status -eq 'подключено') { $color='Green' }
    Write-Host "  ${Role}: " -ForegroundColor White -NoNewline
    Write-Host $Status -ForegroundColor $color
}

function Generate-HostProfiles([string]$Workspace,[string]$Image) {
    $probe='so101-config-build-'+[Guid]::NewGuid().ToString('N')
    try {
        [void](Invoke-Native docker @('run','--rm','--name',$probe,'--network','none',
            '--mount',('type=bind,source='+$Workspace+',target=/workspace'),
            '--entrypoint','so101',$Image,'generate-configs') -TimeoutSeconds 30)
    } finally { [void](Invoke-Native docker @('rm','-f',$probe) -AllowFailure) }
}

function Get-So101FileHash([string]$Path) {
    $hash=[Security.Cryptography.SHA256]::Create()
    try {
        $stream=[IO.File]::OpenRead($Path)
        try { return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
        finally { $stream.Dispose() }
    } finally { $hash.Dispose() }
}

function Get-RerunExecutable {
    $version='0.33.1'
    $sha256='CC16FDBAB021DFF26F5BC726A0DED19203AF7CA6A0866D17E0E177C7311BCE20'
    $directory=Join-Path $env:LOCALAPPDATA "SO101Docker\Rerun\$version"
    $exe=Join-Path $directory 'rerun.exe'
    [void][IO.Directory]::CreateDirectory($directory)
    if ((Test-Path -LiteralPath $exe -PathType Leaf) -and (Get-So101FileHash $exe) -eq $sha256) { return $exe }
    $download=Join-Path $directory ([Guid]::NewGuid().ToString('N')+'.download')
    Write-Host 'Загрузка Rerun Viewer...' -ForegroundColor Cyan
    try {
        $url="https://github.com/rerun-io/rerun/releases/download/$version/rerun-cli-$version-x86_64-pc-windows-msvc.exe"
        Invoke-WebRequest -Uri $url -UseBasicParsing -OutFile $download
        if ((Get-So101FileHash $download) -ne $sha256) { throw 'Контрольная сумма Rerun Viewer не совпадает.' }
        Move-Item -LiteralPath $download -Destination $exe -Force
    } finally {
        if (Test-Path -LiteralPath $download) { Remove-Item -LiteralPath $download -Force }
    }
    return $exe
}

function Open-So101RerunViewer([string]$ContainerId,[string]$Renderer) {
    $binding=Invoke-Native docker @('port',$ContainerId,'9876/tcp') -AllowFailure
    if ($binding.Code -ne 0 -or $binding.Out.Trim() -notmatch '^127\.0\.0\.1:(\d+)$') {
        throw 'Локальный порт Rerun в контейнере не найден.'
    }
    $address="rerun+http://127.0.0.1:$($Matches[1])/proxy"
    $exe=Get-RerunExecutable
    [void](Invoke-Native docker @('exec',$ContainerId,'so101','rerun-server'))
    $info=New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName=$exe
    $arguments=@('--connect',$address,'--renderer',$Renderer,'--memory-limit','384MB')
    $info.Arguments=(($arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' ')
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    [void]$info.EnvironmentVariables.Remove('WGPU_BACKEND')
    $process=[System.Diagnostics.Process]::Start($info)
    try {
        if ($process.WaitForExit(750) -and $process.ExitCode -ne 0) { throw "Rerun Viewer завершился с кодом $($process.ExitCode)." }
    } finally { $process.Dispose() }
}

function Invoke-So101Launcher([string]$ProjectRoot,[string[]]$Arguments) {
    if ($null -eq $Arguments) { $Arguments=@() }
    $root=[IO.Path]::GetFullPath($ProjectRoot).TrimEnd('\')
    $command='start'; $group='all'; $arms=$false; $cameras=$false; $noUsb=$false; $noShell=$false; $distro=''; $cameraFormat=''; $cameraRole=''; $armRole=''; $renderer=''
    if ($Arguments.Count -eq 0) { $command='help' }
    if ($Arguments.Count -gt 0 -and $Arguments[0] -notlike '-*') { $command=$Arguments[0]; $Arguments=@($Arguments | Select-Object -Skip 1) }
    if ($command -eq 'dataset' -and $Arguments.Count -eq 1 -and $Arguments[0] -eq 'stop') {
        $command='dataset-stop'; $Arguments=@()
    }
    for ($index=0; $index -lt $Arguments.Count; $index++) {
        switch ($Arguments[$index]) {
            '--arms' { $arms=$true; $group='arms' }
            '--cameras' { $cameras=$true; $group='cameras' }
            '--arm-role' {
                $index++
                if ($index -ge $Arguments.Count -or $Arguments[$index] -notin @('leader','follower')) {
                    throw 'Отсутствует или недопустимо значение --arm-role. Допустимые значения: leader, follower.'
                }
                $armRole=$Arguments[$index].ToLowerInvariant()
            }
            '--camera-role' {
                $index++
                if ($index -ge $Arguments.Count -or $Arguments[$index] -notin @('top','front')) {
                    throw 'Отсутствует или недопустимо значение --camera-role. Допустимые значения: top, front.'
                }
                $cameraRole=$Arguments[$index].ToLowerInvariant()
            }
            '--no-usb' { $noUsb=$true }
            '--no-shell' { $noShell=$true }
            '--camera-format' {
                $index++
                if ($index -ge $Arguments.Count -or $Arguments[$index] -notin @('MJPG','YUYV')) {
                    throw 'Отсутствует или недопустимо значение --camera-format. Допустимые значения: MJPG, YUYV.'
                }
                $cameraFormat=$Arguments[$index].ToUpperInvariant()
            }
            '--distro' { $index++; if ($index -ge $Arguments.Count) { throw 'Отсутствует значение параметра --distro.' }; $distro=$Arguments[$index] }
            '--renderer' {
                $index++
                if ($index -ge $Arguments.Count -or $Arguments[$index] -notin @('vulkan','gl')) {
                    throw 'Параметр --renderer принимает vulkan или gl.'
                }
                $renderer=$Arguments[$index].ToLowerInvariant()
            }
            '--help' { $command='help' }
            default { throw "Неизвестный параметр: $($Arguments[$index])." }
        }
    }
    if ($command -eq 'help') {
        Write-Host 'команды вне контейнера' -ForegroundColor White
        Write-Host '  so101 start [--no-usb] [--no-shell] [--distro Ubuntu] [--camera-format MJPG|YUYV]' -ForegroundColor White
        Write-Host '  so101 setup-usb [--arms | --cameras] [--arm-role leader|follower] [--camera-role top|front] [--distro Ubuntu]' -ForegroundColor White
        Write-Host '  so101 stop' -ForegroundColor White
        Write-Host '  so101 status' -ForegroundColor White
        Write-Host '  so101 viewer [--renderer vulkan|gl]' -ForegroundColor White
        Write-Host '  so101 dataset stop' -ForegroundColor White
        Write-Host 'setup-usb настраивает руки и камеры. --arm-role и --camera-role выбирают одно устройство в каждой группе.' -ForegroundColor White
        return
    }
    if ($command -notin @('start','stop','status','setup-usb','viewer','dataset-stop')) { throw "Неизвестная команда: $command." }
    if ($arms -and $cameras) { throw 'Параметры --arms и --cameras несовместимы.' }
    if (($arms -or $cameras) -and $command -ne 'setup-usb') { throw '--arms и --cameras используются с командой setup-usb.' }
    if ($armRole -and ($command -ne 'setup-usb' -or $cameras)) { throw 'Параметр --arm-role доступен только для настройки рук.' }
    if ($cameraRole -and ($command -ne 'setup-usb' -or $arms)) { throw 'Параметр --camera-role доступен только для настройки камер.' }
    if ($cameraFormat -and $command -ne 'start') { throw '--camera-format используется с командой start.' }
    if ($renderer -and $command -ne 'viewer') { throw '--renderer используется с командой viewer.' }
    if ($command -eq 'setup-usb' -and ($noUsb -or $noShell)) { throw 'Для setup-usb не используются --no-usb и --no-shell.' }
    if ($command -in @('stop','status','viewer','dataset-stop') -and ($noUsb -or $noShell -or $distro)) { throw "Команда $command не принимает параметры запуска." }
    $name='so101-workspace'; $image='so101:cpu-v1'
    if ($env:SO101_CONTAINER_NAME) { $name=$env:SO101_CONTAINER_NAME }
    if ($env:SO101_IMAGE) { $image=$env:SO101_IMAGE }
    if ($name -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.-]+$') { throw 'Недопустимое имя контейнера.' }
    if ($command -eq 'status') {
        $running=$false
        try {
            $result=Invoke-Native docker @('ps','--filter','label=io.so101.project=so101-docker',
                '--filter',('label=io.so101.launcher-root='+$root),'--format','{{.Names}}') -AllowFailure -TimeoutSeconds 10
            $running=($result.Code -eq 0 -and ($result.Out -split '\r?\n') -contains $name)
        } catch {
            # Status also works when Docker is not installed or responsive.
        }
        if ($running) { Write-Host 'Контейнер запущен.' -ForegroundColor Green }
        else { Write-Host 'Контейнер остановлен.' -ForegroundColor Red }
        return
    }
    if ($command -in @('viewer','dataset-stop')) {
        if (-not (Test-DockerReady)) { throw 'Docker не запущен.' }
        $item=Get-ManagedContainer $name $root
        if (-not $item -or -not $item.State.Running) { throw 'Контейнер не запущен.' }
        if ($command -eq 'dataset-stop') {
            $request=Invoke-Native docker @('exec',$item.Id,'so101','dataset','stop')
            Write-Host $request.Out.Trim() -ForegroundColor Cyan
            return
        }
        if (-not $item.Config.Labels.PSObject.Properties['io.so101.interface'] -or
            $item.Config.Labels.'io.so101.interface' -ne '19') {
            throw 'Запущен контейнер со старой версией SO-101.'
        }
        if (-not $renderer) { $renderer='vulkan' }
        Open-So101RerunViewer $item.Id $renderer
        return
    }
    $state=Join-Path $root '.launcher'; $configPath=Join-Path $state 'usb.json'
    $lock=Enter-LauncherLock $state; $containerId=$null
    try {
        if ($command -eq 'stop') {
            if (-not (Test-DockerReady)) { Write-Host 'Docker не запущен. Команда остановки не отправлялась.' -ForegroundColor Yellow; return }
            Start-DockerEngine
            $item=Get-ManagedContainer $name $root
            if (-not $item) { Write-Host 'Контейнер проекта ещё не создан.' -ForegroundColor Yellow }
            elseif (-not $item.State.Running) { Write-Host 'Контейнер уже остановлен.' -ForegroundColor Red }
            else { Stop-ManagedContainer $item }
            return
        }
        Start-DockerEngine
        $item=Get-ManagedContainer $name $root
        if ($command -eq 'setup-usb') {
            if ($item -and $item.State.Running) {
                $confirm=Read-Host 'Настройка USB требует остановки текущего контейнера и его процессов. Остановить? [y/N]'
                if ($confirm.Trim() -notmatch '^(?i:y|yes|да|д)$') { Write-Host 'Настройка отменена. Контейнер не изменён.' -ForegroundColor Yellow; return }
            }
            Ensure-Usbipd
            if ($item -and $item.State.Running) { Stop-ManagedContainer $item }
            Ensure-So101Image $image $root
            $existing=$null
            try { $existing=Read-UsbConfig $configPath }
            catch {
                if ($group -ne 'all') { throw 'Частичная настройка USB невозможна: сохранённая конфигурация повреждена.' }
                Write-Warning 'Старая конфигурация повреждена. Полная настройка заменит её только после успешного завершения.'
            }
            $selected=@(Select-UsbDevices $group (Join-Path $state 'usb-setup.log') -CameraRole $cameraRole -ArmRole $armRole)
            # Validate the selected group only; the other group can be unplugged.
            $selection=[pscustomobject]@{Schema=2; Devices=$selected}
            $verifiedNodes=@(Connect-UsbDevices $selection $distro $image $root)
            $cameraFormats=@{}
            foreach ($node in $verifiedNodes) {
                if ($node.Role -and $node.PSObject.Properties['Fourcc']) { $cameraFormats[$node.Role]=$node.Fourcc }
            }
            $merged=Merge-UsbRoles $existing $selected $group -CameraRole $cameraRole -ArmRole $armRole
            $workspace=Join-Path $root 'workspace'
            $roleNodes=@($merged.Devices | Where-Object Role | ForEach-Object {
                $node=[ordered]@{Role=$_.Role; Kind=$_.Kind; Target=('/dev/so101-'+$_.Role)}
                if ($cameraFormats.ContainsKey($_.Role)) { $node.Fourcc=$cameraFormats[$_.Role] }
                [pscustomobject]$node
            })
            Write-RoleManifest $workspace $roleNodes @($roleNodes | ForEach-Object Role)
            Generate-HostProfiles $workspace $image
            Save-UsbConfig $configPath $merged
            Write-Host 'USB-настройки сохранены.' -ForegroundColor Green
            return
        }
        if ($item -and $item.State.Running) {
            Write-Host 'Контейнер уже работает:' -ForegroundColor Yellow
            Write-Host '1 — Остановить, удалить и создать новый' -ForegroundColor White
            Write-Host '2 — Открыть ещё одну консоль в текущем контейнере' -ForegroundColor White
            do { $choice=Read-Host 'Введите 1 или 2' } while ($choice -notin @('1','2'))
            if ($choice -eq '2') {
                if ($noUsb) { Write-Warning 'Существующий контейнер сохраняет свои USB-настройки; --no-usb не применяется.' }
                if ($cameraFormat) { Write-Warning 'Формат камер меняется при пересоздании контейнера.' }
                $containerId=$item.Id
            } else {
                $confirm=Read-Host 'Текущие процессы и консоли будут завершены. Файлы /workspace сохранятся. Продолжить? [y/N]'
                if ($confirm.Trim() -notmatch '^(?i:y|yes|да|д)$') { Write-Host 'Отменено. Контейнер не изменён.' -ForegroundColor Yellow; return }
            }
        }
        if (-not $containerId) {
            Ensure-So101Image $image $root
            if ($item) { Remove-ManagedContainer $item }
            Write-Host 'Подключение устройств к контейнеру...' -ForegroundColor Cyan
            $config=$null; $nodes=@()
            try { $config=Read-UsbConfig $configPath }
            catch { if (-not $noUsb) { Write-Warning $_.Exception.Message } }
            $configuredRoles=@()
            if ($config) { $configuredRoles=@($config.Devices | Where-Object Role | ForEach-Object Role) }
            $statusesReported=$false
            if ($config -and -not $noUsb) {
                if (@($config.Devices | Where-Object { -not $_.Role }).Count) {
                    Write-Warning 'В сохранённой конфигурации есть USB-устройства без ролей.'
                }
                try {
                    $nodes=@(Connect-UsbDevices $config $distro $image $root -AllowPartial)
                    $statusesReported=$true
                } catch {
                    Write-Warning "Проброс USB недоступен. Контейнер будет запущен без USB. $($_.Exception.Message)"
                }
            }
            if (-not $statusesReported) {
                foreach ($role in $script:UsbRoles) {
                    $status='конфигурация не найдена'
                    if ($noUsb) { $status='пропущено (--no-usb)' }
                    elseif ($role -in $configuredRoles) { $status='не удалось подключить' }
                    Write-UsbStatus $role $status
                }
            }
            $workspace=Join-Path $root 'workspace'
            Write-RoleManifest $workspace $nodes $configuredRoles -CameraFormat $cameraFormat
            $run=@('run','-d','--name',$name,'--label','io.so101.project=so101-docker',
                '--label',('io.so101.launcher-root='+$root),'--mount',('type=bind,source='+$workspace+',target=/workspace'),
                '--publish','127.0.0.1::9876')
            $deviceArguments=@()
            foreach ($node in $nodes) { $deviceArguments+=@('--device',($node.Source+':'+$node.Target+':rwm')) }
            $created=Invoke-Native docker ($run+$deviceArguments+@($image)) -TimeoutSeconds 60 -AllowFailure
            if ($created.Code -ne 0) {
                $details=($created.Err+' '+$created.Out).Trim()
                if (-not $nodes.Count -or $details -notmatch '(?i)gathering device information|adding (custom )?device|error configuring.*device') {
                    throw "Не удалось запустить контейнер: $details"
                }
                $failed=Get-ManagedContainer $name $root
                if ($failed -and $failed.State.Running) { throw "Docker сообщил ошибку при запуске: $details" }
                if ($failed) { Remove-ManagedContainer $failed }
                Write-Warning 'USB изменился при создании контейнера. Контейнер будет запущен без USB.'
                foreach ($role in ($nodes | Where-Object Role | Select-Object -ExpandProperty Role)) {
                    Write-UsbStatus $role 'не удалось подключить'
                }
                $nodes=@()
                Write-RoleManifest $workspace $nodes $configuredRoles
                $created=Invoke-Native docker ($run+@($image)) -TimeoutSeconds 60
            }
            $containerId=$created.Out.Trim()
            $until=[DateTime]::UtcNow.AddSeconds(15)
            do {
                $check=Get-ManagedContainer $name $root
                if (-not $check -or -not $check.State.Running) {
                    $logs=Invoke-Native docker @('logs',$containerId) -AllowFailure
                    throw "Контейнер завершился при запуске. $($logs.Out) $($logs.Err)"
                }
                $ready=Invoke-Native docker @('exec',$containerId,'test','-f','/tmp/so101-ready') -AllowFailure
                if ($ready.Code -eq 0) { break }
                if ([DateTime]::UtcNow -gt $until) { throw 'Превышено время подготовки рабочей папки.' }
                Start-Sleep -Milliseconds 300
            } while ($true)
            Write-Host "Контейнер запущен: $name." -ForegroundColor Green -NoNewline
            Write-Host " Рабочая папка на ПК: $workspace" -ForegroundColor White
        }
    } finally { $lock.Dispose() }
    if ($containerId -and -not $noShell) {
        Write-Host
        & docker exec -it --workdir /workspace $containerId bash
        if ($LASTEXITCODE -ne 0) { throw 'Консоль завершилась с ошибкой или контейнер остановлен.' }
    }
}

Export-ModuleMember -Function Invoke-So101Launcher, Update-UsbSelection, Save-UsbConfig, Read-UsbConfig, ConvertTo-NativeArgument, Merge-UsbRoles
