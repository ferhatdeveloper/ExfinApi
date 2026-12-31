using System.Security.Cryptography;
using System.Text.Json;

namespace ExfinApi.Setup;

public sealed class SetupDraft
{
    public string FirmName { get; set; } = "";
    public string FirmCode { get; set; } = "";
    public string LogoUser { get; set; } = "";
    public string LogoPass { get; set; } = "";
    public string SysUser { get; set; } = "";
    public string SysPass { get; set; } = "";
    public string FirmNo { get; set; } = "001";
    public string Period { get; set; } = "01";
    public string ApiPort { get; set; } = "8000";
    public string ApiKey { get; set; } = "";
    public string PublicApiUrl { get; set; } = "";
    public string DllPath { get; set; } = "";
    public string ExePath { get; set; } = "";
    public string ProgId { get; set; } = "UnityObjects.UnityApplication";
    public bool ObjectEnabled { get; set; }
    public bool ObjectWrite { get; set; }
    public bool InstallService { get; set; } = true;
    public bool AuthRequired { get; set; } = true;
    public bool OpenFirewall { get; set; } = true;
    public bool UseTunnel { get; set; } = true;
    public bool UseRedis { get; set; }
    public string RedisUrl { get; set; } = "";
    public bool UseRabbit { get; set; }
    public string RabbitUrl { get; set; } = "";
    public List<LocalConnection> Connections { get; set; } = new();
}

public static class SetupInstaller
{
    public static SetupDraft Load()
    {
        var draft = new SetupDraft();
        var profile = FirmRegistry.LoadProfile();
        if (profile is not null)
        {
            draft.FirmName = profile.FirmName;
            draft.FirmCode = profile.FirmCode;
            if (!string.IsNullOrWhiteSpace(profile.FirmNo)) draft.FirmNo = profile.FirmNo;
            if (!string.IsNullOrWhiteSpace(profile.Period)) draft.Period = profile.Period;
            if (!string.IsNullOrWhiteSpace(profile.ExfinApiUrl)) draft.PublicApiUrl = profile.ExfinApiUrl;
        }

        draft.ApiPort = HostAdminClient.ReadEnvValue("API_PORT") ?? HostAdminClient.ReadEnvValue("PORT") ?? "8000";
        draft.ApiKey = HostAdminClient.ReadEnvValue("API_KEY") ?? HostApiKeyStore.Load() ?? "";
        draft.LogoUser = HostAdminClient.ReadEnvValue("LOGO_OBJECT_USERNAME") ?? "";
        draft.LogoPass = HostAdminClient.ReadEnvValue("LOGO_OBJECT_PASSWORD") ?? "";
        draft.DllPath = HostAdminClient.ReadEnvValue("LOGO_OBJECT_DLL_PATH") ?? "";
        draft.ExePath = HostAdminClient.ReadEnvValue("LOGO_OBJECT_EXE_PATH") ?? "";
        draft.ProgId = HostAdminClient.ReadEnvValue("LOGO_OBJECT_PROGID") ?? draft.ProgId;
        draft.ObjectEnabled = IsTrue(HostAdminClient.ReadEnvValue("LOGO_OBJECT_ENABLED"));
        draft.ObjectWrite = IsTrue(HostAdminClient.ReadEnvValue("LOGO_OBJECT_WRITE_ENABLED"));
        draft.AuthRequired = !string.Equals(HostAdminClient.ReadEnvValue("AUTH_REQUIRED"), "false", StringComparison.OrdinalIgnoreCase);
        draft.RedisUrl = HostAdminClient.ReadEnvValue("REDIS_URL") ?? "";
        draft.UseRedis = !string.IsNullOrWhiteSpace(draft.RedisUrl);
        draft.RabbitUrl = HostAdminClient.ReadEnvValue("RABBITMQ_URL") ?? "";
        draft.UseRabbit = !string.IsNullOrWhiteSpace(draft.RabbitUrl);
        draft.Connections = FirmRegistry.ListLocalConnections();

        try
        {
            var sysPath = Path.Combine(ServiceHelper.InstallDir, "data", "logo_sys_admin.json");
            if (File.Exists(sysPath))
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(sysPath));
                if (doc.RootElement.TryGetProperty("username", out var user))
                    draft.SysUser = user.GetString() ?? "";
            }
        }
        catch
        {
            // ignore
        }

        return draft;
    }

    public static async Task<(bool Ok, string Message)> SaveAsync(SetupDraft draft, Action<string>? status)
    {
        var firmName = draft.FirmName.Trim();
        var firmCode = FirmRegistry.NormalizeFirmCode(draft.FirmCode);
        if (string.IsNullOrWhiteSpace(firmName))
            return (false, "Firma adı zorunlu.");
        if (firmCode.Length < 2)
            firmCode = FirmRegistry.SuggestCodeFromName(firmName);

        var existing = FirmRegistry.LoadProfile();
        if (existing is { FirmLocked: true } || FirmRegistry.IsSetupCompleted())
        {
            var lockedCode = FirmRegistry.NormalizeFirmCode(existing?.FirmCode ?? firmCode);
            var lockedName = (existing?.FirmName ?? firmName).Trim();
            if (!string.Equals(firmCode, lockedCode, StringComparison.OrdinalIgnoreCase)
                || !string.Equals(firmName, lockedName, StringComparison.OrdinalIgnoreCase))
                return (false, "Firma adı ve kodu kilitli.");
            firmCode = lockedCode;
            firmName = lockedName;
        }

        if (draft.Connections.Count == 0)
            return (false, "En az bir MSSQL dataset ekleyin.");

        var primary = draft.Connections.FirstOrDefault(item => item.IsDefault) ?? draft.Connections[0];
        if (string.IsNullOrWhiteSpace(primary.MssqlHost) || string.IsNullOrWhiteSpace(primary.MssqlDatabase))
            return (false, "Varsayılan dataset için MSSQL host ve database zorunlu.");
        if (string.IsNullOrWhiteSpace(primary.MssqlUser))
            return (false, "Varsayılan dataset için MSSQL kullanıcı zorunlu.");

        if (draft.ObjectEnabled && (string.IsNullOrWhiteSpace(draft.LogoUser) || string.IsNullOrEmpty(draft.LogoPass)))
            return (false, "Object açıkken ERP kullanıcı ve şifre zorunlu.");

        status?.Invoke("MSSQL dataset doğrulanıyor...");
        foreach (var conn in draft.Connections)
        {
            var (sqlOk, sqlMsg) = ServiceHelper.TestMssql(
                conn.MssqlHost,
                conn.MssqlPort > 0 ? conn.MssqlPort : 1433,
                conn.MssqlDatabase,
                conn.MssqlUser,
                conn.MssqlPassword,
                conn.MssqlDriver);
            conn.LastTestAt = DateTimeOffset.UtcNow.ToString("O");
            conn.LastTestStatus = sqlOk ? "ok" : "fail";
            if (!sqlOk)
                return (false, $"'{conn.Name}' SQL doğru değil.\n{sqlMsg}");
        }

        var logoUser = string.IsNullOrWhiteSpace(draft.LogoUser) ? DefaultLoginCredentials.LogoUsername : draft.LogoUser.Trim();
        var logoPass = string.IsNullOrEmpty(draft.LogoPass) ? DefaultLoginCredentials.LogoPassword : draft.LogoPass;
        if (draft.ObjectEnabled)
        {
            logoUser = draft.LogoUser.Trim();
            logoPass = draft.LogoPass;
        }

        if (!int.TryParse(draft.ApiPort.Trim(), out var apiPort)) apiPort = 8000;
        var apiKey = draft.ApiKey.Trim();
        if (string.IsNullOrWhiteSpace(apiKey))
            apiKey = HostAdminClient.ReadEnvValue("API_KEY") ?? HostApiKeyStore.Load() ?? "";
        if (string.IsNullOrWhiteSpace(apiKey))
            apiKey = Convert.ToHexString(RandomNumberGenerator.GetBytes(32)).ToLowerInvariant();
        draft.ApiKey = apiKey;

        var jwt = HostAdminClient.ReadEnvValue("JWT_SECRET");
        if (string.IsNullOrWhiteSpace(jwt))
            jwt = Convert.ToBase64String(RandomNumberGenerator.GetBytes(32));

        var redisUrl = draft.UseRedis ? draft.RedisUrl.Trim() : "";
        var rabbitUrl = draft.UseRabbit ? draft.RabbitUrl.Trim() : "";
        var updates = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            ["SETUP_COMPLETED"] = "true",
            ["TENANT_CODE"] = firmCode,
            ["TENANT_NAME"] = firmName,
            ["API_HOST"] = "0.0.0.0",
            ["API_PORT"] = apiPort.ToString(),
            ["PORT"] = apiPort.ToString(),
            ["MSSQL_HOST"] = primary.MssqlHost.Trim(),
            ["MSSQL_PORT"] = (primary.MssqlPort > 0 ? primary.MssqlPort : 1433).ToString(),
            ["MSSQL_DATABASE"] = primary.MssqlDatabase.Trim(),
            ["MSSQL_USER"] = primary.MssqlUser.Trim(),
            ["MSSQL_PASSWORD"] = primary.MssqlPassword,
            ["MSSQL_DRIVER"] = string.IsNullOrWhiteSpace(primary.MssqlDriver) ? OdbcSupport.Driver18 : primary.MssqlDriver,
            ["MSSQL_ENCRYPT"] = "false",
            ["MSSQL_TRUST_SERVER_CERTIFICATE"] = "true",
            ["LOGO_OBJECT_ENABLED"] = draft.ObjectEnabled ? "true" : "false",
            ["LOGO_OBJECT_WRITE_ENABLED"] = draft.ObjectEnabled && draft.ObjectWrite ? "true" : "false",
            ["LOGO_OBJECT_READ_VIA_OBJECT"] = "false",
            ["LOGO_OBJECT_IDLE_POLICY"] = "serialize",
            ["LOGO_OBJECT_MAX_CONCURRENT"] = "1",
            ["LOGO_OBJECT_WRITE_QUEUE"] = "exfin.object.writes",
            ["LOGO_OBJECT_DLL_PATH"] = EnvWriter.NormalizeWindowsPath(draft.DllPath),
            ["LOGO_OBJECT_EXE_PATH"] = EnvWriter.NormalizeWindowsPath(draft.ExePath),
            ["LOGO_OBJECT_PROGID"] = string.IsNullOrWhiteSpace(draft.ProgId) ? "UnityObjects.UnityApplication" : draft.ProgId.Trim(),
            ["LOGO_OBJECT_MODE"] = "auto",
            ["LOGO_OBJECT_USERNAME"] = logoUser,
            ["LOGO_OBJECT_PASSWORD"] = logoPass,
            ["LOGO_REST_USERNAME"] = logoUser,
            ["LOGO_REST_PASSWORD"] = logoPass,
            ["DEFAULT_FIRM_NO"] = string.IsNullOrWhiteSpace(draft.FirmNo) ? "001" : draft.FirmNo.Trim(),
            ["DEFAULT_PERIOD"] = string.IsNullOrWhiteSpace(draft.Period) ? "01" : draft.Period.Trim(),
            ["FIRM_NO"] = string.IsNullOrWhiteSpace(draft.FirmNo) ? "001" : draft.FirmNo.Trim(),
            ["PERIOD"] = string.IsNullOrWhiteSpace(draft.Period) ? "01" : draft.Period.Trim(),
            ["ALLOW_ENV_CONNECTION_FALLBACK"] = "true",
            ["AUTH_REQUIRED"] = draft.AuthRequired ? "true" : "false",
            ["API_KEY"] = apiKey,
            ["JWT_SECRET"] = jwt!,
            ["CORS_ORIGINS"] = "*",
            ["REDIS_URL"] = redisUrl,
            ["RABBITMQ_URL"] = rabbitUrl,
            ["RABBITMQ_REPORT_QUEUE"] = "exfin.report.jobs",
            ["REALTIME_POLLER_ENABLED"] = "false",
            ["MERKEZ_REST_URL"] = MerkezTenantClient.DefaultRestBase,
            ["MERKEZ_BRIDGE_URL"] = MerkezClient.DefaultBridgeBase,
            ["MERKEZ_REGISTER_TOKEN"] = MerkezTenantClient.DefaultRegisterToken,
            ["MERKEZ_LICENSE_ENFORCED"] = "true",
        };

        status?.Invoke("Yayın adresi hazırlanıyor...");
        var clientUrl = ServiceHelper.FormatClientApiUrl(apiPort, firmCode);
        if (draft.UseTunnel)
        {
            try
            {
                var lanly = await LanlyHostnameClient.ProvisionAsync(firmCode, apiPort, firmName);
                if (lanly.Ok && !string.IsNullOrWhiteSpace(lanly.Url))
                {
                    clientUrl = lanly.Url.TrimEnd('/');
                    CloudflareTunnelHelper.StartNamed(lanly.TunnelToken ?? "", apiPort, clientUrl);
                }
            }
            catch (Exception ex)
            {
                status?.Invoke("Tünel atlandı: " + ex.Message);
            }
        }
        else
        {
            CloudflareTunnelHelper.StopQuickTunnelQuiet();
        }

        updates["PUBLIC_API_URL"] = clientUrl;
        updates["EXFIN_PUBLIC_API_URL"] = clientUrl;
        draft.PublicApiUrl = clientUrl;

        status?.Invoke("Merkez kaydı yazılıyor...");
        var merkezSynced = false;
        string? licenseExpiry = null;
        int? maxUsers = null;
        try
        {
            var rpc = MerkezTenantClient.EnsureRegistered(
                MerkezTenantClient.DefaultRestBase,
                MerkezTenantClient.DefaultRegisterToken,
                firmCode,
                firmName,
                clientUrl,
                notes: "EXFIN API Setup");
            if (rpc.Ok)
            {
                merkezSynced = true;
                maxUsers = rpc.MaxUsers;
                licenseExpiry = rpc.LicenseExpiry?.ToString("yyyy-MM-dd");
                MerkezTenantClient.UpsertApiKey(firmCode, apiKey);
            }
            else
            {
                var cont = await SetupDialog.Confirm(
                    "Merkez uyarısı",
                    "Merkez kaydı yazılamadı.\n" + (rpc.Message ?? rpc.Error ?? "") + "\n\nYerel kuruluma devam edilsin mi?");
                if (!cont) return (false, "Kurulum iptal edildi.");
            }
        }
        catch (Exception ex)
        {
            var cont = await SetupDialog.Confirm("Merkez uyarısı", ex.Message + "\n\nYerel kuruluma devam edilsin mi?");
            if (!cont) return (false, "Kurulum iptal edildi.");
        }

        var installDir = ServiceHelper.InstallDir;
        var envPath = Path.Combine(installDir, ".env");
        try
        {
            EnvWriter.Merge(envPath, updates);
            Directory.CreateDirectory(Path.Combine(installDir, "data"));
            Directory.CreateDirectory(Path.Combine(installDir, "logs"));
            HostApiKeyStore.Save(apiKey);
            SaveSysAdmin(draft, logoUser);
            FirmRegistry.MarkSetupCompleted(new FirmProfile
            {
                FirmName = firmName,
                FirmCode = firmCode,
                FirmNo = updates["FIRM_NO"],
                Period = updates["PERIOD"],
                FirmLocked = true,
                MerkezSynced = merkezSynced,
                LicenseExpiry = licenseExpiry,
                MaxUsers = maxUsers,
                ExfinApiUrl = clientUrl,
            });
            if (!draft.Connections.Any(item => item.IsDefault))
                draft.Connections[0].IsDefault = true;
            FirmRegistry.SaveLocalConnections(draft.Connections);
        }
        catch (Exception ex)
        {
            return (false, "Kayıt yazılamadı: " + ex.Message);
        }

        var message = $".env kaydedildi.\nFirma: {firmName} ({firmCode})\nAPI: {clientUrl}";
        var ok = true;
        if (draft.InstallService)
        {
            status?.Invoke("Windows servisi kuruluyor...");
            var (svcOk, detail) = ServiceHelper.InstallAndStart(
                apiPort,
                openFirewall: draft.OpenFirewall,
                installWorker: draft.UseRabbit && !string.IsNullOrWhiteSpace(rabbitUrl));
            ok = svcOk;
            message += svcOk ? "\nServis: OK" : "\nServis uyarısı: " + Trim(detail, 240);
        }
        else if (draft.OpenFirewall)
        {
            var (fwOk, fwMsg) = ServiceHelper.EnsureFirewallRule(apiPort);
            message += "\nFirewall: " + fwMsg;
            if (!fwOk) ok = false;
        }

        return (ok, message);
    }

    private static void SaveSysAdmin(SetupDraft draft, string logoUser)
    {
        var username = draft.SysUser.Trim();
        if (string.IsNullOrWhiteSpace(username) && string.IsNullOrEmpty(draft.SysPass))
            return;
        if (string.IsNullOrWhiteSpace(username))
            username = logoUser;

        var path = Path.Combine(ServiceHelper.InstallDir, "data", "logo_sys_admin.json");
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var payload = new Dictionary<string, string?>
        {
            ["username"] = username,
            ["updated_at"] = DateTimeOffset.UtcNow.ToString("O"),
        };
        if (!string.IsNullOrEmpty(draft.SysPass))
        {
            payload["password"] = draft.SysPass;
        }
        else if (File.Exists(path))
        {
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(path));
                if (doc.RootElement.TryGetProperty("password", out var existing) && existing.ValueKind == JsonValueKind.String)
                    payload["password"] = existing.GetString();
                else if (doc.RootElement.TryGetProperty("password_encrypted", out var encrypted) && encrypted.ValueKind == JsonValueKind.String)
                    payload["password_encrypted"] = encrypted.GetString();
            }
            catch
            {
                // mevcut kayıt okunamazsa yeni kullanıcı adı yazılır
            }
        }
        File.WriteAllText(path, JsonSerializer.Serialize(payload, new JsonSerializerOptions { WriteIndented = true }));
    }

    private static bool IsTrue(string? value) =>
        string.Equals(value, "true", StringComparison.OrdinalIgnoreCase) || value == "1";

    private static string Trim(string? text, int max)
    {
        var value = (text ?? "").Replace('\r', ' ').Replace('\n', ' ').Trim();
        return value.Length <= max ? value : value[..max] + "...";
    }
}
