using System.Diagnostics;
using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace ExfinApi.Setup;

public sealed partial class HostPage
{
    private readonly List<BackupDestRow> _backupDestinations = new();
    private readonly List<GoogleFolderItem> _googleFolders = new();
    private bool _googleUserBusy;

    private sealed class BackupDestRow
    {
        public string Kind { get; set; } = "folder";
        public string Path { get; set; } = "";
        public string FolderId { get; set; } = "";
        public string Account { get; set; } = "";
        public bool Enabled { get; set; } = true;
        public string Label => (Kind == "gdrive" ? "Drive" : "Klasör") + "  " +
            (string.IsNullOrWhiteSpace(Account) ? Path : Account + " / " + Path);
    }

    private sealed class GoogleFolderItem
    {
        public string Id { get; set; } = "";
        public string Name { get; set; } = "";
        public override string ToString() => Name;
    }

    private async void SaveBackupPlan_Click(object sender, RoutedEventArgs e) => await SaveBackupPlanAsync();
    private async void GoogleLogin_Click(object sender, RoutedEventArgs e) => await GoogleLoginAsync();
    private async void GoogleDisconnect_Click(object sender, RoutedEventArgs e) => await GoogleDisconnectAsync();
    private async void GoogleFolders_Click(object sender, RoutedEventArgs e) => await LoadGoogleFoldersAsync();
    private async void GoogleAddDest_Click(object sender, RoutedEventArgs e) => await AddGoogleDestinationAsync();

    private async void GoogleUser_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_googleUserBusy) return;
        await RefreshSelectedGoogleAsync();
        if (!string.IsNullOrWhiteSpace(SelectedGoogleAccount()))
            await LoadGoogleFoldersAsync(silent: true);
    }

    private void AddBackupFolder_Click(object sender, RoutedEventArgs e)
    {
        var path = BackupFolderBox.Text.Trim();
        if (path.Length == 0) return;
        _backupDestinations.Add(new BackupDestRow { Kind = "folder", Path = path, Enabled = true });
        RefreshDestinationList();
    }

    private async Task RefreshBackupAsync()
    {
        if (!await ProbeAsync()) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/plan");
        if (!ok)
        {
            BackupText.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        if (doc is null) return;
        var root = doc.RootElement;
        ApplyBackupOverview(root);
        FillGoogleUsers(root);
        await RefreshSelectedGoogleAsync();
        await LoadBackupFilesAsync();
        StatusText.Text = "Yedek planı alındı.";
    }

    private void ApplyBackupOverview(JsonElement root)
    {
        var running = false;
        if (root.TryGetProperty("state", out var state) && state.ValueKind == JsonValueKind.Object)
        {
            running = state.TryGetProperty("running", out var rn) && rn.ValueKind == JsonValueKind.True;
            var lastOk = state.TryGetProperty("last_ok", out var lo) && lo.ValueKind != JsonValueKind.Null
                ? (lo.ValueKind == JsonValueKind.True ? "başarılı" : "başarısız")
                : "henüz yok";
            var err = Text(state, "last_error");
            BackupText.Text = (running ? "Durum: yedekleme çalışıyor" : "Durum: son sonuç " + lastOk)
                + (string.IsNullOrWhiteSpace(err) ? "" : "\nHata: " + err);
        }
        else
        {
            BackupText.Text = "Yedek planı alındı.";
        }
        var backupPath = root.TryGetProperty("backup_path", out var bp) ? bp.GetString() ?? "" : "";
        if (!string.IsNullOrWhiteSpace(backupPath))
        {
            BackupText.Text += "\nYedekleme yolu: " + backupPath;
        }

        if (root.TryGetProperty("database_error", out var dberr)
            && dberr.ValueKind == JsonValueKind.String
            && !string.IsNullOrWhiteSpace(dberr.GetString()))
        {
            BackupText.Text += "\nSQL listesi: " + dberr.GetString();
        }

        var selected = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (root.TryGetProperty("plan", out var plan) && plan.ValueKind == JsonValueKind.Object)
        {
            BackupEnabledBox.IsChecked = plan.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True;
            BackupSqlBox.IsChecked = !plan.TryGetProperty("include_sql", out var sql) || sql.ValueKind != JsonValueKind.False;
            BackupDesktopBox.IsChecked = plan.TryGetProperty("include_desktop", out var desk) && desk.ValueKind == JsonValueKind.True;
            BackupScheduleBox.SelectedIndex = ScheduleIndex(Text(plan, "schedule"));
            if (plan.TryGetProperty("daily_hour", out var hr) && hr.TryGetInt32(out var hour))
                BackupHourBox.Value = Math.Clamp(hour, 0, 23);
            if (plan.TryGetProperty("keep_count", out var kc) && kc.TryGetInt32(out var keep))
                BackupKeepBox.Value = Math.Clamp(keep, 1, 90);
            if (plan.TryGetProperty("databases", out var chosen) && chosen.ValueKind == JsonValueKind.Array)
            {
                foreach (var db in chosen.EnumerateArray())
                {
                    var name = db.GetString();
                    if (!string.IsNullOrWhiteSpace(name)) selected.Add(name);
                }
            }
            _backupDestinations.Clear();
            if (plan.TryGetProperty("destinations", out var dests) && dests.ValueKind == JsonValueKind.Array)
            {
                foreach (var d in dests.EnumerateArray())
                {
                    var kind = Text(d, "kind", "type");
                    if (string.IsNullOrWhiteSpace(kind)) kind = "folder";
                    var path = Text(d, "path", "name");
                    var folderId = Text(d, "folder_id");
                    if (string.IsNullOrWhiteSpace(path) && string.IsNullOrWhiteSpace(folderId)) continue;
                    if (string.IsNullOrWhiteSpace(path)) path = "Google Drive";
                    _backupDestinations.Add(new BackupDestRow
                    {
                        Kind = kind,
                        Path = path,
                        FolderId = folderId,
                        Account = Text(d, "account"),
                        Enabled = !d.TryGetProperty("enabled", out var e) || e.ValueKind != JsonValueKind.False,
                    });
                }
            }
            RefreshDestinationList();
        }

        BackupDbList.Items.Clear();
        if (root.TryGetProperty("databases", out var dbs) && dbs.ValueKind == JsonValueKind.Array)
        {
            foreach (var db in dbs.EnumerateArray())
            {
                var name = db.GetString() ?? "";
                if (name.Length == 0) continue;
                BackupDbList.Items.Add(name);
                if (selected.Count == 0 || selected.Contains("*") || selected.Contains(name))
                    BackupDbList.SelectedItems.Add(name);
            }
        }

        if (root.TryGetProperty("suggested_gdrive_paths", out var drives)
            && drives.ValueKind == JsonValueKind.Array
            && string.IsNullOrWhiteSpace(BackupFolderBox.Text))
        {
            foreach (var drive in drives.EnumerateArray())
            {
                var path = drive.GetString();
                if (!string.IsNullOrWhiteSpace(path))
                {
                    BackupFolderBox.Text = path;
                    break;
                }
            }
        }

        ApplyGoogleStatus(root);
    }

    private void RefreshDestinationList()
    {
        BackupList.Items.Clear();
        foreach (var row in _backupDestinations)
            BackupList.Items.Add(row.Label);
    }

    private async Task LoadBackupFilesAsync()
    {
        BackupFileList.Items.Clear();
        var files = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/files");
        if (!files.Ok) return;
        using var fileDoc = HostAdminClient.Parse(files.Body);
        if (fileDoc?.RootElement.TryGetProperty("files", out var fileArr) != true || fileArr.ValueKind != JsonValueKind.Array)
            return;
        foreach (var el in fileArr.EnumerateArray())
        {
            var source = Text(el, "source") == "gdrive" ? "Drive " + Text(el, "account") : "Klasör";
            BackupFileList.Items.Add(Text(el, "name", "id") + "  ·  " + source);
        }
    }

    private object BuildBackupPlanPayload()
    {
        var databases = new List<string>();
        foreach (var item in BackupDbList.SelectedItems)
        {
            var name = item?.ToString();
            if (!string.IsNullOrWhiteSpace(name)) databases.Add(name);
        }
        if (databases.Count == 0 && BackupSqlBox.IsChecked == true)
            databases.Add("*");
        return new
        {
            enabled = BackupEnabledBox.IsChecked == true,
            include_sql = BackupSqlBox.IsChecked != false,
            include_desktop = BackupDesktopBox.IsChecked == true,
            databases,
            schedule = ScheduleKey(BackupScheduleBox.SelectedIndex),
            daily_hour = (int)BackupHourBox.Value,
            keep_count = (int)BackupKeepBox.Value,
            destinations = _backupDestinations.Select(row => new
            {
                kind = row.Kind,
                path = row.Path,
                folder_id = row.FolderId,
                account = row.Account,
                enabled = row.Enabled,
            }).ToList(),
        };
    }

    private async Task<bool> SaveBackupPlanAsync()
    {
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Put, "/api/v1/host/backup/plan", BuildBackupPlanPayload());
        if (!ok)
        {
            await SetupDialog.Show("Yedekleme", HostAdminClient.ErrorMessage(body, status));
            return false;
        }
        StatusText.Text = "Yedekleme planı kaydedildi.";
        await RefreshBackupAsync();
        return true;
    }

    private async void RunBackup_Click(object sender, RoutedEventArgs e)
    {
        if (!await SetupDialog.Confirm("Yedekleme", "SQL yedeği alınıp hedeflere yüklensin mi?"))
            return;
        if (!await SaveBackupPlanAsync())
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/backup/run", new { confirm = true });
        StatusText.Text = ok ? "Yedekleme başladı." : HostAdminClient.ErrorMessage(body, status);
        await RefreshBackupAsync();
    }

    private void FillGoogleUsers(JsonElement root)
    {
        var current = SelectedGoogleAccount();
        _googleUserBusy = true;
        GoogleUserBox.Items.Clear();
        if (root.TryGetProperty("windows_users", out var users) && users.ValueKind == JsonValueKind.Array)
        {
            foreach (var user in users.EnumerateArray())
            {
                var name = user.GetString();
                if (!string.IsNullOrWhiteSpace(name))
                    GoogleUserBox.Items.Add(name);
            }
        }
        if (GoogleUserBox.Items.Count == 0
            && root.TryGetProperty("google", out var google)
            && google.TryGetProperty("accounts", out var accounts)
            && accounts.ValueKind == JsonValueKind.Array)
        {
            foreach (var acc in accounts.EnumerateArray())
            {
                var name = Text(acc, "account");
                if (!string.IsNullOrWhiteSpace(name))
                    GoogleUserBox.Items.Add(name);
            }
        }
        if (!string.IsNullOrWhiteSpace(current))
        {
            for (var i = 0; i < GoogleUserBox.Items.Count; i++)
            {
                if (string.Equals(GoogleUserBox.Items[i]?.ToString(), current, StringComparison.OrdinalIgnoreCase))
                {
                    GoogleUserBox.SelectedIndex = i;
                    break;
                }
            }
        }
        else if (GoogleUserBox.Items.Count > 0)
        {
            GoogleUserBox.SelectedIndex = 0;
        }
        _googleUserBusy = false;
    }

    private string SelectedGoogleAccount() => GoogleUserBox.SelectedItem?.ToString()?.Trim() ?? "";

    private async Task RefreshSelectedGoogleAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account))
        {
            GoogleStatusText.Text = "Google: önce Windows kullanıcısı seçin";
            return;
        }
        var poll = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Get, "/api/v1/host/backup/google?account=" + Uri.EscapeDataString(account));
        if (!poll.Ok)
        {
            GoogleStatusText.Text = "Google: " + HostAdminClient.ErrorMessage(poll.Body, poll.Status);
            return;
        }
        using var st = HostAdminClient.Parse(poll.Body);
        if (st is not null) ApplyGoogleStatus(st.RootElement);
    }

    private void ApplyGoogleStatus(JsonElement root)
    {
        var google = root;
        if (root.TryGetProperty("google", out var nested) && nested.ValueKind == JsonValueKind.Object)
            google = nested;
        else if (!root.TryGetProperty("connected", out _))
            return;
        var connected = google.TryGetProperty("connected", out var c) && c.ValueKind == JsonValueKind.True;
        var email = Text(google, "email");
        var account = Text(google, "account");
        if (string.IsNullOrWhiteSpace(account)) account = SelectedGoogleAccount();
        var clientId = Text(google, "client_id");
        if (!string.IsNullOrWhiteSpace(clientId) && string.IsNullOrWhiteSpace(GoogleClientIdBox.Text))
            GoogleClientIdBox.Text = clientId;
        GoogleStatusText.Text = connected
            ? $"Google: {account} bağlı{(string.IsNullOrWhiteSpace(email) ? "" : "  ·  " + email)}"
            : $"Google: {account} bağlı değil — tarayıcıda Google ile giriş yapın";
    }

    private async Task<bool> SaveGoogleClientAsync()
    {
        var clientId = GoogleClientIdBox.Text.Trim();
        if (clientId.Length < 8)
        {
            await SetupDialog.Show("Google Drive", "Google Cloud masaüstü OAuth Client ID yazın.");
            return false;
        }
        var secret = GoogleClientSecretBox.Password;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth,
            HttpMethod.Put,
            "/api/v1/host/backup/google/client",
            new
            {
                client_id = clientId,
                client_secret = string.IsNullOrWhiteSpace(secret) ? null : secret,
            });
        GoogleClientSecretBox.Password = "";
        if (!ok)
        {
            await SetupDialog.Show("Google Drive", HostAdminClient.ErrorMessage(body, status));
            return false;
        }
        return true;
    }

    private async Task GoogleLoginAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account))
        {
            await SetupDialog.Show("Google Drive", "Önce Windows kullanıcısını seçin.");
            return;
        }
        if (!await SaveGoogleClientAsync())
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/backup/google/start", new { account });
        if (!ok)
        {
            await SetupDialog.Show("Google Drive", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var url = doc?.RootElement.TryGetProperty("auth_url", out var au) == true ? au.GetString() : "";
        if (string.IsNullOrWhiteSpace(url))
        {
            await SetupDialog.Show("Google Drive", "Google giriş adresi alınamadı.");
            return;
        }
        Process.Start(new ProcessStartInfo { FileName = url, UseShellExecute = true });
        GoogleStatusText.Text = $"Google: {account} için tarayıcıda giriş bekleniyor...";
        for (var i = 0; i < 90; i++)
        {
            await Task.Delay(2000);
            var poll = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Get, "/api/v1/host/backup/google?account=" + Uri.EscapeDataString(account));
            if (!poll.Ok) continue;
            using var st = HostAdminClient.Parse(poll.Body);
            if (st is null) continue;
            ApplyGoogleStatus(st.RootElement);
            if (st.RootElement.TryGetProperty("connected", out var conn) && conn.ValueKind == JsonValueKind.True)
            {
                await LoadGoogleFoldersAsync();
                return;
            }
        }
        await SetupDialog.Show("Google Drive", "Google girişi zaman aşımına uğradı. Tarayıcıda girişi tamamlayıp Yenile'ye basın.");
    }

    private async Task GoogleDisconnectAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Post, "/api/v1/host/backup/google/disconnect", new { account });
        if (!ok)
        {
            await SetupDialog.Show("Google Drive", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        GoogleFolderBox.Items.Clear();
        _googleFolders.Clear();
        await RefreshBackupAsync();
    }

    private async Task LoadGoogleFoldersAsync(bool silent = false)
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth, HttpMethod.Get, "/api/v1/host/backup/google/folders?account=" + Uri.EscapeDataString(account));
        if (!ok)
        {
            if (!silent)
                await SetupDialog.Show("Google Drive", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        GoogleFolderBox.Items.Clear();
        _googleFolders.Clear();
        if (doc is null
            || !doc.RootElement.TryGetProperty("folders", out var arr)
            || arr.ValueKind != JsonValueKind.Array)
            return;
        foreach (var item in arr.EnumerateArray())
        {
            var id = Text(item, "id");
            var name = Text(item, "name");
            if (id.Length == 0 || name.Length == 0) continue;
            var row = new GoogleFolderItem { Id = id, Name = name };
            _googleFolders.Add(row);
            GoogleFolderBox.Items.Add(row);
        }
        if (GoogleFolderBox.Items.Count > 0)
            GoogleFolderBox.SelectedIndex = 0;
    }

    private async Task AddGoogleDestinationAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account) || GoogleFolderBox.SelectedItem is not GoogleFolderItem folder)
        {
            await SetupDialog.Show("Google Drive", "Önce kullanıcıyı seçip Google ile giriş yapın ve Drive klasörünü seçin.");
            return;
        }
        if (_backupDestinations.Any(row =>
                string.Equals(row.FolderId, folder.Id, StringComparison.OrdinalIgnoreCase)
                && string.Equals(row.Account, account, StringComparison.OrdinalIgnoreCase)))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
            _auth,
            HttpMethod.Post,
            "/api/v1/host/backup/google/folder",
            new { account, name = folder.Name, folder_id = folder.Id, parent_id = "root" });
        if (!ok)
        {
            await SetupDialog.Show("Google Drive", HostAdminClient.ErrorMessage(body, status));
            return;
        }
        _backupDestinations.Add(new BackupDestRow
        {
            Kind = "gdrive",
            Path = folder.Name,
            FolderId = folder.Id,
            Account = account,
            Enabled = true,
        });
        RefreshDestinationList();
    }

    private static string ScheduleKey(int index) => index switch
    {
        0 => "off",
        1 => "hourly",
        2 => "every_6_hours",
        4 => "weekly",
        _ => "daily",
    };

    private static int ScheduleIndex(string? key) => (key ?? "daily").Trim().ToLowerInvariant() switch
    {
        "off" => 0,
        "hourly" => 1,
        "every_6_hours" => 2,
        "weekly" => 4,
        _ => 3,
    };
}
