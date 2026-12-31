using System.Diagnostics;
using System.Drawing;
using System.Text.Json;
using System.Windows.Forms;

namespace ExfinApi.Setup;

public sealed partial class HostAdminForm
{
    private readonly Label _backupStatus = new();
    private readonly CheckBox _backupEnabled = new();
    private readonly CheckBox _backupSql = new();
    private readonly CheckBox _backupDesktop = new();
    private readonly CheckedListBox _backupDatabases = new();
    private readonly ComboBox _backupSchedule = new();
    private readonly NumericUpDown _backupHour = new();
    private readonly NumericUpDown _backupKeep = new();
    private readonly ListView _backupDestinations = new();
    private readonly ListView _backupFiles = new();
    private readonly TextBox _backupFolder = new();
    private readonly CheckBox _mailEnabled = new();
    private readonly CheckBox _mailOnSuccess = new();
    private readonly CheckBox _mailOnFailure = new();
    private readonly TextBox _mailTo = new();
    private readonly TextBox _mailToExfin = new();
    private readonly TextBox _smtpHost = new();
    private readonly NumericUpDown _smtpPort = new();
    private readonly TextBox _smtpUser = new();
    private readonly TextBox _smtpFrom = new();
    private readonly TextBox _smtpPassword = new();
    private readonly CheckBox _smtpTls = new();
    private readonly Label _mailHint = new();
    private readonly Label _googleStatus = new();
    private readonly TextBox _googleClientId = new();
    private readonly TextBox _googleClientSecret = new();
    private readonly ComboBox _googleFolders = new();
    private readonly ComboBox _googleUsers = new();
    private readonly TextBox _gofileToken = new();
    private readonly NumericUpDown _gofileExpire = new();
    private readonly Label _gofileHint = new();
    private readonly System.Windows.Forms.Timer _backupPoll = new() { Interval = 3000 };
    private bool _backupBound;
    private bool _googleUserBusy;

    private sealed class BackupDestRow
    {
        public string Kind { get; set; } = "folder";
        public string Path { get; set; } = "";
        public string FolderId { get; set; } = "";
        public string Account { get; set; } = "";
        public bool Enabled { get; set; } = true;
    }

    private sealed class GoogleFolderItem
    {
        public string Id { get; set; } = "";
        public string Name { get; set; } = "";
        public override string ToString() => Name;
    }

    private TabPage BuildBackupTab()
    {
        var page = new TabPage("Yedekleme");
        UiTheme.StyleTabPage(page);
        page.AutoScroll = true;

        var hint = UiTheme.CreateSectionHint(
            "SQL yedegi once .bak alinir, ziplenir, sonra Google Drive veya baska klasore zip olarak yuklenir. Istenirse masaustu de ziplenir.\n" +
            "Her Windows kullanicisinin Google Drive hesabi ayri baglanir. Masaustu yedegi o kullanicinin Drive'ina gider.\n" +
            "Durum maili istege bagli. RabbitMQ aciksa uzun yedek isi kuyruga alinir.",
            920);
        hint.Location = new Point(12, 8);
        hint.Size = new Size(920, 52);

        _backupStatus.Location = new Point(12, 62);
        _backupStatus.Size = new Size(920, 50);
        UiTheme.StyleLabel(_backupStatus, muted: true);
        _backupStatus.Text = "Durum: —";

        _backupEnabled.Text = "Periyodik yedekleme acik";
        _backupEnabled.Location = new Point(12, 116);
        _backupEnabled.AutoSize = true;
        UiTheme.StyleCheckBox(_backupEnabled);
        _backupSql.Text = "SQL yedegi";
        _backupSql.Location = new Point(220, 116);
        _backupSql.AutoSize = true;
        _backupSql.Checked = true;
        UiTheme.StyleCheckBox(_backupSql);
        _backupDesktop.Text = "Masaustu yedegi";
        _backupDesktop.Location = new Point(340, 116);
        _backupDesktop.AutoSize = true;
        UiTheme.StyleCheckBox(_backupDesktop);

        var dbLbl = new Label { Text = "SQL veritabanlari", Location = new Point(12, 140), Size = new Size(180, 20) };
        UiTheme.StyleLabel(dbLbl);
        _backupDatabases.Location = new Point(12, 154);
        _backupDatabases.Size = new Size(360, 110);
        _backupDatabases.CheckOnClick = true;
        UiTheme.StyleListBox(_backupDatabases);

        var schLbl = new Label { Text = "Periyot", Location = new Point(390, 132), Size = new Size(80, 20) };
        UiTheme.StyleLabel(schLbl, muted: true);
        _backupSchedule.Location = new Point(390, 154);
        _backupSchedule.Width = 180;
        _backupSchedule.DropDownStyle = ComboBoxStyle.DropDownList;
        _backupSchedule.Items.AddRange(new object[]
        {
            "Kapali",
            "Saatlik",
            "6 saatte bir",
            "Gunluk",
            "Haftalik",
        });
        _backupSchedule.SelectedIndex = 3;
        UiTheme.StyleComboBox(_backupSchedule);

        var hourLbl = new Label { Text = "Gunluk saat", Location = new Point(590, 132), Size = new Size(90, 20) };
        UiTheme.StyleLabel(hourLbl, muted: true);
        _backupHour.Location = new Point(590, 154);
        _backupHour.Width = 70;
        _backupHour.Minimum = 0;
        _backupHour.Maximum = 23;
        _backupHour.Value = 2;
        UiTheme.StyleNumeric(_backupHour);

        var keepLbl = new Label { Text = "Sakla (adet)", Location = new Point(680, 132), Size = new Size(90, 20) };
        UiTheme.StyleLabel(keepLbl, muted: true);
        _backupKeep.Location = new Point(680, 154);
        _backupKeep.Width = 70;
        _backupKeep.Minimum = 1;
        _backupKeep.Maximum = 90;
        _backupKeep.Value = 14;
        UiTheme.StyleNumeric(_backupKeep);

        var destLbl = new Label { Text = "Hedefler: Google Drive klasoru veya baska klasor", Location = new Point(390, 190), Size = new Size(400, 20) };
        UiTheme.StyleLabel(destLbl);
        _backupDestinations.Location = new Point(390, 212);
        _backupDestinations.Size = new Size(542, 110);
        _backupDestinations.View = View.Details;
        _backupDestinations.FullRowSelect = true;
        _backupDestinations.GridLines = true;
        _backupDestinations.HideSelection = false;
        _backupDestinations.Columns.Add("Tur", 90);
        _backupDestinations.Columns.Add("Klasor", 360);
        _backupDestinations.Columns.Add("Acik", 60);

        _backupFolder.Location = new Point(390, 330);
        _backupFolder.Width = 360;
        UiTheme.StyleTextBox(_backupFolder);
        _backupFolder.PlaceholderText = "Klasor yolu";
        var btnBrowse = MakeBtn("Sec", 756, 326, 56);
        btnBrowse.Click += (_, _) => BrowseBackupFolder();
        var btnDrive = MakeBtn("Drive", 816, 326, 62);
        btnDrive.Click += (_, _) => AddBackupDestination("gdrive");
        var btnFolder = MakeBtn("Klasor", 882, 326, 62);
        btnFolder.Click += (_, _) => AddBackupDestination("folder");

        var google = UiTheme.CreateGroup("Google Drive girisi — her kullanici ayri");
        google.Location = new Point(12, 368);
        google.Size = new Size(920, 200);
        _googleStatus.Location = new Point(16, 28);
        _googleStatus.Size = new Size(880, 22);
        UiTheme.StyleLabel(_googleStatus, muted: true);
        _googleStatus.Text = "Google: kullanici secin";
        var userLbl = new Label { Text = "Windows kullanicisi", Location = new Point(16, 56), Size = new Size(140, 20) };
        UiTheme.StyleLabel(userLbl, muted: true);
        _googleUsers.Location = new Point(160, 52);
        _googleUsers.Width = 220;
        _googleUsers.DropDownStyle = ComboBoxStyle.DropDownList;
        UiTheme.StyleComboBox(_googleUsers);
        _googleUsers.SelectedIndexChanged += async (_, _) => await OnGoogleUserChangedAsync().ConfigureAwait(true);
        AddBackupField(google, "Client ID", _googleClientId, 84, 90, 360);
        _googleClientId.PlaceholderText = "Google Cloud masaustu OAuth Client ID";
        AddBackupField(google, "Client secret", _googleClientSecret, 116, 90, 360);
        _googleClientSecret.UseSystemPasswordChar = true;
        _googleClientSecret.PlaceholderText = "Kayitliyse bos birakin";
        var folderLbl = new Label { Text = "Bu kullanicinin Drive klasoru", Location = new Point(480, 56), Size = new Size(240, 20) };
        UiTheme.StyleLabel(folderLbl, muted: true);
        _googleFolders.Location = new Point(480, 82);
        _googleFolders.Width = 280;
        _googleFolders.DropDownStyle = ComboBoxStyle.DropDownList;
        UiTheme.StyleComboBox(_googleFolders);
        var btnGoogleLogin = MakeBtn("Google ile giris", 16, 154, 150);
        btnGoogleLogin.Click += async (_, _) => await GoogleLoginAsync().ConfigureAwait(true);
        var btnGoogleOut = MakeBtn("Cikis", 174, 154, 80);
        btnGoogleOut.Click += async (_, _) => await GoogleDisconnectAsync().ConfigureAwait(true);
        var btnGoogleFolders = MakeBtn("Klasorleri yukle", 262, 154, 140);
        btnGoogleFolders.Click += async (_, _) => await LoadGoogleFoldersAsync().ConfigureAwait(true);
        var btnGoogleAdd = MakeBtn("Drive hedefine ekle", 770, 78, 130);
        btnGoogleAdd.Click += async (_, _) => await AddGoogleDestinationAsync().ConfigureAwait(true);
        google.Controls.Add(_googleStatus);
        google.Controls.Add(userLbl);
        google.Controls.Add(_googleUsers);
        google.Controls.Add(folderLbl);
        google.Controls.Add(_googleFolders);
        google.Controls.Add(btnGoogleLogin);
        google.Controls.Add(btnGoogleOut);
        google.Controls.Add(btnGoogleFolders);
        google.Controls.Add(btnGoogleAdd);

        var mail = UiTheme.CreateGroup("Durum maili (istege bagli)");
        mail.Location = new Point(12, 580);
        mail.Size = new Size(920, 250);

        _mailEnabled.Text = "Yedekleme durumunu mail gonder";
        _mailEnabled.Location = new Point(16, 28);
        _mailEnabled.AutoSize = true;
        UiTheme.StyleCheckBox(_mailEnabled);
        _mailOnSuccess.Text = "Basarili olunca";
        _mailOnSuccess.Location = new Point(260, 28);
        _mailOnSuccess.AutoSize = true;
        _mailOnSuccess.Checked = true;
        UiTheme.StyleCheckBox(_mailOnSuccess);
        _mailOnFailure.Text = "Hata olunca";
        _mailOnFailure.Location = new Point(400, 28);
        _mailOnFailure.AutoSize = true;
        _mailOnFailure.Checked = true;
        UiTheme.StyleCheckBox(_mailOnFailure);

        AddBackupField(mail, "Firma alicilari", _mailTo, 58, 120, 760);
        _mailTo.PlaceholderText = "ornek@firma.com, yedek@firma.com";
        AddBackupField(mail, "Bize (EXFIN)", _mailToExfin, 90, 120, 760);
        _mailToExfin.PlaceholderText = "destek@exfin...  — bize de gonder";
        AddBackupField(mail, "SMTP sunucu", _smtpHost, 122, 120, 280);
        var portLbl = new Label { Text = "Port", Location = new Point(430, 126), Size = new Size(40, 20) };
        UiTheme.StyleLabel(portLbl, muted: true);
        _smtpPort.Location = new Point(474, 122);
        _smtpPort.Width = 70;
        _smtpPort.Minimum = 1;
        _smtpPort.Maximum = 65535;
        _smtpPort.Value = 587;
        UiTheme.StyleNumeric(_smtpPort);
        _smtpTls.Text = "TLS";
        _smtpTls.Location = new Point(560, 122);
        _smtpTls.AutoSize = true;
        _smtpTls.Checked = true;
        UiTheme.StyleCheckBox(_smtpTls);
        mail.Controls.Add(portLbl);
        mail.Controls.Add(_smtpPort);
        mail.Controls.Add(_smtpTls);
        AddBackupField(mail, "SMTP kullanici", _smtpUser, 154, 120, 280);
        AddBackupField(mail, "Gonderen", _smtpFrom, 186, 120, 280);
        _smtpFrom.PlaceholderText = "noreply@firma.com";
        AddBackupField(mail, "SMTP sifre", _smtpPassword, 218, 120, 280);
        _smtpPassword.UseSystemPasswordChar = true;
        _smtpPassword.PlaceholderText = "Kayitli sifre varsa bos birakin";

        _mailHint.Location = new Point(430, 156);
        _mailHint.Size = new Size(460, 80);
        UiTheme.StyleLabel(_mailHint, muted: true);
        _mailHint.Text = "Sablon: sunucu, durum, SQL/masaustu, hedefler ve hata. Sifre loglanmaz.";
        mail.Controls.Add(_mailHint);
        mail.Controls.Add(_mailEnabled);
        mail.Controls.Add(_mailOnSuccess);
        mail.Controls.Add(_mailOnFailure);

        var btnRefresh = MakeBtn("Yenile", 12, 842, 100);
        btnRefresh.Click += async (_, _) => await RefreshBackupAsync().ConfigureAwait(true);
        var btnSave = MakeBtn("Plani kaydet", 120, 842, 120);
        btnSave.Click += async (_, _) => await SaveBackupPlanAsync().ConfigureAwait(true);
        var btnRun = MakeBtn("Simdi yedekle", 248, 842, 130);
        btnRun.Click += async (_, _) => await RunBackupAsync().ConfigureAwait(true);
        var btnMail = MakeBtn("Mail dene", 386, 842, 110);
        btnMail.Click += async (_, _) => await TestBackupMailAsync().ConfigureAwait(true);
        var btnRemove = MakeBtn("Hedefi sil", 504, 842, 110);
        btnRemove.Click += (_, _) => RemoveBackupDestination();
        var gofile = new GroupBox { Text = "GoFile link", Location = new Point(12, 882), Size = new Size(920, 88) };
        UiTheme.StyleGroupBox(gofile);
        AddBackupField(gofile, "API token", _gofileToken, 28, 120, 420);
        _gofileToken.UseSystemPasswordChar = true;
        _gofileToken.PlaceholderText = "Kayitli token varsa bos birakin; yoksa misafir hesap acilir";
        var expireLbl = new Label { Text = "Gun", Location = new Point(560, 32), Size = new Size(36, 20) };
        UiTheme.StyleLabel(expireLbl, muted: true);
        _gofileExpire.Location = new Point(600, 28);
        _gofileExpire.Width = 60;
        _gofileExpire.Minimum = 1;
        _gofileExpire.Maximum = 30;
        _gofileExpire.Value = 7;
        UiTheme.StyleNumeric(_gofileExpire);
        gofile.Controls.Add(expireLbl);
        gofile.Controls.Add(_gofileExpire);
        _gofileHint.Location = new Point(680, 28);
        _gofileHint.Size = new Size(220, 44);
        UiTheme.StyleLabel(_gofileHint, muted: true);
        _gofileHint.Text = "Link sureli ve parolali olusur.";
        gofile.Controls.Add(_gofileHint);

        var filesLbl = new Label { Text = "Yedek dosyalari — panelden de indirilebilir / link alinabilir", Location = new Point(12, 978), Size = new Size(520, 20) };
        UiTheme.StyleLabel(filesLbl);
        _backupFiles.Location = new Point(12, 1002);
        _backupFiles.Size = new Size(920, 140);
        _backupFiles.View = View.Details;
        _backupFiles.FullRowSelect = true;
        _backupFiles.GridLines = true;
        _backupFiles.Columns.Add("Dosya", 220);
        _backupFiles.Columns.Add("Damga", 180);
        _backupFiles.Columns.Add("Kaynak", 140);
        _backupFiles.Columns.Add("Boyut", 90);
        _backupFiles.Columns.Add("Konum", 270);
        var btnDownload = MakeBtn("Secileni indir", 12, 1150, 140);
        btnDownload.Click += async (_, _) => await DownloadBackupFileAsync().ConfigureAwait(true);
        var btnLink = MakeBtn("Link olustur", 160, 1150, 140);
        btnLink.Click += async (_, _) => await CreateBackupLinkAsync().ConfigureAwait(true);

        _backupPoll.Tick += async (_, _) =>
        {
            if (_tabs.SelectedTab?.Text == "Yedekleme")
                await RefreshBackupAsync(silent: true).ConfigureAwait(true);
        };

        page.Controls.Add(hint);
        page.Controls.Add(_backupStatus);
        page.Controls.Add(_backupEnabled);
        page.Controls.Add(_backupSql);
        page.Controls.Add(_backupDesktop);
        page.Controls.Add(dbLbl);
        page.Controls.Add(_backupDatabases);
        page.Controls.Add(schLbl);
        page.Controls.Add(_backupSchedule);
        page.Controls.Add(hourLbl);
        page.Controls.Add(_backupHour);
        page.Controls.Add(keepLbl);
        page.Controls.Add(_backupKeep);
        page.Controls.Add(destLbl);
        page.Controls.Add(_backupDestinations);
        page.Controls.Add(_backupFolder);
        page.Controls.Add(btnBrowse);
        page.Controls.Add(btnDrive);
        page.Controls.Add(btnFolder);
        page.Controls.Add(google);
        page.Controls.Add(mail);
        page.Controls.Add(btnRefresh);
        page.Controls.Add(btnSave);
        page.Controls.Add(btnRun);
        page.Controls.Add(btnMail);
        page.Controls.Add(btnRemove);
        page.Controls.Add(gofile);
        page.Controls.Add(filesLbl);
        page.Controls.Add(_backupFiles);
        page.Controls.Add(btnDownload);
        page.Controls.Add(btnLink);
        return page;
    }

    private static void AddBackupField(Control parent, string label, TextBox box, int y, int labelWidth, int fieldWidth)
    {
        var lbl = new Label { Text = label, Location = new Point(16, y + 4), Size = new Size(labelWidth, 20) };
        UiTheme.StyleLabel(lbl, muted: true);
        box.Location = new Point(16 + labelWidth, y);
        box.Width = fieldWidth;
        UiTheme.StyleTextBox(box);
        parent.Controls.Add(lbl);
        parent.Controls.Add(box);
    }

    private void BrowseBackupFolder()
    {
        using var dlg = new FolderBrowserDialog { Description = "Yedek hedef klasoru" };
        if (!string.IsNullOrWhiteSpace(_backupFolder.Text) && Directory.Exists(_backupFolder.Text))
            dlg.SelectedPath = _backupFolder.Text;
        if (dlg.ShowDialog(this) == DialogResult.OK)
            _backupFolder.Text = dlg.SelectedPath;
    }

    private void AddBackupDestination(string kind)
    {
        var path = _backupFolder.Text.Trim();
        if (path.Length == 0)
        {
            MessageBox.Show("Once klasor yolunu yazin veya secin.", "Yedekleme",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        foreach (ListViewItem existing in _backupDestinations.Items)
        {
            if (existing.Tag is BackupDestRow row
                && string.Equals(row.Path, path, StringComparison.OrdinalIgnoreCase)
                && string.Equals(row.Kind, kind, StringComparison.OrdinalIgnoreCase))
                return;
        }
        var item = new ListViewItem(kind == "gdrive" ? "Drive" : "Klasor");
        item.SubItems.Add(path);
        item.SubItems.Add("Evet");
        item.Tag = new BackupDestRow { Kind = kind, Path = path, FolderId = "", Enabled = true };
        _backupDestinations.Items.Add(item);
        _backupFolder.Clear();
    }

    private void RemoveBackupDestination()
    {
        if (_backupDestinations.SelectedItems.Count == 0) return;
        _backupDestinations.Items.Remove(_backupDestinations.SelectedItems[0]);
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

    private async Task RefreshBackupAsync(bool silent = false)
    {
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/plan")
            .ConfigureAwait(true);
        if (!ok)
        {
            if (!silent)
                _backupStatus.Text = "Durum: " + HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        if (doc is null) return;
        var root = doc.RootElement;
        var running = false;
        if (root.TryGetProperty("state", out var state) && state.ValueKind == JsonValueKind.Object)
        {
            running = state.TryGetProperty("running", out var rn) && rn.ValueKind == JsonValueKind.True;
            var lastOk = state.TryGetProperty("last_ok", out var lo) && lo.ValueKind != JsonValueKind.Null
                ? (lo.ValueKind == JsonValueKind.True ? "basarili" : "basarisiz")
                : "henuz yok";
            var finished = state.TryGetProperty("last_finished_at", out var lf) ? lf.GetString() : "";
            var next = state.TryGetProperty("next_run_at", out var nr) ? nr.GetString() : "";
            var err = state.TryGetProperty("last_error", out var le) ? le.GetString() : "";
            var mailErr = state.TryGetProperty("last_mail_error", out var me) ? me.GetString() : "";
            var backend = state.TryGetProperty("queue_backend", out var qb) ? qb.GetString() : "";
            _backupStatus.Text =
                (running ? "Durum: yedekleme calisiyor" : $"Durum: son sonuc {lastOk}") +
                (string.IsNullOrWhiteSpace(finished) ? "" : $"  ·  bitis {finished}") +
                (string.IsNullOrWhiteSpace(next) ? "" : $"  ·  sonraki {next}") +
                (string.IsNullOrWhiteSpace(backend) ? "" : $"  ·  {backend}") +
                (string.IsNullOrWhiteSpace(err) ? "" : $"\nHata: {err}") +
                (string.IsNullOrWhiteSpace(mailErr) ? "" : $"  ·  mail: {mailErr}");
        }
        var backupPath = root.TryGetProperty("backup_path", out var bp) ? bp.GetString() ?? "" : "";
        if (!string.IsNullOrWhiteSpace(backupPath))
        {
            _backupStatus.Size = new Size(920, 50);
            _backupStatus.Text += (string.IsNullOrWhiteSpace(_backupStatus.Text) ? "" : "\n") +
                "Yedekleme yolu: " + backupPath;
        }
        if (running) _backupPoll.Start();
        else _backupPoll.Stop();
        ApplyGoogleStatus(root);

        if (silent && _backupBound)
        {
            if (!running)
                await LoadBackupFilesAsync().ConfigureAwait(true);
            return;
        }
        _backupBound = true;

        if (root.TryGetProperty("plan", out var plan) && plan.ValueKind == JsonValueKind.Object)
        {
            _backupEnabled.Checked = plan.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True;
            _backupSql.Checked = !plan.TryGetProperty("include_sql", out var sql) || sql.ValueKind != JsonValueKind.False;
            _backupDesktop.Checked = plan.TryGetProperty("include_desktop", out var desk) && desk.ValueKind == JsonValueKind.True;
            _backupSchedule.SelectedIndex = ScheduleIndex(plan.TryGetProperty("schedule", out var sch) ? sch.GetString() : "daily");
            if (plan.TryGetProperty("daily_hour", out var hr) && hr.TryGetInt32(out var hour))
                _backupHour.Value = Math.Clamp(hour, 0, 23);
            if (plan.TryGetProperty("keep_count", out var kc) && kc.TryGetInt32(out var keep))
                _backupKeep.Value = Math.Clamp(keep, 1, 90);
            if (plan.TryGetProperty("gofile_expire_days", out var gd) && gd.TryGetInt32(out var expireDays))
                _gofileExpire.Value = Math.Clamp(expireDays, 1, 30);

            _backupDestinations.Items.Clear();
            if (plan.TryGetProperty("destinations", out var dests) && dests.ValueKind == JsonValueKind.Array)
            {
                foreach (var d in dests.EnumerateArray())
                {
                    var kind = d.TryGetProperty("kind", out var k) ? k.GetString() ?? "folder" : "folder";
                    var path = d.TryGetProperty("path", out var p) ? p.GetString() ?? "" : "";
                    var folderId = d.TryGetProperty("folder_id", out var fid) ? fid.GetString() ?? "" : "";
                    var account = d.TryGetProperty("account", out var acc) ? acc.GetString() ?? "" : "";
                    var enabled = !d.TryGetProperty("enabled", out var e) || e.ValueKind != JsonValueKind.False;
                    if (string.IsNullOrWhiteSpace(path) && string.IsNullOrWhiteSpace(folderId)) continue;
                    if (string.IsNullOrWhiteSpace(path)) path = "Google Drive";
                    var shown = string.IsNullOrWhiteSpace(account) ? path : account + " / " + path;
                    var item = new ListViewItem(kind == "gdrive" ? "Drive" : "Klasor");
                    item.SubItems.Add(shown);
                    item.SubItems.Add(enabled ? "Evet" : "Hayir");
                    item.Tag = new BackupDestRow { Kind = kind, Path = path, FolderId = folderId, Account = account, Enabled = enabled };
                    _backupDestinations.Items.Add(item);
                }
            }

            _mailEnabled.Checked = plan.TryGetProperty("mail_enabled", out var meb) && meb.ValueKind == JsonValueKind.True;
            _mailOnSuccess.Checked = !plan.TryGetProperty("mail_on_success", out var mos) || mos.ValueKind != JsonValueKind.False;
            _mailOnFailure.Checked = !plan.TryGetProperty("mail_on_failure", out var mof) || mof.ValueKind != JsonValueKind.False;
            _mailTo.Text = plan.TryGetProperty("mail_to", out var mt) ? mt.GetString() ?? "" : "";
            _mailToExfin.Text = plan.TryGetProperty("mail_to_exfin", out var mx) ? mx.GetString() ?? "" : "";
            _smtpHost.Text = plan.TryGetProperty("smtp_host", out var sh) ? sh.GetString() ?? "" : "";
            if (plan.TryGetProperty("smtp_port", out var sp) && sp.TryGetInt32(out var port))
                _smtpPort.Value = Math.Clamp(port, 1, 65535);
            _smtpUser.Text = plan.TryGetProperty("smtp_user", out var su) ? su.GetString() ?? "" : "";
            _smtpFrom.Text = plan.TryGetProperty("smtp_from", out var sf) ? sf.GetString() ?? "" : "";
            _smtpTls.Checked = !plan.TryGetProperty("smtp_tls", out var tls) || tls.ValueKind != JsonValueKind.False;
            var passSet = plan.TryGetProperty("smtp_password_set", out var ps) && ps.ValueKind == JsonValueKind.True;
            _mailHint.Text = (passSet ? "SMTP sifresi kayitli. " : "SMTP sifresi yok. ") +
                "Sablon HTML: sunucu, durum, hedefler, hata. Alici: firma ve/veya bize.";
        }

        var selected = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (root.TryGetProperty("plan", out var plan2)
            && plan2.TryGetProperty("databases", out var chosen)
            && chosen.ValueKind == JsonValueKind.Array)
        {
            foreach (var db in chosen.EnumerateArray())
            {
                var name = db.GetString();
                if (!string.IsNullOrWhiteSpace(name)) selected.Add(name);
            }
        }
        _backupDatabases.Items.Clear();
        if (root.TryGetProperty("databases", out var dbs) && dbs.ValueKind == JsonValueKind.Array)
        {
            foreach (var db in dbs.EnumerateArray())
            {
                var name = db.GetString() ?? "";
                if (name.Length == 0) continue;
                var idx = _backupDatabases.Items.Add(name);
                if (selected.Count == 0 || selected.Contains("*") || selected.Contains(name))
                    _backupDatabases.SetItemChecked(idx, true);
            }
        }
        if (root.TryGetProperty("database_error", out var dberr)
            && dberr.ValueKind == JsonValueKind.String
            && !string.IsNullOrWhiteSpace(dberr.GetString())
            && _backupDatabases.Items.Count == 0)
        {
            _backupStatus.Text += "\nSQL listesi: " + dberr.GetString();
        }
        if (root.TryGetProperty("suggested_gdrive_paths", out var drives)
            && drives.ValueKind == JsonValueKind.Array
            && string.IsNullOrWhiteSpace(_backupFolder.Text))
        {
            foreach (var drive in drives.EnumerateArray())
            {
                var path = drive.GetString();
                if (!string.IsNullOrWhiteSpace(path))
                {
                    _backupFolder.Text = path;
                    break;
                }
            }
        }
        await LoadBackupFilesAsync().ConfigureAwait(true);
        if (root.TryGetProperty("rabbitmq", out var rabbit) && rabbit.ValueKind == JsonValueKind.Object)
        {
            var mode = rabbit.TryGetProperty("mode", out var md) ? md.GetString() : "local";
            _backupStatus.Text += mode == "rabbitmq"
                ? "\nIs kuyrugu: RabbitMQ (ExfinApiWorker)"
                : "\nIs kuyrugu: yerel (RabbitMQ worker yoksa API calistirir)";
        }
        FillGoogleUsers(root);
        await RefreshSelectedGoogleAsync().ConfigureAwait(true);
    }

    private void FillGoogleUsers(JsonElement root)
    {
        var current = SelectedGoogleAccount();
        _googleUserBusy = true;
        _googleUsers.Items.Clear();
        if (root.TryGetProperty("windows_users", out var users) && users.ValueKind == JsonValueKind.Array)
        {
            foreach (var user in users.EnumerateArray())
            {
                var name = user.GetString();
                if (!string.IsNullOrWhiteSpace(name))
                    _googleUsers.Items.Add(name);
            }
        }
        if (_googleUsers.Items.Count == 0 && root.TryGetProperty("google", out var google)
            && google.TryGetProperty("accounts", out var accounts) && accounts.ValueKind == JsonValueKind.Array)
        {
            foreach (var acc in accounts.EnumerateArray())
            {
                var name = acc.TryGetProperty("account", out var a) ? a.GetString() : "";
                if (!string.IsNullOrWhiteSpace(name))
                    _googleUsers.Items.Add(name);
            }
        }
        if (!string.IsNullOrWhiteSpace(current))
        {
            var idx = _googleUsers.Items.IndexOf(current);
            if (idx >= 0) _googleUsers.SelectedIndex = idx;
        }
        if (_googleUsers.SelectedIndex < 0 && _googleUsers.Items.Count > 0)
            _googleUsers.SelectedIndex = 0;
        _googleUserBusy = false;
    }

    private string SelectedGoogleAccount() =>
        _googleUsers.SelectedItem?.ToString()?.Trim() ?? "";

    private async Task OnGoogleUserChangedAsync()
    {
        if (_googleUserBusy) return;
        _googleFolders.Items.Clear();
        await RefreshSelectedGoogleAsync().ConfigureAwait(true);
        if (!string.IsNullOrWhiteSpace(SelectedGoogleAccount()))
            await LoadGoogleFoldersAsync(silent: true).ConfigureAwait(true);
    }

    private async Task RefreshSelectedGoogleAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account))
        {
            _googleStatus.Text = "Google: once Windows kullanicisi secin";
            return;
        }
        var poll = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Get, "/api/v1/host/backup/google?account=" + Uri.EscapeDataString(account))
            .ConfigureAwait(true);
        if (!poll.Ok)
        {
            _googleStatus.Text = "Google: " + HostAdminClient.ErrorMessage(poll.Body, poll.Status);
            return;
        }
        using var st = HostAdminClient.Parse(poll.Body);
        if (st is not null) ApplyGoogleStatus(st.RootElement);
    }

    private object BuildBackupPlanPayload()
    {
        var databases = new List<string>();
        foreach (var item in _backupDatabases.CheckedItems)
        {
            var name = item?.ToString();
            if (!string.IsNullOrWhiteSpace(name)) databases.Add(name);
        }
        if (databases.Count == 0 && _backupSql.Checked)
            databases.Add("*");

        var destinations = new List<object>();
        foreach (ListViewItem item in _backupDestinations.Items)
        {
            if (item.Tag is not BackupDestRow row) continue;
            destinations.Add(new { kind = row.Kind, path = row.Path, folder_id = row.FolderId, account = row.Account, enabled = row.Enabled });
        }

        return new
        {
            enabled = _backupEnabled.Checked,
            include_sql = _backupSql.Checked,
            include_desktop = _backupDesktop.Checked,
            databases,
            schedule = ScheduleKey(_backupSchedule.SelectedIndex),
            daily_hour = (int)_backupHour.Value,
            keep_count = (int)_backupKeep.Value,
            destinations,
            mail_enabled = _mailEnabled.Checked,
            mail_on_success = _mailOnSuccess.Checked,
            mail_on_failure = _mailOnFailure.Checked,
            mail_to = _mailTo.Text.Trim(),
            mail_to_exfin = _mailToExfin.Text.Trim(),
            smtp_host = _smtpHost.Text.Trim(),
            smtp_port = (int)_smtpPort.Value,
            smtp_user = _smtpUser.Text.Trim(),
            smtp_from = _smtpFrom.Text.Trim(),
            smtp_tls = _smtpTls.Checked,
            smtp_password = string.IsNullOrWhiteSpace(_smtpPassword.Text) ? null : _smtpPassword.Text,
            gofile_expire_days = (int)_gofileExpire.Value,
        };
    }

    private async Task<bool> SaveBackupPlanAsync()
    {
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Put, "/api/v1/host/backup/plan", BuildBackupPlanPayload())
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Yedekleme",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }
        _smtpPassword.Clear();
        if (!string.IsNullOrWhiteSpace(_gofileToken.Text))
        {
            var (tokenOk, tokenBody, tokenStatus) = await HostAdminClient.SendAsync(
                    _auth, HttpMethod.Put, "/api/v1/host/backup/gofile", new { token = _gofileToken.Text.Trim() })
                .ConfigureAwait(true);
            _gofileToken.Clear();
            if (!tokenOk)
            {
                MessageBox.Show(HostAdminClient.ErrorMessage(tokenBody, tokenStatus), "GoFile",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return false;
            }
        }
        _backupBound = false;
        await RefreshBackupAsync().ConfigureAwait(true);
        _status.Text = "Yedekleme plani kaydedildi.";
        return true;
    }

    private async Task RunBackupAsync()
    {
        if (MessageBox.Show(
                "SQL ve/veya masaustu yedegi simdi alinsin mi?",
                "Yedekleme",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question) != DialogResult.Yes)
            return;
        if (!await SaveBackupPlanAsync().ConfigureAwait(true))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/backup/run", new { confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Yedekleme",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        _backupPoll.Start();
        _backupBound = false;
        await RefreshBackupAsync().ConfigureAwait(true);
    }

    private async Task TestBackupMailAsync()
    {
        if (!await SaveBackupPlanAsync().ConfigureAwait(true))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/backup/mail/test")
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Yedekleme maili",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        MessageBox.Show("Deneme maili gonderildi.", "Yedekleme maili",
            MessageBoxButtons.OK, MessageBoxIcon.Information);
    }

    private void ApplyGoogleStatus(JsonElement root)
    {
        var google = root;
        if (root.TryGetProperty("google", out var nested) && nested.ValueKind == JsonValueKind.Object)
            google = nested;
        else if (!root.TryGetProperty("connected", out _))
            return;
        var connected = google.TryGetProperty("connected", out var c) && c.ValueKind == JsonValueKind.True;
        var email = google.TryGetProperty("email", out var em) ? em.GetString() ?? "" : "";
        var account = google.TryGetProperty("account", out var ac) ? ac.GetString() ?? SelectedGoogleAccount() : SelectedGoogleAccount();
        var clientId = google.TryGetProperty("client_id", out var cid) ? cid.GetString() ?? "" : "";
        if (!string.IsNullOrWhiteSpace(clientId) && string.IsNullOrWhiteSpace(_googleClientId.Text))
            _googleClientId.Text = clientId;
        _googleStatus.Text = connected
            ? $"Google: {account} bagli{(string.IsNullOrWhiteSpace(email) ? "" : "  ·  " + email)}"
            : $"Google: {account} bagli degil — bu kullanici icin Google ile giris yapin";
    }

    private async Task<bool> SaveGoogleClientAsync()
    {
        var clientId = _googleClientId.Text.Trim();
        if (clientId.Length < 8)
        {
            MessageBox.Show(
                "Google Cloud masaustu OAuth Client ID yazin.",
                "Google Drive",
                MessageBoxButtons.OK,
                MessageBoxIcon.Information);
            return false;
        }
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Put,
                "/api/v1/host/backup/google/client",
                new
                {
                    client_id = clientId,
                    client_secret = string.IsNullOrWhiteSpace(_googleClientSecret.Text) ? null : _googleClientSecret.Text,
                })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return false;
        }
        _googleClientSecret.Clear();
        return true;
    }

    private async Task GoogleLoginAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account))
        {
            MessageBox.Show("Once Windows kullanicisini secin.", "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (!await SaveGoogleClientAsync().ConfigureAwait(true))
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/backup/google/start", new { account })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var url = doc?.RootElement.TryGetProperty("auth_url", out var au) == true ? au.GetString() : "";
        if (string.IsNullOrWhiteSpace(url))
        {
            MessageBox.Show("Google giris adresi alinamadi.", "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        Process.Start(new ProcessStartInfo { FileName = url, UseShellExecute = true });
        _googleStatus.Text = $"Google: {account} icin tarayicida giris bekleniyor...";
        for (var i = 0; i < 90; i++)
        {
            await Task.Delay(2000).ConfigureAwait(true);
            var poll = await HostAdminClient.SendAsync(
                    _auth, HttpMethod.Get, "/api/v1/host/backup/google?account=" + Uri.EscapeDataString(account))
                .ConfigureAwait(true);
            if (!poll.Ok) continue;
            using var st = HostAdminClient.Parse(poll.Body);
            if (st is null) continue;
            ApplyGoogleStatus(st.RootElement);
            if (st.RootElement.TryGetProperty("connected", out var conn) && conn.ValueKind == JsonValueKind.True)
            {
                await LoadGoogleFoldersAsync().ConfigureAwait(true);
                return;
            }
        }
        MessageBox.Show("Google girisi zaman asimina ugradi. Tarayicida girisi tamamlayip Yenile'ye basin.",
            "Google Drive", MessageBoxButtons.OK, MessageBoxIcon.Warning);
    }

    private async Task GoogleDisconnectAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/backup/google/disconnect", new { account })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        _googleFolders.Items.Clear();
        _backupBound = false;
        await RefreshBackupAsync().ConfigureAwait(true);
    }

    private async Task LoadGoogleFoldersAsync(bool silent = false)
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Get, "/api/v1/host/backup/google/folders?account=" + Uri.EscapeDataString(account))
            .ConfigureAwait(true);
        if (!ok)
        {
            if (!silent)
                MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Google Drive",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        _googleFolders.Items.Clear();
        if (doc is null
            || !doc.RootElement.TryGetProperty("folders", out var arr)
            || arr.ValueKind != JsonValueKind.Array)
            return;
        foreach (var item in arr.EnumerateArray())
        {
            var id = item.TryGetProperty("id", out var i) ? i.GetString() ?? "" : "";
            var name = item.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "";
            if (id.Length == 0 || name.Length == 0) continue;
            _googleFolders.Items.Add(new GoogleFolderItem { Id = id, Name = name });
        }
        if (_googleFolders.Items.Count > 0)
            _googleFolders.SelectedIndex = 0;
    }

    private async Task AddGoogleDestinationAsync()
    {
        var account = SelectedGoogleAccount();
        if (string.IsNullOrWhiteSpace(account) || _googleFolders.SelectedItem is not GoogleFolderItem folder)
        {
            MessageBox.Show("Once kullaniciyi secip Google ile giris yapin ve Drive klasorunu secin.", "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        foreach (ListViewItem existing in _backupDestinations.Items)
        {
            if (existing.Tag is BackupDestRow row
                && string.Equals(row.FolderId, folder.Id, StringComparison.OrdinalIgnoreCase)
                && string.Equals(row.Account, account, StringComparison.OrdinalIgnoreCase))
                return;
        }
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Post,
                "/api/v1/host/backup/google/folder",
                new { account, name = folder.Name, folder_id = folder.Id, parent_id = "root" })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Google Drive",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        var item = new ListViewItem("Drive");
        item.SubItems.Add(account + " / " + folder.Name);
        item.SubItems.Add("Evet");
        item.Tag = new BackupDestRow
        {
            Kind = "gdrive",
            Path = folder.Name,
            FolderId = folder.Id,
            Account = account,
            Enabled = true,
        };
        _backupDestinations.Items.Add(item);
    }

    private async Task LoadBackupFilesAsync()
    {
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/backup/files")
            .ConfigureAwait(true);
        if (!ok) return;
        using var doc = HostAdminClient.Parse(body);
        _backupFiles.Items.Clear();
        if (doc is null
            || !doc.RootElement.TryGetProperty("files", out var arr)
            || arr.ValueKind != JsonValueKind.Array)
            return;
        foreach (var row in arr.EnumerateArray())
        {
            var name = row.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "";
            var stamp = row.TryGetProperty("stamp", out var s) ? s.GetString() ?? "" : "";
            var source = row.TryGetProperty("source", out var src) ? src.GetString() ?? "" : "";
            var account = row.TryGetProperty("account", out var acc) ? acc.GetString() ?? "" : "";
            var location = row.TryGetProperty("location", out var loc) ? loc.GetString() ?? "" : "";
            var size = row.TryGetProperty("size", out var sz) && sz.TryGetInt64(out var bytes) ? bytes : 0;
            var id = row.TryGetProperty("id", out var i) ? i.GetString() ?? "" : "";
            var item = new ListViewItem(name);
            item.SubItems.Add(stamp);
            item.SubItems.Add(source == "gdrive" ? ("Drive " + account).Trim() : "Klasor");
            item.SubItems.Add(size > 0 ? size.ToString() : "—");
            item.SubItems.Add(location);
            item.Tag = id;
            _backupFiles.Items.Add(item);
        }
    }

    private async Task DownloadBackupFileAsync()
    {
        if (_backupFiles.SelectedItems.Count == 0 || _backupFiles.SelectedItems[0].Tag is not string id || id.Length == 0)
        {
            MessageBox.Show("Once bir yedek dosyasi secin.", "Yedekleme",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        var name = _backupFiles.SelectedItems[0].Text;
        using var dlg = new SaveFileDialog { FileName = name, Filter = "Yedek|*.*|Tum dosyalar|*.*" };
        if (dlg.ShowDialog(this) != DialogResult.OK) return;
        var result = await HostAdminClient.DownloadAsync(
                _auth,
                "/api/v1/host/backup/files/download?id=" + Uri.EscapeDataString(id))
            .ConfigureAwait(true);
        if (!result.Ok)
        {
            MessageBox.Show(result.Error, "Yedekleme", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await File.WriteAllBytesAsync(dlg.FileName, result.Bytes).ConfigureAwait(true);
        _status.Text = name + " indirildi.";
    }

    private async Task CreateBackupLinkAsync()
    {
        if (_backupFiles.SelectedItems.Count == 0 || _backupFiles.SelectedItems[0].Tag is not string id || id.Length == 0)
        {
            MessageBox.Show("Once bir yedek dosyasi secin.", "Yedekleme",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        _status.Text = "GoFile linki hazirlaniyor...";
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/backup/files/link", new { id })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "GoFile",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        using var first = HostAdminClient.Parse(body);
        var running = first?.RootElement.TryGetProperty("running", out var runEl) == true
            && runEl.ValueKind == JsonValueKind.True;
        var url = first?.RootElement.TryGetProperty("url", out var urlEl) == true ? urlEl.GetString() ?? "" : "";
        var password = first?.RootElement.TryGetProperty("password", out var pwEl) == true ? pwEl.GetString() ?? "" : "";
        for (var i = 0; running && i < 180; i++)
        {
            await Task.Delay(2000).ConfigureAwait(true);
            var poll = await HostAdminClient.SendAsync(
                    _auth, HttpMethod.Get, "/api/v1/host/backup/files/link?id=" + Uri.EscapeDataString(id))
                .ConfigureAwait(true);
            if (!poll.Ok)
            {
                MessageBox.Show(HostAdminClient.ErrorMessage(poll.Body, poll.Status), "GoFile",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            using var doc = HostAdminClient.Parse(poll.Body);
            running = doc?.RootElement.TryGetProperty("running", out var r) == true && r.ValueKind == JsonValueKind.True;
            url = doc?.RootElement.TryGetProperty("url", out var u) == true ? u.GetString() ?? "" : "";
            password = doc?.RootElement.TryGetProperty("password", out var p) == true ? p.GetString() ?? "" : "";
        }
        if (string.IsNullOrWhiteSpace(url))
        {
            MessageBox.Show("GoFile linki alinamadi.", "GoFile", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return;
        }
        var text = string.IsNullOrWhiteSpace(password) ? url : url + Environment.NewLine + "Parola: " + password;
        Clipboard.SetText(text);
        _status.Text = "GoFile linki kopyalandi.";
        MessageBox.Show(text, "GoFile link", MessageBoxButtons.OK, MessageBoxIcon.Information);
    }
}
