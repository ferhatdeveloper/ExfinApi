using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace ExfinApi.Setup;

public sealed partial class HostPage : Page
{
    private HostAdminClient.Auth _auth = HostAdminClient.ResolveLocalAuth();
    private readonly List<SessionRow> _sessions = new();
    private readonly List<ServiceRow> _services = new();
    private readonly List<GuardRow> _guardRows = new();

    public HostPage()
    {
        InitializeComponent();
        Loaded += async (_, _) =>
        {
            await EnsureAuthAsync();
            await RefreshSessionsAsync();
        };
    }

    private async void HostPivot_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        var header = (HostPivot.SelectedItem as PivotItem)?.Header?.ToString();
        if (header == "Servisler") await RefreshServicesAsync();
        else if (header == "Programlar") await RefreshProgramsAsync();
        else if (header == "Performans") await RefreshPerfAsync();
        else if (header == "RDP koruma") await RefreshGuardAsync();
        else if (header == "Lisans") await RefreshLicenseAsync();
        else if (header == "Yedekleme") await RefreshBackupAsync();
        else if (header == "Eklentiler") await RefreshAddonsAsync();
        else if (header == "Oturumlar") await RefreshSessionsAsync();
    }

    private void RefreshAuthText()
    {
        _auth = HostAdminClient.ResolveLocalAuth();
        AuthText.Text = $"API: {_auth.BaseUrl}"
            + (string.IsNullOrWhiteSpace(_auth.Bearer) ? "  ·  JWT yok" : "  ·  JWT var")
            + (string.IsNullOrWhiteSpace(_auth.ApiKey) ? "  ·  API anahtarı yok" : "  ·  API anahtarı kayıtlı");
    }

    private async Task EnsureAuthAsync()
    {
        RefreshAuthText();
        if (string.IsNullOrWhiteSpace(_auth.Bearer) && string.IsNullOrWhiteSpace(_auth.ApiKey))
            await PromptAdminAsync();
        RefreshAuthText();
    }

    private async Task<bool> ProbeAsync()
    {
        await EnsureAuthAsync();
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/status");
        if (ok) return true;
        StatusText.Text = HostAdminClient.ErrorMessage(body, status);
        return false;
    }

    private async void RefreshSessions_Click(object sender, RoutedEventArgs e) => await RefreshSessionsAsync();
    private async void RefreshServices_Click(object sender, RoutedEventArgs e) => await RefreshServicesAsync();
    private async void RefreshPrograms_Click(object sender, RoutedEventArgs e) => await RefreshProgramsAsync();
    private async void RefreshPerf_Click(object sender, RoutedEventArgs e) => await RefreshPerfAsync();
    private async void RefreshGuard_Click(object sender, RoutedEventArgs e) => await RefreshGuardAsync();
    private async void RefreshLicense_Click(object sender, RoutedEventArgs e) => await RefreshLicenseAsync();
    private async void RefreshBackup_Click(object sender, RoutedEventArgs e) => await RefreshBackupAsync();
    private async void RefreshAddons_Click(object sender, RoutedEventArgs e) => await RefreshAddonsAsync();
    private async void AdminLogin_Click(object sender, RoutedEventArgs e) => await PromptAdminAsync();
    private async void LoadUsers_Click(object sender, RoutedEventArgs e) => await LoadUsersAsync();

    private async Task RefreshSessionsAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/sessions");
        if (!ok)
        {
            StatusText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        _sessions.Clear();
        SessionList.Items.Clear();
        using var doc = HostAdminClient.Parse(body);
        if (doc?.RootElement.TryGetProperty("sessions", out var arr) == true && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
            {
                var row = new SessionRow
                {
                    Id = ReadInt(el, "session_id"),
                    User = Text(el, "account", "username"),
                    State = Text(el, "state"),
                    Client = Text(el, "client_name"),
                    Protected = el.TryGetProperty("protected", out var prot) && prot.ValueKind == JsonValueKind.True,
                };
                _sessions.Add(row);
                SessionList.Items.Add($"{row.Id}  {row.User}  {row.Client}  {row.State}");
            }
        }
        StatusText.Text = $"{_sessions.Count} oturum";
    }

    private async void Disconnect_Click(object sender, RoutedEventArgs e) => await SessionActionAsync("disconnect");
    private async void Logoff_Click(object sender, RoutedEventArgs e) => await SessionActionAsync("logoff");

    private async Task SessionActionAsync(string action)
    {
        if (SessionList.SelectedIndex < 0 || SessionList.SelectedIndex >= _sessions.Count)
        {
            await SetupDialog.Show("Oturum", "Önce bir oturum seçin.");
            return;
        }
        var row = _sessions[SessionList.SelectedIndex];
        if (row.Protected || row.Id == 0)
        {
            await SetupDialog.Show("Oturum", "Bu oturum korunuyor.");
            return;
        }
        var title = action == "logoff" ? "Oturumu kapat" : "Bağlantıyı kes";
        if (!await SetupDialog.Confirm(title, $"{row.User} oturumu için {title.ToLowerInvariant()}?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, $"/api/v1/host/sessions/{row.Id}/{action}", new { confirm = true });
        if (!ok)
        {
            await SetupDialog.Show(title, HostAdminClient.ErrorMessage(body, status));
            return;
        }
        await RefreshSessionsAsync();
    }

    private async Task RefreshServicesAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/services");
        if (!ok)
        {
            StatusText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        _services.Clear();
        ServiceList.Items.Clear();
        using var doc = HostAdminClient.Parse(body);
        if (doc?.RootElement.TryGetProperty("services", out var arr) == true && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
            {
                var row = new ServiceRow
                {
                    Name = Text(el, "name"),
                    Display = Text(el, "display_name", "name"),
                    State = Text(el, "status", "state"),
                };
                _services.Add(row);
                ServiceList.Items.Add($"{row.Display}  ·  {row.State}");
            }
        }
        StatusText.Text = $"{_services.Count} servis";
    }

    private async void StartService_Click(object sender, RoutedEventArgs e) => await ServiceActionAsync("start");
    private async void StopService_Click(object sender, RoutedEventArgs e) => await ServiceActionAsync("stop");
    private async void RestartService_Click(object sender, RoutedEventArgs e) => await ServiceActionAsync("restart");

    private async Task ServiceActionAsync(string action)
    {
        if (ServiceList.SelectedIndex < 0 || ServiceList.SelectedIndex >= _services.Count)
        {
            await SetupDialog.Show("Servis", "Önce bir servis seçin.");
            return;
        }
        var row = _services[ServiceList.SelectedIndex];
        if (!await SetupDialog.Confirm("Servis", $"{row.Display} için {action}?"))
            return;
        var encoded = Uri.EscapeDataString(row.Name);
        object? payload = action == "start"
            ? null
            : new { confirm = true, confirm_critical = true, delay_sec = 3 };
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, $"/api/v1/host/services/{encoded}/{action}", payload);
        if (!ok)
        {
            await SetupDialog.Show("Servis", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        await RefreshServicesAsync();
    }

    private async Task RefreshProgramsAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/programs");
        ProgramList.Items.Clear();
        if (!ok)
        {
            StatusText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var key = doc?.RootElement.TryGetProperty("programs", out _) == true ? "programs" : "applications";
        if (doc?.RootElement.TryGetProperty(key, out var arr) == true && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
                ProgramList.Items.Add($"{Text(el, "name")}  {Text(el, "version")}");
        }
        StatusText.Text = $"{ProgramList.Items.Count} program";
    }

    private async Task RefreshPerfAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/performance?top=15");
        PerfText.Text = ok ? body : HostAdminClient.ErrorMessage(body, status);
        StatusText.Text = ok ? "Performans alındı." : PerfText.Text;
    }

    private async Task RefreshGuardAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/rdp/guard");
        _guardRows.Clear();
        GuardList.Items.Clear();
        if (!ok)
        {
            GuardText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var enabled = doc?.RootElement.TryGetProperty("enabled", out var en) == true && en.ValueKind == JsonValueKind.True;
        GuardText.Text = enabled ? "RDP koruma açık." : "RDP koruma kapalı.";
        if (doc?.RootElement.TryGetProperty("pending", out var pending) == true && pending.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in pending.EnumerateArray())
            {
                var row = new GuardRow
                {
                    Id = Text(el, "id"),
                    Label = Text(el, "username") + "  " + Text(el, "device_name", "client_name") + "  " + Text(el, "client_address"),
                };
                _guardRows.Add(row);
                GuardList.Items.Add(row.Label);
            }
        }
    }

    private async void EnableGuard_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("RDP koruma", "RDP koruma açılsın mı?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/rdp/guard/enable", new { enabled = true, confirm = true });
        if (!ok) await SetupDialog.Show("RDP koruma", HostAdminClient.ErrorMessage(body, status));
        await RefreshGuardAsync();
    }

    private async void DisableGuard_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("RDP koruma", "RDP koruma kapatılsın mı?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/rdp/guard/enable", new { enabled = false, confirm = true });
        if (!ok) await SetupDialog.Show("RDP koruma", HostAdminClient.ErrorMessage(body, status));
        await RefreshGuardAsync();
    }

    private async void ApproveGuard_Click(object sender, RoutedEventArgs e) => await GuardDecisionAsync(true);
    private async void DenyGuard_Click(object sender, RoutedEventArgs e) => await GuardDecisionAsync(false);

    private async Task GuardDecisionAsync(bool approve)
    {
        if (GuardList.SelectedIndex < 0 || GuardList.SelectedIndex >= _guardRows.Count)
        {
            await SetupDialog.Show("RDP koruma", "Önce bir istek seçin.");
            return;
        }
        var row = _guardRows[GuardList.SelectedIndex];
        var path = approve
            ? $"/api/v1/host/rdp/guard/requests/{row.Id}/approve"
            : $"/api/v1/host/rdp/guard/requests/{row.Id}/deny";
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Post, path, new { confirm = true });
        if (!ok) await SetupDialog.Show("RDP koruma", HostAdminClient.ErrorMessage(body, status));
        await RefreshGuardAsync();
    }

    private async void ApproveCode_Click(object sender, RoutedEventArgs e)
    {
        var code = GuardCodeBox.Text.Trim();
        if (code.Length == 0)
        {
            await SetupDialog.Show("RDP koruma", "Onay kodu gerekli.");
            return;
        }
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/rdp/guard/approve-code", new { code, confirm = true });
        if (!ok) await SetupDialog.Show("RDP koruma", HostAdminClient.ErrorMessage(body, status));
        await RefreshGuardAsync();
    }

    private async Task RefreshLicenseAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/logo-license");
        if (!ok)
        {
            LicenseText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var ready = doc?.RootElement.TryGetProperty("ready", out var r) == true && r.ValueKind == JsonValueKind.True;
        var session = "";
        if (doc?.RootElement.TryGetProperty("interactive_session", out var sess) == true && sess.ValueKind == JsonValueKind.Object)
            session = Text(sess, "username") + " (" + Text(sess, "state") + ")";
        if (string.IsNullOrWhiteSpace(session))
            session = "yok";
        var job = "";
        if (doc?.RootElement.TryGetProperty("job", out var jobEl) == true && jobEl.ValueKind == JsonValueKind.Object)
            job = Text(jobEl, "status") + " · " + Text(jobEl, "message");
        LicenseText.Text = $"Hazır: {(ready ? "evet" : "hayır")}\nOturum: {session}\nSon iş: {job}";
        StatusText.Text = "Lisans durumu alındı.";
    }

    private async void RenewLicense_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("Lisans", "SYS lisans yenileme başlatılsın mı?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/logo-license/renew", new { confirm = true });
        if (!ok)
        {
            await SetupDialog.Show("Lisans", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        await RefreshLicenseAsync();
    }

    private async Task RefreshBackupAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/plan");
        BackupList.Items.Clear();
        if (!ok)
        {
            BackupText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        BackupText.Text = "Yedek planı alındı.";
        using var doc = HostAdminClient.Parse(body);
        if (doc?.RootElement.TryGetProperty("destinations", out var arr) == true && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
                BackupList.Items.Add(Text(el, "kind", "type") + "  " + Text(el, "path", "name"));
        }
        var files = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/files");
        if (files.Ok)
        {
            using var fileDoc = HostAdminClient.Parse(files.Body);
            if (fileDoc?.RootElement.TryGetProperty("files", out var fileArr) == true && fileArr.ValueKind == JsonValueKind.Array)
            {
                foreach (var el in fileArr.EnumerateArray())
                    BackupList.Items.Add(Text(el, "name", "id"));
            }
        }
    }

    private async void RunBackup_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("Yedekleme", "Yedekleme başlatılsın mı?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/backup/run", new { confirm = true });
        StatusText.Text = ok ? "Yedekleme başladı." : HostAdminClient.ErrorMessage(body, status);
        await RefreshBackupAsync();
    }

    private async Task RefreshAddonsAsync()
    {
        if (!await ProbeAsync()) return;
        AddonList.Items.Clear();
        var rdp = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/rdp");
        var published = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/remoteapp");
        AddonText.Text = rdp.Ok ? "RDP durumu alındı." : HostAdminClient.ErrorMessage(rdp.Body, rdp.Status);
        if (published.Ok)
        {
            using var doc = HostAdminClient.Parse(published.Body);
            if (doc?.RootElement.TryGetProperty("apps", out var arr) == true && arr.ValueKind == JsonValueKind.Array)
            {
                foreach (var el in arr.EnumerateArray())
                    AddonList.Items.Add(Text(el, "name", "alias"));
            }
        }
    }

    private async Task LoadUsersAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/users");
        UserBox.Items.Clear();
        if (!ok)
        {
            StatusText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        if (doc?.RootElement.TryGetProperty("users", out var arr) == true && arr.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in arr.EnumerateArray())
                UserBox.Items.Add(Text(el, "name", "username"));
        }
    }

    private async void ChangePassword_Click(object sender, RoutedEventArgs e)
    {
        var user = UserBox.Text.Trim();
        if (string.IsNullOrWhiteSpace(user) || NewPassBox.Password != NewPass2Box.Password || NewPassBox.Password.Length == 0)
        {
            await SetupDialog.Show("Şifre", "Kullanıcı ve eşleşen yeni şifre gerekli.");
            return;
        }
        if (!await SetupDialog.Confirm("Şifre", $"{user} şifresi değiştirilsin mi?"))
            return;
        var encoded = Uri.EscapeDataString(user);
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth,
            HttpMethod.Post,
            $"/api/v1/host/users/{encoded}/password",
            new { new_password = NewPassBox.Password, confirm = true });
        await SetupDialog.Show("Şifre", ok ? "Şifre değiştirildi." : HostAdminClient.ErrorMessage(body, status));
        NewPassBox.Password = "";
        NewPass2Box.Password = "";
    }

    private async void RestartServer_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("Yeniden başlat", "Sunucu 15 saniye içinde yeniden başlatılsın mı?"))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/restart", new { confirm = true, delay_sec = 15 });
        await SetupDialog.Show("Yeniden başlat", ok ? "Yeniden başlatma zamanlandı." : HostAdminClient.ErrorMessage(body, status));
    }

    private async Task PromptAdminAsync()
    {
        var userBox = new TextBox { Header = "ERP kullanıcı" };
        var passBox = new PasswordBox { Header = "Şifre" };
        var panel = new StackPanel { Spacing = 8 };
        panel.Children.Add(userBox);
        panel.Children.Add(passBox);
        var dialog = new ContentDialog
        {
            Title = "Admin giriş",
            Content = panel,
            PrimaryButtonText = "Giriş",
            CloseButtonText = "İptal",
            XamlRoot = XamlRoot,
        };
        if (await dialog.ShowAsync() != ContentDialogResult.Primary)
            return;
        var user = userBox.Text.Trim();
        var pass = passBox.Password;
        if (user.Length == 0 || pass.Length == 0)
        {
            await SetupDialog.Show("Giriş", "Kullanıcı ve şifre gerekli.");
            return;
        }
        var firm = FirmRegistry.LoadProfile()?.FirmCode ?? HostAdminClient.ReadEnvValue("TENANT_CODE") ?? "";
        if (string.IsNullOrWhiteSpace(firm))
        {
            await SetupDialog.Show("Giriş", "Firma kodu yok. Önce kurulumu tamamlayın.");
            return;
        }
        var login = await ApiClient.LogoLoginAtAsync(_auth.BaseUrl, firm, user, pass);
        if (!login.Success || string.IsNullOrWhiteSpace(login.AccessToken))
        {
            await SetupDialog.Show("Giriş", login.Error ?? "Giriş başarısız");
            return;
        }
        FirmRegistry.SaveSession(new UserSession
        {
            AccessToken = login.AccessToken!,
            FirmCode = login.FirmCode ?? firm,
            Username = login.Username ?? user,
            DisplayName = login.DisplayName ?? user,
            ApiBaseUrl = login.ApiBaseUrl ?? _auth.BaseUrl,
            LoggedInAt = DateTimeOffset.UtcNow,
        });
        RefreshAuthText();
        StatusText.Text = "Admin oturumu açıldı.";
    }

    private static int ReadInt(JsonElement el, string name)
    {
        if (!el.TryGetProperty(name, out var value)) return 0;
        if (value.ValueKind == JsonValueKind.Number && value.TryGetInt32(out var number)) return number;
        return int.TryParse(value.ToString(), out var parsed) ? parsed : 0;
    }

    private static string Text(JsonElement el, params string[] names)
    {
        foreach (var name in names)
        {
            if (!el.TryGetProperty(name, out var value)) continue;
            if (value.ValueKind == JsonValueKind.String) return value.GetString() ?? "";
            if (value.ValueKind is JsonValueKind.Number or JsonValueKind.True or JsonValueKind.False)
                return value.ToString();
        }
        return "";
    }

    private sealed class SessionRow
    {
        public int Id { get; set; }
        public string User { get; set; } = "";
        public string State { get; set; } = "";
        public string Client { get; set; } = "";
        public bool Protected { get; set; }
    }

    private sealed class ServiceRow
    {
        public string Name { get; set; } = "";
        public string Display { get; set; } = "";
        public string State { get; set; } = "";
    }

    private sealed class GuardRow
    {
        public string Id { get; set; } = "";
        public string Label { get; set; } = "";
    }
}
