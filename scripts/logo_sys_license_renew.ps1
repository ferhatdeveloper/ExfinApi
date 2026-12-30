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
            if ($name -match '(?i)sistem|işletmen|isletmen|tiger|wings|logo') { return $win }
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
    return ($parts -join " ")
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
        [System.Windows.Forms.SendKeys]::SendWait($Value)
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
        if ($txt -match '(?i)121|baglanamadi|bağlanamadı|hata|error') {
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
            $null = Click-DialogOk
        } elseif ($txt -match '(?i)lisans yenileme işlemini|lisans yenileme islemini|şimdi yapmak|simdi yapmak') {
            $null = Click-DialogOk
        } elseif ($txt -match '(?i)kapatacak|tekrar çalıştır|tekrar calistir') {
            $null = Click-DialogOk
        } elseif ($txt -match '(?i)lisans') {
            $clicked = Click-DialogOk
            if ($clicked) { $lastDialog = $clicked }
        }
    }

    if ($successSeen) { break }
    if ($null -eq $win) { continue }

    if (-not $loginDone) {
        $edits = @(Find-Descendants $win ([System.Windows.Automation.ControlType]::Edit))
        if ($edits.Count -ge 2) {
            $null = Set-EditValue $edits[0] $user
            $null = Set-EditValue $edits[1] $pass
            if (-not (Invoke-Named $win @("Tamam", "Giriş", "Giris", "OK", "Login"))) {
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
    }

    if ($loginDone -and -not $renewClicked) {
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
