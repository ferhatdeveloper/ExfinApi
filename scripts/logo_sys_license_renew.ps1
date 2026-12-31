# Logo SYS lisans yenileme — bilinen GUI adımları.
# Şifre yalnızca job dosyasından okunur; log/sonuç dosyasına yazılmaz.
param(
    [Parameter(Mandatory = $true)]
    [string]$JobPath
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms

function Write-Result([hashtable]$Payload) {
    $json = $Payload | ConvertTo-Json -Compress -Depth 6
    $out = [string]$script:ResultPath
    if ([string]::IsNullOrWhiteSpace($out)) { return }
    [System.IO.File]::WriteAllText($out, $json, [System.Text.UTF8Encoding]::new($false))
}

function Get-RootWindows {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Window
    )
    return $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
}

function Find-WindowByPid([int]$ProcessId) {
    foreach ($win in Get-RootWindows) {
        try {
            if ($win.Current.ProcessId -eq $ProcessId) { return $win }
        } catch { }
    }
    return $null
}

function Find-AnySysWindow {
    foreach ($win in Get-RootWindows) {
        try {
            $name = [string]$win.Current.Name
            $procId = [int]$win.Current.ProcessId
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($null -eq $proc) { continue }
            if ($proc.ProcessName -match '(?i)sys$') { return $win }
            if ($name -match '(?i)sistem|işletmen|isletmen') { return $win }
            $blob = Window-Text $win
            if ($blob -match '(?i)kullan' -and $blob -match '(?i)şifre|sifre' -and $blob -match '(?i)giriş yap|giris yap') { return $win }
        } catch { }
    }
    return $null
}

function Find-Descendants($Parent, $ControlType) {
    if ($null -eq $Parent) { return @() }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        $ControlType
    )
    return $Parent.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

function Window-Text($Window) {
    if ($null -eq $Window) { return "" }
    $parts = New-Object System.Collections.Generic.List[string]
    try { $parts.Add([string]$Window.Current.Name) } catch { }
    foreach ($el in (Find-Descendants $Window ([System.Windows.Automation.ControlType]::Text))) {
        try {
            $t = [string]$el.Current.Name
            if (-not [string]::IsNullOrWhiteSpace($t)) { $parts.Add($t) }
        } catch { }
    }
    $joined = ($parts -join " ")
    if ($joined.Trim().Length -ge 12) { return $joined }
    $sysWindow = $false
    try {
        $proc = Get-Process -Id ([int]$Window.Current.ProcessId) -ErrorAction SilentlyContinue
        if ($null -ne $proc -and $proc.ProcessName -match '(?i)sys$') { $sysWindow = $true }
    } catch { }
    if (-not $sysWindow) { return $joined }
    $ocr = Read-WindowOcr $Window
    if ($ocr -and $ocr.text) {
        if ($joined) { return ($joined + " " + [string]$ocr.text) }
        return [string]$ocr.text
    }
    return $joined
}

function Fold-Ocr([string]$Value) {
    if ($null -eq $Value) { return "" }
    $text = $Value.ToLowerInvariant()
    $text = $text.Replace("ı", "i").Replace("ş", "s").Replace("ğ", "g").Replace("ü", "u").Replace("ö", "o").Replace("ç", "c")
    return $text
}

function Get-WindowHandle($Window) {
    try { return [IntPtr]$Window.Current.NativeWindowHandle } catch { return [IntPtr]::Zero }
}

function Save-WindowImage($Window, [string]$Path) {
    $hwnd = Get-WindowHandle $Window
    if ($hwnd -eq [IntPtr]::Zero) { return $false }
    Add-Type -AssemblyName System.Drawing
    if (-not ("ExfinSysCapture" -as [type])) {
        Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class ExfinSysCapture {
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
}
"@
    }
    $rect = New-Object ExfinSysCapture+RECT
    if (-not [ExfinSysCapture]::GetWindowRect($hwnd, [ref]$rect)) { return $false }
    $width = $rect.Right - $rect.Left
    $height = $rect.Bottom - $rect.Top
    if ($width -lt 40 -or $height -lt 40) { return $false }
    $bmp = New-Object System.Drawing.Bitmap $width, $height
    $gfx = [System.Drawing.Graphics]::FromImage($bmp)
    $hdc = $gfx.GetHdc()
    $ok = [ExfinSysCapture]::PrintWindow($hwnd, $hdc, 2)
    $gfx.ReleaseHdc($hdc)
    if (-not $ok) {
        $gfx.CopyFromScreen($rect.Left, $rect.Top, 0, 0, (New-Object System.Drawing.Size $width, $height))
    }
    $gfx.Dispose()
    $bmp.Save($Path, [System.Drawing.Imaging.ImageFormat]::Bmp)
    $bmp.Dispose()
    return $true
}

function Read-WindowOcr($Window) {
    $scriptPath = Join-Path $PSScriptRoot "logo_sys_ocr.ps1"
    if (-not (Test-Path -LiteralPath $scriptPath)) { return $null }
    $image = Join-Path $env:TEMP ("exfin-sys-" + [guid]::NewGuid().ToString("N") + ".bmp")
    try {
        if (-not (Save-WindowImage $Window $image)) { return $null }
        $raw = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $scriptPath -ImagePath $image
        if (-not $raw) { return $null }
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    } finally {
        if (Test-Path -LiteralPath $image) { Remove-Item -LiteralPath $image -Force -ErrorAction SilentlyContinue }
    }
}

function Click-OcrPhrase($Window, [string[]]$Phrases) {
    $ocr = Read-WindowOcr $Window
    if ($null -eq $ocr -or $null -eq $ocr.words) { return $false }
    $hwnd = Get-WindowHandle $Window
    $rect = New-Object ExfinSysCapture+RECT
    if ($hwnd -eq [IntPtr]::Zero -or -not [ExfinSysCapture]::GetWindowRect($hwnd, [ref]$rect)) { return $false }
    $words = @($ocr.words)
    foreach ($phrase in $Phrases) {
        $parts = @((Fold-Ocr $phrase) -split "\s+")
        for ($i = 0; $i -le ($words.Count - $parts.Count); $i++) {
            $ok = $true
            for ($j = 0; $j -lt $parts.Count; $j++) {
                $got = Fold-Ocr ([string]$words[$i + $j].text)
                if ($got -ne $parts[$j]) { $ok = $false; break }
            }
            if (-not $ok) { continue }
            $left = [int]$words[$i].x
            $top = [int]$words[$i].y
            $right = [int]$words[$i + $parts.Count - 1].x + [int]$words[$i + $parts.Count - 1].w
            $bottom = [int]$words[$i].y + [int]$words[$i].h
            $x = $rect.Left + [int](($left + $right) / 2)
            $y = $rect.Top + [int](($top + $bottom) / 2)
            Add-Type -AssemblyName System.Windows.Forms
            [System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point $x, $y
            Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class ExfinSysClick {
  [DllImport("user32.dll")] public static extern void mouse_event(int dwFlags, int dx, int dy, int dwData, int dwExtraInfo);
}
"@
            [ExfinSysClick]::mouse_event(0x0002, 0, 0, 0, 0)
            [ExfinSysClick]::mouse_event(0x0004, 0, 0, 0, 0)
            return $true
        }
    }
    return $false
}

function Escape-SendKeys([string]$Value) {
    if ($null -eq $Value) { return "" }
    $escaped = $Value.Replace("{", "{{}").Replace("}", "{}}")
    foreach ($ch in @("+", "^", "%", "~", "(", ")", "[", "]")) {
        $escaped = $escaped.Replace($ch, "{$ch}")
    }
    return $escaped
}

function AltGr-Combo([string]$Letter) {
    # Türkçe klavye: AltGr = Ctrl+Alt. SendKeys: ^ Ctrl, % Alt.
    $ch = ([string]$Letter).Trim().ToLowerInvariant()
    if ([string]::IsNullOrWhiteSpace($ch)) { return "" }
    $ch = $ch.Substring(0, 1)
    if (@("+", "^", "%", "~", "(", ")", "[", "]") -contains $ch) {
        return ("^%{" + $ch + "}")
    }
    return ("^%" + $ch)
}

function Send-AltGrLetter([string]$Letter) {
    $combo = AltGr-Combo $Letter
    if ([string]::IsNullOrWhiteSpace($combo)) { return }
    [System.Windows.Forms.SendKeys]::SendWait($combo)
}

function Send-LicenseRenewShortcut {
    $letters = @("y", "l", "t")
    for ($i = 0; $i -lt $letters.Count; $i++) {
        Send-AltGrLetter $letters[$i]
        if ($i -lt ($letters.Count - 1)) {
            Start-Sleep -Milliseconds 250
        } else {
            Start-Sleep -Milliseconds 700
        }
    }
}

function Test-RenewPrompt {
    foreach ($win in Get-RootWindows) {
        $txt = Window-Text $win
        if ([string]::IsNullOrWhiteSpace($txt)) { continue }
        if ($txt -match '(?i)lisans yenileme|lisans yenileme işlemini|lisans yenileme islemini|şimdi yapmak|simdi yapmak|basariyla tamamland|başarıyla tamamland|kapatacak|tekrar çalıştır|tekrar calistir') {
            return $true
        }
        if ($txt -match '(?i)121|baglanamadi|bağlanamadı|lisans.*(hata|error)|yenileme.*(hata|error)') {
            return $true
        }
    }
    return $false
}

function Find-RenewErrorText {
    foreach ($win in Get-RootWindows) {
        $txt = Window-Text $win
        if ([string]::IsNullOrWhiteSpace($txt)) { continue }
        $sysRelated = $false
        try {
            $procId = [int]$win.Current.ProcessId
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($null -ne $proc -and $proc.ProcessName -match '(?i)sys$') { $sysRelated = $true }
        } catch { }
        if ($txt -match '(?i)lisans|yenile|sistem|işletmen|isletmen') { $sysRelated = $true }
        if ($sysRelated -and $txt -match '(?i)121|baglanamadi|bağlanamadı|lisans.*(hata|error)|yenileme.*(hata|error)') {
            return $txt
        }
    }
    return ""
}

function Test-LoginScreen($Window) {
    if ($null -eq $Window) { return $false }
    $edits = @(Find-Descendants $Window ([System.Windows.Automation.ControlType]::Edit))
    $menus = @(Find-Descendants $Window ([System.Windows.Automation.ControlType]::MenuItem))
    if ($edits.Count -ge 2 -and $menus.Count -eq 0) { return $true }
    $blob = Window-Text $Window
    if ($blob -match '(?i)kullan' -and $blob -match '(?i)şifre|sifre' -and $blob -match '(?i)giriş yap|giris yap') {
        return $true
    }
    return $false
}

function Set-EditValue($Edit, [string]$Value) {
    try {
        $vp = $Edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        if ($null -ne $vp) {
            $vp.SetValue($Value)
            return $true
        }
    } catch { }
    try {
        $Edit.SetFocus()
        Start-Sleep -Milliseconds 120
        [System.Windows.Forms.SendKeys]::SendWait("^a")
        [System.Windows.Forms.SendKeys]::SendWait((Escape-SendKeys $Value))
        return $true
    } catch {
        return $false
    }
}

function Invoke-Named($Parent, [string[]]$Names) {
    $buttons = Find-Descendants $Parent ([System.Windows.Automation.ControlType]::Button)
    foreach ($btn in $buttons) {
        $n = ""
        try { $n = [string]$btn.Current.Name } catch { continue }
        foreach ($want in $Names) {
            if ($n -and ($n.Trim() -ieq $want -or $n -match [regex]::Escape($want))) {
                try {
                    $inv = $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                    $inv.Invoke()
                    return $true
                } catch { }
            }
        }
    }
    $items = Find-Descendants $Parent ([System.Windows.Automation.ControlType]::MenuItem)
    foreach ($item in $items) {
        $n = ""
        try { $n = [string]$item.Current.Name } catch { continue }
        foreach ($want in $Names) {
            if ($n -and ($n -match $want)) {
                try {
                    $inv = $item.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                    $inv.Invoke()
                    return $true
                } catch {
                    try {
                        $exp = $item.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
                        $exp.Expand()
                        return $true
                    } catch { }
                }
            }
        }
    }
    return $false
}

function Click-DialogOk {
    foreach ($win in Get-RootWindows) {
        $text = Window-Text $win
        if ($text -match '(?i)lisans|yenile|tamamland|kapatacak|şimdi|simdi') {
            if (Invoke-Named $win @("Tamam", "OK", "Evet", "Yes")) { return $text }
        }
    }
    return ""
}

$job = Get-Content -LiteralPath $JobPath -Raw -Encoding UTF8 | ConvertFrom-Json
$script:ResultPath = [string]$job.result_path
$sysExe = [string]$job.sys_exe
$user = [string]$job.username
$pass = [string]$job.password
$timeoutSec = 150
if ($job.timeout_sec) { $timeoutSec = [int]$job.timeout_sec }

if (-not (Test-Path -LiteralPath $sysExe)) {
    Write-Result @{ ok = $false; status = "failed"; message = "SYS dosyasi bulunamadi." }
    exit 2
}
if ([string]::IsNullOrWhiteSpace($user) -or [string]::IsNullOrEmpty($pass)) {
    Write-Result @{ ok = $false; status = "failed"; message = "SYS yonetici kullanici veya sifre kayitli degil." }
    exit 2
}

$started = $null
try {
    $started = Start-Process -FilePath $sysExe -WorkingDirectory (Split-Path -Parent $sysExe) -PassThru
} catch {
    try {
        $started = Start-Process -FilePath $sysExe -WorkingDirectory (Split-Path -Parent $sysExe) -Verb RunAs -PassThru
    } catch {
        Write-Result @{ ok = $false; status = "failed"; message = "SYS yonetici olarak baslatilamadi." }
        exit 3
    }
}

$deadline = (Get-Date).AddSeconds($timeoutSec)
$loginDone = $false
$renewClicked = $false
$successSeen = $false
$lastDialog = ""
$messages = New-Object System.Collections.Generic.List[string]

while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 400
    $win = $null
    if ($null -ne $started -and -not $started.HasExited) {
        $win = Find-WindowByPid $started.Id
    }
    if ($null -eq $win) { $win = Find-AnySysWindow }

    foreach ($dlgWin in Get-RootWindows) {
        $txt = Window-Text $dlgWin
        if ([string]::IsNullOrWhiteSpace($txt)) { continue }
        $sysRelated = $false
        try {
            $procId = [int]$dlgWin.Current.ProcessId
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($null -ne $proc -and $proc.ProcessName -match '(?i)sys$') { $sysRelated = $true }
        } catch { }
        if ($txt -match '(?i)lisans|yenile|sistem|işletmen|isletmen') { $sysRelated = $true }
        if ($sysRelated -and $txt -match '(?i)121|baglanamadi|bağlanamadı|lisans.*(hata|error)|yenileme.*(hata|error)') {
            $null = Click-DialogOk
            Write-Result @{
                ok = $false
                status = "failed"
                message = "Lisans yenileme hata verdi."
                detail = ($txt.Substring(0, [Math]::Min(240, $txt.Length)))
            }
            exit 4
        }
        if ($txt -match '(?i)basariyla tamamland|başarıyla tamamland|yenileme işleminiz başarı') {
            $successSeen = $true
            $lastDialog = $txt
        } elseif ($txt -match '(?i)lisans yenileme işlemini|lisans yenileme islemini|şimdi yapmak|simdi yapmak') {
            $null = Click-DialogOk
        } elseif ($txt -match '(?i)kapatacak|tekrar çalıştır|tekrar calistir') {
            $null = Click-DialogOk
        } elseif (-not $successSeen -and $txt -match '(?i)lisans') {
            $clicked = Click-DialogOk
            if ($clicked) { $lastDialog = $clicked }
        }
    }

    if ($successSeen) {
        Start-Sleep -Milliseconds 1500
        $errTxt = Find-RenewErrorText
        if ($errTxt) {
            $null = Click-DialogOk
            Write-Result @{
                ok = $false
                status = "failed"
                message = "Lisans yenileme hata verdi."
                detail = ($errTxt.Substring(0, [Math]::Min(240, $errTxt.Length)))
            }
            exit 4
        }
        try {
            if ($null -eq $win -or -not (Test-LoginScreen $win)) {
                if ($null -ne $win) {
                    $win.SetFocus()
                    Start-Sleep -Milliseconds 150
                }
                Send-AltGrLetter "t"
                Start-Sleep -Milliseconds 400
                $messages.Add("ikinci_altgr_t")
            }
        } catch { }
        $null = Click-DialogOk
        break
    }
    if ($null -eq $win) { continue }

    if (-not $loginDone) {
        $edits = @(Find-Descendants $win ([System.Windows.Automation.ControlType]::Edit))
        $menus = @(Find-Descendants $win ([System.Windows.Automation.ControlType]::MenuItem))
        if ($edits.Count -ge 2) {
            $null = Set-EditValue $edits[0] $user
            $null = Set-EditValue $edits[1] $pass
        } elseif ($menus.Count -eq 0) {
            try {
                $win.SetFocus()
                Start-Sleep -Milliseconds 150
                [System.Windows.Forms.SendKeys]::SendWait("^a")
                [System.Windows.Forms.SendKeys]::SendWait((Escape-SendKeys $user))
                [System.Windows.Forms.SendKeys]::SendWait("{TAB}")
                [System.Windows.Forms.SendKeys]::SendWait("^a")
                [System.Windows.Forms.SendKeys]::SendWait((Escape-SendKeys $pass))
            } catch { }
        } else {
            $loginDone = $true
            $messages.Add("giris_gerekmedi")
            continue
        }
        if (-not (Invoke-Named $win @("Giriş Yap", "Giris Yap", "Giriş", "Giris", "Tamam", "OK", "Login"))) {
            $null = Click-OcrPhrase $win @("Giriş Yap", "Giris Yap")
            try {
                $win.SetFocus()
                [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
            } catch { }
        }
        $loginDone = $true
        $messages.Add("giris_denendi")
        Start-Sleep -Seconds 2
        continue
    }

    if ($loginDone -and -not $renewClicked) {
        if (Test-LoginScreen $win) {
            $loginDone = $false
            continue
        }
        $renew = $false
        $opened = $false
        try {
            $win.SetFocus()
            Start-Sleep -Milliseconds 150
            Send-LicenseRenewShortcut
            $renew = Test-RenewPrompt
        } catch { }
        if (-not $renew) {
            $opened = Invoke-Named $win @("Yönetim", "Yonetim", "Dosya")
            Start-Sleep -Milliseconds 400
            $renew = Invoke-Named $win @("Lisans Yenileme", "Lisans yenileme")
            if (-not $renew) {
                try {
                    $win.SetFocus()
                    [System.Windows.Forms.SendKeys]::SendWait("%")
                    Start-Sleep -Milliseconds 200
                    [System.Windows.Forms.SendKeys]::SendWait("y")
                    Start-Sleep -Milliseconds 250
                    [System.Windows.Forms.SendKeys]::SendWait("l")
                } catch { }
            }
            if (-not $renew) {
                $null = Click-OcrPhrase $win @("Yönetim", "Yonetim")
                Start-Sleep -Milliseconds 400
                $renew = Click-OcrPhrase $win @("Lisans Yenileme", "Lisans yenileme")
            }
        }
        if ($renew -or $opened) {
            $renewClicked = $true
            $messages.Add("lisans_yenileme_secildi")
        }
    }
}

$pass = $null
$job.password = $null

if ($successSeen) {
    Write-Result @{
        ok = $true
        status = "success"
        message = "Lisans yenileme tamamlandi."
        detail = $(if ($lastDialog) { $lastDialog.Substring(0, [Math]::Min(240, $lastDialog.Length)) } else { "" })
        steps = $messages
    }
    exit 0
}

$visible = @()
foreach ($w in Get-RootWindows) {
    try {
        $n = [string]$w.Current.Name
        if ($n) { $visible += $n }
    } catch { }
}
Write-Result @{
    ok = $false
    status = "failed"
    message = "Lisans yenileme zaman asimina ugradi veya basari mesaji gorulmedi."
    windows = ($visible | Select-Object -First 12)
    steps = $messages
}
exit 5
