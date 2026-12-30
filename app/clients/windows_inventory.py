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


def antivirus_status() -> dict[str, Any]:
    data = _ps_json(
        r"""
$ErrorActionPreference = 'SilentlyContinue'
$mp = Get-MpComputerStatus
if (-not $mp) {
  @{
    ok = $true
    product_name = $null
    realtime_enabled = $null
    engine_version = $null
    signature_age_hours = $null
    health = 'unavailable'
    detail = 'Microsoft Defender durumu okunamadı.'
  } | ConvertTo-Json -Compress
  return
}
$health = 'ok'
if (-not $mp.AntivirusEnabled) { $health = 'disabled' }
elseif (-not $mp.RealTimeProtectionEnabled) { $health = 'realtime_off' }
elseif ([int]$mp.AntivirusSignatureAge -gt 7) { $health = 'stale_signatures' }
@{
  ok = $true
  product_name = 'Microsoft Defender'
  realtime_enabled = [bool]$mp.RealTimeProtectionEnabled
  engine_version = [string]$mp.AMEngineVersion
  product_version = [string]$mp.AMProductVersion
  signature_age_hours = [int]$mp.AntivirusSignatureAge * 24
  signature_age_days = [int]$mp.AntivirusSignatureAge
  health = $health
  antivirus_enabled = [bool]$mp.AntivirusEnabled
} | ConvertTo-Json -Compress
""",
        timeout=25,
    )
    if not isinstance(data, dict):
        raise HostAdminError("Antivirüs durumu okunamadı.")
    return data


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
