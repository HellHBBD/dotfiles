#Requires -Version 5.1
<#
.SYNOPSIS
Link the shared dotfiles into a Windows user profile.

.DESCRIPTION
Without -Apply this only checks and reports. With -Apply it creates the missing
links, but only if no target conflicts. It never overwrites, moves, or deletes
an existing file. The exit code is 1 on any conflict or failure.

Keep this file ASCII-only: Windows PowerShell 5.1 misreads UTF-8 without a BOM.

.PARAMETER Apply
Create the missing links.

.PARAMETER PrivateRoot
Clone of the private overlay. Only its Espanso personal.yml is linked.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Apply
#>
[CmdletBinding()]
param(
    [switch] $Apply,
    [string] $PrivateRoot
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

# --- Windows-specific operations

# New-Item in PowerShell 5.1 needs elevation for symlinks even in Developer Mode,
# because it does not pass the unprivileged-create flag. Call the API instead.
function New-FileSymlink([string] $Path, [string] $Source) {
    if (-not ('Dotfiles.NativeMethods' -as [type])) {
        Add-Type -Namespace Dotfiles -Name NativeMethods -MemberDefinition @'
[DllImport("kernel32.dll", EntryPoint = "CreateSymbolicLinkW", CharSet = CharSet.Unicode, SetLastError = true)]
[return: MarshalAs(UnmanagedType.I1)]
public static extern bool CreateSymbolicLink(string path, string target, uint flags);
'@
    }
    # 2 = SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE
    if (-not [Dotfiles.NativeMethods]::CreateSymbolicLink($Path, $Source, 2)) {
        $code = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
        throw (New-Object ComponentModel.Win32Exception $code)
    }
}

function New-DirectoryJunction([string] $Path, [string] $Source) {
    [void] (New-Item -ItemType Junction -Path $Path -Value $Source)
}

# Read-only estimate for the check; -Apply tries a real link instead.
function Test-SymlinkPrivilege {
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock'
    $values = Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue
    if ($values -and $values.PSObject.Properties['AllowDevelopmentWithoutDevLicense'] -and
        $values.AllowDevelopmentWithoutDevLicense -eq 1) {
        return $true
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal $identity
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# --- Helpers

function Get-Root([string] $Name) {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if (-not $value -or -not [IO.Path]::IsPathRooted($value)) {
        throw "Environment variable $Name is not set to an absolute path."
    }
    return [IO.Path]::GetFullPath($value)
}

function New-LinkEntry([string] $Kind, [string] $Source, [string] $Root, [string] $Relative) {
    return [pscustomobject] @{
        Kind   = $Kind
        Source = [IO.Path]::GetFullPath($Source)
        Root   = $Root
        Target = [IO.Path]::GetFullPath([IO.Path]::Combine($Root, $Relative))
    }
}

# Attributes of the path itself, without following a link; $null if it is absent.
function Get-PathAttributes([string] $Path) {
    try {
        return [IO.File]::GetAttributes($Path)
    } catch {
        $cause = $_.Exception.GetBaseException()
        if ($cause -is [IO.FileNotFoundException] -or $cause -is [IO.DirectoryNotFoundException]) {
            return $null
        }
        throw
    }
}

function Get-NormalPath([string] $Path, [string] $Base) {
    $plain = $Path -replace '^\\[\\?]\?\\', ''
    $full = [IO.Path]::GetFullPath([IO.Path]::Combine($Base, $plain))
    return $full.TrimEnd([IO.Path]::DirectorySeparatorChar)
}

# Return 'missing', 'linked', or the reason why the target is a conflict.
function Get-LinkState($Link) {
    try {
        $attributes = Get-PathAttributes $Link.Target
        if ($null -ne $attributes) {
            $item = Get-Item -LiteralPath $Link.Target -Force
            $isDirectory = [bool] ($attributes -band [IO.FileAttributes]::Directory)
            if (@('SymbolicLink', 'Junction') -notcontains $item.LinkType) {
                if ($isDirectory) { return 'a directory already exists' }
                return 'a file already exists'
            }
            $destination = [string] @($item.Target)[0]
            $parent = [IO.Path]::GetDirectoryName($Link.Target)
            if ($isDirectory -eq ($Link.Kind -eq 'Junction') -and $destination -and
                (Get-NormalPath $destination $parent) -eq (Get-NormalPath $Link.Source $parent)) {
                return 'linked'
            }
            return "a link to another place already exists: $destination"
        }

        # A linked parent could send the new link into another tree, such as this repository.
        $parent = [IO.Path]::GetDirectoryName($Link.Target)
        while ($parent.Length -gt $Link.Root.TrimEnd('\', '/').Length) {
            $attributes = Get-PathAttributes $parent
            if ($null -ne $attributes) {
                if ($attributes -band [IO.FileAttributes]::ReparsePoint) {
                    return "its parent directory is a link: $parent"
                }
                if (-not ($attributes -band [IO.FileAttributes]::Directory)) {
                    return "its parent path is a file: $parent"
                }
            }
            $parent = [IO.Path]::GetDirectoryName($parent)
        }
        return 'missing'
    } catch {
        return "cannot inspect it: $($_.Exception.Message)"
    }
}

# Try a real symlink in a new temporary directory. Return the error, or $null.
function Test-SymlinkCreation {
    $name = 'dotfiles-link-test-' + [Guid]::NewGuid().ToString('N')
    $directory = [IO.Path]::Combine([IO.Path]::GetTempPath(), $name)
    $file = [IO.Path]::Combine($directory, 'file')
    $link = [IO.Path]::Combine($directory, 'link')
    try {
        [void] [IO.Directory]::CreateDirectory($directory)
        [IO.File]::WriteAllText($file, '')
        New-FileSymlink $link $file
        return $null
    } catch {
        return $_.Exception.GetBaseException().Message
    } finally {
        # Only the files made above; the directory must then be empty.
        foreach ($path in @($link, $file)) {
            if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
        }
        if ([IO.Directory]::Exists($directory)) { [IO.Directory]::Delete($directory) }
    }
}

function Write-SymlinkHelp {
    Write-Host 'File symlinks need one of these; this script does not change either:'
    Write-Host '  - Developer Mode: Settings > Update & Security > For developers, or'
    Write-Host '  - a PowerShell window opened with "Run as administrator" by the same user.'
}

function Write-ToolReport {
    $tools = @(
        @('git', 'Git, Neovim plugins, Rex Lazygit popup', @('git')),
        @('nvim', 'Neovim, and the Git editor', @('nvim')),
        @('delta', 'Git pager', @('delta')),
        @('fzf', 'Neovim search, Rex project search', @('fzf')),
        @('rg', 'Neovim live grep', @('rg')),
        @('fd', 'Neovim file search', @('fd')),
        @('lazygit', 'Rex Lazygit popup', @('lazygit')),
        @('tree-sitter', 'building Neovim parsers', @('tree-sitter')),
        @('C compiler', 'building Neovim parsers; Visual Studio Build Tools may be installed but not in PATH',
            @('cl', 'clang', 'gcc')),
        @('tar', 'Neovim parsers and Mason', @('tar')),
        @('curl', 'Neovim parsers and Mason', @('curl')),
        @('npm', 'Mason: prettier', @('npm')),
        @('python', 'Mason: python-lsp-server, ruff', @('python', 'py')),
        @('go', 'Mason: gopls; gofmt', @('go')),
        @('stylua', 'Lua formatting in Neovim', @('stylua')),
        @('rustfmt', 'Rust formatting in Neovim', @('rustfmt')),
        @('just', 'Justfile formatting in Neovim', @('just')),
        @('espanso', 'Espanso; may be installed but not in PATH', @('espanso')),
        @('rex', 'Rex CLI; the app may be installed without it in PATH', @('rex'))
    )
    $missing = @(foreach ($tool in $tools) {
            $found = Get-Command -Name $tool[2] -CommandType Application -ErrorAction SilentlyContinue
            if (-not $found) { '  {0} ({1})' -f $tool[0], $tool[1] }
        })
    if ($missing.Count) {
        Write-Host ''
        Write-Host 'Not found in PATH; nothing was installed:'
        $missing | ForEach-Object { Write-Host $_ }
    }
}

function Write-EnvironmentReport([string] $UserProfile) {
    if ($env:XDG_CONFIG_HOME) {
        Write-Host ''
        Write-Host "XDG_CONFIG_HOME is set to $env:XDG_CONFIG_HOME"
        Write-Host '  Neovim, Prettier, StyLua, and Taplo then look there, not at the locations linked here.'
    }
    if ($env:REX_CONFIG) {
        Write-Host ''
        Write-Host "REX_CONFIG is set to $env:REX_CONFIG"
        Write-Host '  Rex then loads that file, not %APPDATA%\rex\init.lua.'
    }
    if ($env:HOME -and (Get-NormalPath $env:HOME $UserProfile) -ne (Get-NormalPath $UserProfile $UserProfile)) {
        Write-Host ''
        Write-Host "HOME is set to $env:HOME"
        Write-Host '  Git and Neovim then use it as the home directory, not %USERPROFILE%.'
    }
    if ($null -eq (Get-PathAttributes ([IO.Path]::Combine($UserProfile, '.config/git/identity')))) {
        Write-Host ''
        Write-Host 'Git identity is missing: %USERPROFILE%\.config\git\identity'
        Write-Host '  Create it on this machine with your user.name and user.email. It is never linked.'
    }
}

# --- Link table

function Get-LinkTable([string] $Repository, [string] $PrivateRoot) {
    $userProfile = Get-Root 'USERPROFILE'
    $appData = Get-Root 'APPDATA'
    $localAppData = Get-Root 'LOCALAPPDATA'

    New-LinkEntry Junction "$Repository/nvim/.config/nvim" $localAppData 'nvim'

    $formatters = [IO.Path]::GetFullPath("$Repository/formatters/.config")
    foreach ($file in (Get-ChildItem -LiteralPath $formatters -Recurse -File -Force | Sort-Object FullName)) {
        $relative = $file.FullName.Substring($formatters.Length + 1)
        if ($relative -match '^ruff[\\/]') {
            # Ruff reads its user configuration from %APPDATA% on Windows, not from .config.
            New-LinkEntry File $file.FullName $appData $relative
        } else {
            New-LinkEntry File $file.FullName $userProfile ([IO.Path]::Combine('.config', $relative))
        }
    }
    New-LinkEntry File "$Repository/formatters/.editorconfig" $userProfile '.editorconfig'
    New-LinkEntry File "$Repository/formatters/.clang-format" $userProfile '.clang-format'

    New-LinkEntry File "$Repository/extra/.gitconfig" $userProfile '.gitconfig'
    New-LinkEntry File "$Repository/extra/.config/git/public-dotfiles" $userProfile '.config/git/public-dotfiles'

    $espanso = 'espanso/.config/espanso'
    New-LinkEntry File "$Repository/$espanso/config/default.yml" $appData 'espanso/config/default.yml'
    New-LinkEntry File "$Repository/$espanso/match/base.yml" $appData 'espanso/match/base.yml'

    # Not -Filter '*.lua': on Windows it can also match longer extensions.
    foreach ($file in (Get-ChildItem -LiteralPath "$Repository/rex/.config/rex" -File -Force | Sort-Object Name)) {
        if ($file.Extension -eq '.lua') {
            New-LinkEntry File $file.FullName $appData "rex/$($file.Name)"
        }
    }

    if ($PrivateRoot) {
        New-LinkEntry File "$PrivateRoot/$espanso/match/personal.yml" $appData 'espanso/match/personal.yml'
    }
}

# --- Main

function Invoke-Main {
    $repository = [IO.Path]::GetDirectoryName($PSScriptRoot)
    $private = $null
    if ($PrivateRoot) {
        $private = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PrivateRoot)
    }
    $links = @(Get-LinkTable $repository $private)

    $missingSources = @($links | Where-Object {
            $type = if ($_.Kind -eq 'Junction') { 'Container' } else { 'Leaf' }
            -not (Test-Path -LiteralPath $_.Source -PathType $type)
        })
    if ($missingSources.Count) {
        Write-Host 'Source files are missing; nothing was changed:'
        $missingSources | ForEach-Object { Write-Host "  $($_.Source)" }
        return 1
    }

    $pending = @()
    $conflicts = @()
    foreach ($link in $links) {
        $state = Get-LinkState $link
        if ($state -eq 'linked') {
            Write-Host "ok        $($link.Target)"
        } elseif ($state -eq 'missing') {
            Write-Host "to link   $($link.Target)"
            $pending += $link
        } else {
            Write-Host "conflict  $($link.Target)"
            $conflicts += "  $($link.Target)`n    $state"
        }
    }

    Write-ToolReport
    Write-EnvironmentReport (Get-Root 'USERPROFILE')
    Write-Host ''

    if ($conflicts.Count) {
        Write-Host "$($conflicts.Count) conflict(s); nothing was changed:"
        $conflicts | ForEach-Object { Write-Host $_ }
        Write-Host 'Move or rename these yourself, keep what you need, then run this again.'
        return 1
    }
    if (-not $pending.Count) {
        Write-Host 'All links are in place; nothing to do.'
        return 0
    }

    $needsSymlink = @($pending | Where-Object { $_.Kind -eq 'File' }).Count -gt 0
    if (-not $Apply) {
        Write-Host "$($pending.Count) link(s) to create. This was only a check; run again with -Apply."
        if ($needsSymlink -and -not (Test-SymlinkPrivilege)) {
            Write-Host 'This session probably cannot create file symlinks.'
            Write-SymlinkHelp
        }
        return 0
    }
    if ($needsSymlink) {
        $problem = Test-SymlinkCreation
        if ($problem) {
            Write-Host "Cannot create file symlinks; nothing was changed: $problem"
            Write-SymlinkHelp
            return 1
        }
    }

    $created = @()
    try {
        foreach ($link in $pending) {
            $current = $link.Target
            [void] [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($link.Target))
            if ($link.Kind -eq 'Junction') {
                New-DirectoryJunction $link.Target $link.Source
            } else {
                New-FileSymlink $link.Target $link.Source
            }
            $created += "  $($link.Target) -> $($link.Source)"
            $state = Get-LinkState $link
            if ($state -ne 'linked') { throw "the new link is not correct: $state" }
        }
    } catch {
        Write-Host "Failed at ${current}: $($_.Exception.GetBaseException().Message)"
        Write-Host "Created $($created.Count) of $($pending.Count) link(s) before stopping:"
        $created | ForEach-Object { Write-Host $_ }
        Write-Host 'They were kept, and parent directories may have been created. Fix the cause and run this again.'
        return 1
    }
    Write-Host "Created $($created.Count) link(s):"
    $created | ForEach-Object { Write-Host $_ }
    return 0
}

try {
    $exitCode = Invoke-Main
} catch {
    Write-Host "Error: $($_.Exception.Message)"
    $exitCode = 1
}
exit $exitCode
