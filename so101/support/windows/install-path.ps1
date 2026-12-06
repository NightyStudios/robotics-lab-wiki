#Requires -Version 5.1
$ErrorActionPreference = 'Stop'

function Get-NormalizedPathEntry([string]$Entry) {
    return [Environment]::ExpandEnvironmentVariables($Entry.Trim().Trim('"')).TrimEnd('\','/')
}

function Get-UpdatedLauncherPath([string]$Original, [string]$Previous, [string]$Current) {
    $remove = @((Get-NormalizedPathEntry $Current))
    if ($Previous) { $remove += Get-NormalizedPathEntry $Previous }
    $keep = @($Original -split ';' | Where-Object {
        $_.Trim() -and (Get-NormalizedPathEntry $_) -notin $remove
    })
    return (@($keep) + $Current) -join ';'
}

function Install-LauncherPath {
    $directory = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\windows'))
    if (-not (Test-Path -LiteralPath (Join-Path $directory 'so101.cmd'))) {
        throw 'Файл so101.cmd не найден в папке установщика.'
    }
    $environment = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    $registration = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Software\SO101Docker')
    try {
        # Preserve unexpanded entries such as %LOCALAPPDATA% and their registry type.
        $original = [string]$environment.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        if ($environment.GetValueNames() -contains 'Path') { $kind = $environment.GetValueKind('Path') }
        $previous = [string]$registration.GetValue('LauncherDirectory', '')
        $updated = Get-UpdatedLauncherPath $original $previous $directory
        $environment.SetValue('Path', $updated, $kind)
        try { $registration.SetValue('LauncherDirectory', $directory) }
        catch {
            $environment.SetValue('Path', $original, $kind)
            throw
        }
    } finally {
        $environment.Dispose()
        $registration.Dispose()
    }

    # Notify Explorer and terminal applications; already open shells retain their PATH.
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class So101PathNotification {
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr SendMessageTimeout(IntPtr window, uint message,
        UIntPtr wParam, string lParam, uint flags, uint timeout, out UIntPtr result);
}
'@
    $notificationResult = [UIntPtr]::Zero
    [void][So101PathNotification]::SendMessageTimeout([IntPtr]0xffff, 0x1a,
        [UIntPtr]::Zero, 'Environment', 2, 2000, [ref]$notificationResult)
    Write-Host "Папка добавлена в пользовательский PATH: $directory" -ForegroundColor Green
}

# Dot sourcing exposes the pure path-update function for tests without registry writes.
if ($MyInvocation.InvocationName -ne '.') {
    try { Install-LauncherPath }
    catch { Write-Host ('Ошибка: ' + $_.Exception.Message) -ForegroundColor Yellow; exit 1 }
}
