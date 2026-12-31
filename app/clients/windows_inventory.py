"""Windows envanter: Update, olay günlüğü, Defender, yedek, ağ.

Salt okunur toplama. Antivirüs kapatılmaz, ağ yapılandırması değişmez.
Windows dışında HostAdminError 501.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from app.clients.windows_host import HostAdminError, _require_windows, _run


def _ps(script: str, timeout: float = 45) -> str:
    _require_windows()
    completed = _run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        err = (completed.stderr or completed.stdout or "").strip().replace("\r", " ")
        raise HostAdminError(
            f"Windows envanter komutu başarısız: {(err or str(completed.returncode))[:280]}"
        )
    return (completed.stdout or "").strip()


def _ps_json(script: str, timeout: float = 45) -> Any:
    text = _ps(script, timeout=timeout)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise HostAdminError("Windows envanter yanıtı JSON değil.") from exc


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def windows_update_status() -> dict[str, Any]:
    data = _ps_json(
        r"""
$ErrorActionPreference = 'Stop'
$svc = Get-Service -Name wuauserv -ErrorAction SilentlyContinue
$reboot = Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired'
$pending = @()
$scanAt = $null
$installAt = $null
$searchError = $null
try {
  $session = New-Object -ComObject Microsoft.Update.Session
  $searcher = $session.CreateUpdateSearcher()
  $historyCount = [Math]::Min(8, [int]$searcher.GetTotalHistoryCount())
  if ($historyCount -gt 0) {
    foreach ($h in $searcher.QueryHistory(0, $historyCount)) {
      if (-not $scanAt -and $h.Title) { $scanAt = $h.Date.ToUniversalTime().ToString('o') }
      if (-not $installAt -and $h.ResultCode -eq 2) { $installAt = $h.Date.ToUniversalTime().ToString('o') }
    }
  }
  $result = $searcher.Search('IsInstalled=0 and IsHidden=0')
  foreach ($u in $result.Updates) {
    $kb = @()
    foreach ($id in $u.KBArticleIDs) { $kb += [string]$id }
    $pending += @{
      title = [string]$u.Title
      kb = ($kb -join ',')
      downloaded = [bool]$u.IsDownloaded
      mandatory = [bool]$u.IsMandatory
    }
  }
} catch {
  $searchError = $_.Exception.Message
}
@{
  ok = $true
  service_status = if ($svc) { [string]$svc.Status } else { 'missing' }
  pending_count = @($pending).Count
  reboot_required = [bool]$reboot
  last_scan_at = $scanAt
  last_install_at = $installAt
  search_error = $searchError
  pending = @($pending)
} | ConvertTo-Json -Compress -Depth 6
""",
        timeout=90,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Windows Update durumu okunamadı.")
    data["pending"] = _as_list(data.get("pending"))
    data["pending_count"] = int(data.get("pending_count") or len(data["pending"]))
    data["reboot_required"] = bool(data.get("reboot_required"))
    return data


def windows_events(*, limit: int = 80, logs: Optional[list[str]] = None) -> dict[str, Any]:
    allowed = {"System", "Application", "Security"}
    selected = []
    for name in logs or ["System", "Application"]:
        clean = (name or "").strip()
        if clean in allowed and clean not in selected:
            selected.append(clean)
    if not selected:
        selected = ["System", "Application"]
    cap = max(1, min(int(limit or 80), 200))
    log_list = ",".join(f"'{name}'" for name in selected)
    data = _ps_json(
        rf"""
$ErrorActionPreference = 'Stop'
$logs = @({log_list})
$rows = @()
foreach ($log in $logs) {{
  try {{
    $events = Get-WinEvent -FilterHashtable @{{ LogName = $log; Level = 1,2,3 }} -MaxEvents {cap} -ErrorAction Stop
  }} catch {{
    $events = @()
  }}
  foreach ($e in $events) {{
    $msg = [string]$e.Message
    if ($msg.Length -gt 500) {{ $msg = $msg.Substring(0, 500) }}
    $rows += @{{
      log_name = [string]$e.LogName
      event_id = [int]$e.Id
      level = [string]$e.LevelDisplayName
      provider = [string]$e.ProviderName
      occurred_at = $e.TimeCreated.ToUniversalTime().ToString('o')
      message = $msg
    }}
  }}
}}
$rows = $rows | Sort-Object occurred_at -Descending | Select-Object -First {cap}
@{{ ok = $true; count = @($rows).Count; events = @($rows); logs = $logs }} | ConvertTo-Json -Compress -Depth 5
""",
        timeout=40,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Olay günlükleri okunamadı.")
    data["events"] = _as_list(data.get("events"))
    data["count"] = len(data["events"])
    return data


def decode_av_product_state(state: Any) -> dict[str, Any]:
    """Security Center productState: gerçek zamanlı koruma ve imza durumu."""
    try:
        value = int(state)
    except (TypeError, ValueError):
        return {"realtime_enabled": None, "health": "unknown"}
    hexed = f"{value:06x}"
    realtime = hexed[2:4] in {"10", "11"}
    signatures_current = hexed[4:6] == "00"
    if not realtime:
        health = "disabled"
    elif not signatures_current:
        health = "stale_signatures"
    else:
        health = "ok"
    return {"realtime_enabled": realtime, "health": health}


def normalize_antivirus(data: dict[str, Any]) -> dict[str, Any]:
    products: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in _as_list(data.get("products")):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("product_name") or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        products.append(dict(raw))
    if not products:
        name = str(data.get("product_name") or "").strip()
        if name:
            products.append(
                {
                    "product_name": name,
                    "realtime_enabled": data.get("realtime_enabled"),
                    "engine_version": data.get("engine_version"),
                    "product_version": data.get("product_version"),
                    "signature_age_hours": data.get("signature_age_hours"),
                    "health": data.get("health"),
                    "source": data.get("source") or "defender",
                }
            )
    primary = next((row for row in products if row.get("realtime_enabled") is True), None)
    if primary is None and products:
        primary = products[0]
    out = dict(data)
    out["ok"] = True
    out["products"] = products
    out["count"] = len(products)
    if primary is None:
        out["product_name"] = None
        out["health"] = data.get("health") or "unavailable"
        out["detail"] = data.get("detail") or "Kayıtlı antivirüs bulunamadı."
        return out
    out["product_name"] = primary.get("product_name")
    out["realtime_enabled"] = primary.get("realtime_enabled")
    out["engine_version"] = primary.get("engine_version")
    out["product_version"] = primary.get("product_version")
    out["signature_age_hours"] = primary.get("signature_age_hours")
    out["health"] = primary.get("health") or data.get("health")
    return out


def antivirus_status() -> dict[str, Any]:
    data = _ps_json(
        r"""
$ErrorActionPreference = 'SilentlyContinue'
$found = New-Object System.Collections.ArrayList

function Test-AvName([string]$name) {
  foreach ($row in $found) {
    if ($row.product_name -and $row.product_name.ToString().ToLower() -eq $name.ToLower()) { return $true }
  }
  return $false
}

function Add-Av([string]$name, $realtime, [string]$health, $engine, $version, $sigHours, [string]$source) {
  if (-not $name) { return }
  if (Test-AvName $name) { return }
  [void]$found.Add(@{
    product_name = [string]$name
    realtime_enabled = $realtime
    health = [string]$health
    engine_version = $engine
    product_version = $version
    signature_age_hours = $sigHours
    source = [string]$source
  })
}

foreach ($ns in @('root/SecurityCenter2', 'root/SecurityCenter')) {
  foreach ($product in @(Get-CimInstance -Namespace $ns -ClassName AntiVirusProduct)) {
    if (-not $product) { continue }
    $name = [string]$product.displayName
    $state = 0
    try { $state = [int]$product.productState } catch { $state = 0 }
    $hex = '{0:x6}' -f $state
    $rt = $hex.Substring(2, 2)
    $sig = $hex.Substring(4, 2)
    $enabled = ($rt -eq '10' -or $rt -eq '11')
    $health = 'ok'
    if (-not $enabled) { $health = 'disabled' }
    elseif ($sig -ne '00') { $health = 'stale_signatures' }
    Add-Av $name $enabled $health $null $null $null 'security_center'
  }
}

$mp = Get-MpComputerStatus
if ($mp) {
  $health = 'ok'
  if (-not $mp.AntivirusEnabled) { $health = 'disabled' }
  elseif (-not $mp.RealTimeProtectionEnabled) { $health = 'realtime_off' }
  elseif ([int]$mp.AntivirusSignatureAge -gt 7) { $health = 'stale_signatures' }
  $defender = $null
  foreach ($row in $found) {
    if (([string]$row.product_name) -match 'Defender') { $defender = $row; break }
  }
  if ($defender) {
    $defender.realtime_enabled = [bool]$mp.RealTimeProtectionEnabled
    $defender.engine_version = [string]$mp.AMEngineVersion
    $defender.product_version = [string]$mp.AMProductVersion
    $defender.signature_age_hours = [int]$mp.AntivirusSignatureAge * 24
    $defender.health = $health
  } else {
    Add-Av 'Microsoft Defender' ([bool]$mp.RealTimeProtectionEnabled) $health ([string]$mp.AMEngineVersion) ([string]$mp.AMProductVersion) ([int]$mp.AntivirusSignatureAge * 24) 'defender'
  }
}

$serviceMap = @{
  'WinDefend' = 'Microsoft Defender'
  'Sense' = 'Microsoft Defender for Endpoint'
  'ekrn' = 'ESET'
  'avp' = 'Kaspersky'
  'SepMasterService' = 'Symantec Endpoint Protection'
  'McShield' = 'McAfee'
  'SAVService' = 'Sophos'
  'VSSERV' = 'Bitdefender'
}
foreach ($svcName in @($serviceMap.Keys)) {
  $svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue
  if (-not $svc) { continue }
  $label = [string]$serviceMap[$svcName]
  $known = $false
  foreach ($row in $found) {
    $current = ([string]$row.product_name).ToLower()
    if ($current -eq $label.ToLower()) { $known = $true; break }
    if ($label -eq 'Microsoft Defender' -and $current.Contains('defender') -and -not $current.Contains('endpoint')) { $known = $true; break }
  }
  if ($known) { continue }
  $running = $svc.Status -eq 'Running'
  Add-Av $label $running $(if ($running) { 'ok' } else { 'disabled' }) $null $null $null 'service'
}

if ($found.Count -eq 0) {
  $needles = @('antivirus', 'anti-virus', 'endpoint protection', 'eset', 'kaspersky', 'bitdefender', 'sophos', 'norton', 'mcafee', 'trend micro', 'crowdstrike', 'sentinelone', 'malwarebytes', 'avast')
  $paths = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
  )
  foreach ($item in @(Get-ItemProperty $paths)) {
    $name = [string]$item.DisplayName
    if (-not $name) { continue }
    $low = $name.ToLower()
    $hit = $false
    foreach ($needle in $needles) {
      if ($low.Contains($needle)) { $hit = $true; break }
    }
    if ($hit) { Add-Av $name $null 'unknown' $null ([string]$item.DisplayVersion) $null 'installed' }
  }
}

$primary = $null
foreach ($row in $found) {
  if ($row.realtime_enabled -eq $true) { $primary = $row; break }
}
if (-not $primary -and $found.Count -gt 0) { $primary = $found[0] }

@{
  ok = $true
  count = [int]$found.Count
  products = @($found)
  product_name = $(if ($primary) { $primary.product_name } else { $null })
  realtime_enabled = $(if ($primary) { $primary.realtime_enabled } else { $null })
  engine_version = $(if ($primary) { $primary.engine_version } else { $null })
  product_version = $(if ($primary) { $primary.product_version } else { $null })
  signature_age_hours = $(if ($primary) { $primary.signature_age_hours } else { $null })
  health = $(if ($primary) { $primary.health } else { 'unavailable' })
  antivirus_enabled = $(if ($mp) { [bool]$mp.AntivirusEnabled } else { $null })
  detail = $(if ($found.Count -eq 0) { 'Kayıtlı antivirüs bulunamadı.' } else { $null })
} | ConvertTo-Json -Compress -Depth 6
""",
        timeout=35,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Antivirüs durumu okunamadı.")
    data["products"] = _as_list(data.get("products"))
    return normalize_antivirus(data)


def backup_status() -> dict[str, Any]:
    data = _ps_json(
        r"""
$ErrorActionPreference = 'SilentlyContinue'
$wb = $null
try { $wb = Get-WBSummary } catch { $wb = $null }
if ($wb) {
  @{
    ok = $true
    product_name = 'Windows Server Backup'
    last_success_at = if ($wb.LastSuccessfulBackupTime) { $wb.LastSuccessfulBackupTime.ToUniversalTime().ToString('o') } else { $null }
    last_failure_at = if ($wb.LastBackupTime -and $wb.LastSuccessfulBackupTime -and $wb.LastBackupTime -ne $wb.LastSuccessfulBackupTime) { $wb.LastBackupTime.ToUniversalTime().ToString('o') } else { $null }
    last_duration_sec = $null
    last_size_bytes = $null
    destination_ok = $null
    verified_at = $null
    detail = 'Windows Server Backup özeti. Doğrulama ayrı kontrol ister.'
    jobs = @()
  } | ConvertTo-Json -Compress -Depth 4
  return
}
@{
  ok = $true
  product_name = $null
  last_success_at = $null
  last_failure_at = $null
  last_duration_sec = $null
  last_size_bytes = $null
  destination_ok = $null
  verified_at = $null
  detail = 'Bu sunucuda Windows Server Backup özeti yok. Üçüncü parti yedek adaptörü henüz bağlı değil.'
  jobs = @()
} | ConvertTo-Json -Compress -Depth 4
""",
        timeout=25,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Yedek durumu okunamadı.")
    data["jobs"] = _as_list(data.get("jobs"))
    return data


def network_inventory() -> dict[str, Any]:
    data = _ps_json(
        r"""
$ErrorActionPreference = 'SilentlyContinue'
$adapters = @()
foreach ($cfg in Get-NetIPConfiguration) {
  $ipv4 = @()
  foreach ($addr in @($cfg.IPv4Address)) { if ($addr.IPAddress) { $ipv4 += [string]$addr.IPAddress } }
  $dns = @()
  foreach ($d in @($cfg.DNSServer)) {
    foreach ($a in @($d.ServerAddresses)) { if ($a) { $dns += [string]$a } }
  }
  $gw = $null
  if ($cfg.IPv4DefaultGateway) { $gw = [string]$cfg.IPv4DefaultGateway.NextHop }
  $adapters += @{
    name = [string]$cfg.InterfaceAlias
    status = [string]$cfg.NetAdapter.Status
    mac = [string]$cfg.NetAdapter.MacAddress
    ipv4 = $ipv4
    gateway = $gw
    dns = $dns
    dns_suffix = [string]$cfg.NetIPv4Interface.Dhcp
  }
}
$dnsServers = @()
$gateway = $null
$suffix = $null
foreach ($a in $adapters) {
  foreach ($d in @($a.dns)) { if ($d -and ($dnsServers -notcontains $d)) { $dnsServers += $d } }
  if (-not $gateway -and $a.gateway) { $gateway = $a.gateway }
}
$suffix = [string](Get-DnsClientGlobalSetting).SuffixSearchList
@{
  ok = $true
  adapters = @($adapters)
  dns_servers = @($dnsServers)
  gateway = $gateway
  dns_suffix = $suffix
} | ConvertTo-Json -Compress -Depth 6
""",
        timeout=30,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Ağ envanteri okunamadı.")
    data["adapters"] = _as_list(data.get("adapters"))
    data["dns_servers"] = _as_list(data.get("dns_servers"))
    return data
