using System.Text.Json;

namespace ExfinApi.Setup;

public sealed partial class HostAdminForm
{
    private readonly Label _licenseInfo = new();
    private readonly Label _licenseResult = new();
    private readonly System.Windows.Forms.Timer _licensePoll = new() { Interval = 2000 };
    private bool _licenseBound;
    private bool _licenseAskedRestart;

    private TabPage BuildLicenseTab()
    {
        var page = new TabPage("Lisans");
        UiTheme.StyleTabPage(page);
        var hint = UiTheme.CreateSectionHint(
            "Uygulama emri ile SYS lisans yenileme. Object DLL/EXE klasoru ve SYS yonetici hesabi kullanilir.\n" +
            "Islem bitince sonuc burada gorunur. Basarili yenilemeden sonra servis yeniden baslatma sorulur.",
            900);
        hint.Location = new Point(12, 8);
        hint.Size = new Size(920, 44);

        _licenseInfo.Location = new Point(12, 60);
        _licenseInfo.Size = new Size(920, 120);
        UiTheme.StyleLabel(_licenseInfo);

        _licenseResult.Location = new Point(12, 188);
        _licenseResult.Size = new Size(920, 80);
        UiTheme.StyleLabel(_licenseResult, muted: true);

        var btnRefresh = MakeBtn("Yenile", 12, 280, 100);
        btnRefresh.Click += async (_, _) => await RefreshLicenseAsync().ConfigureAwait(true);
        var btnRenew = MakeBtn("Lisans yenile", 120, 280, 140);
        btnRenew.Click += async (_, _) => await StartLicenseRenewAsync().ConfigureAwait(true);

        page.Controls.Add(hint);
        page.Controls.Add(_licenseInfo);
        page.Controls.Add(_licenseResult);
        page.Controls.Add(btnRefresh);
        page.Controls.Add(btnRenew);
        return page;
    }

    private async Task RefreshLicenseAsync()
    {
        if (!await ProbeAsync().ConfigureAwait(true)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Get, "/api/v1/host/logo-license")
            .ConfigureAwait(true);
        if (!ok)
        {
            _status.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        ApplyLicensePayload(body);
        _status.Text = "Lisans durumu alindi.";
    }

    private async Task StartLicenseRenewAsync()
    {
        if (!await ProbeAsync().ConfigureAwait(true)) return;
        if (MessageBox.Show(
                "Logo SYS lisans yenileme baslatilsin mi?\nSunucuda acik bir Windows oturumu olmali.",
                "Lisans yenileme",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question) != DialogResult.Yes)
            return;

        _licenseAskedRestart = false;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, "/api/v1/host/logo-license/renew", new { confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Lisans yenileme",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        ApplyLicensePayload(body);
        EnsureLicensePoll();
        _status.Text = "Lisans yenileme calisiyor...";
    }

    private void EnsureLicensePoll()
    {
        if (_licenseBound) return;
        _licenseBound = true;
        _licensePoll.Tick += async (_, _) =>
        {
            try
            {
                var (ok, body, _) = await HostAdminClient.SendAsync(
                        _auth, HttpMethod.Get, "/api/v1/host/logo-license")
                    .ConfigureAwait(true);
                if (ok) ApplyLicensePayload(body);
            }
            catch
            {
                // poll sessiz
            }
        };
        _licensePoll.Start();
    }

    private void ApplyLicensePayload(string body)
    {
        using var doc = HostAdminClient.Parse(body);
        if (doc is null) return;
        var root = doc.RootElement;
        var sys = root.TryGetProperty("sys_exe", out var s) ? s.GetString() : "";
        var dir = root.TryGetProperty("logo_dir", out var d) ? d.GetString() : "";
        var ready = root.TryGetProperty("ready", out var r) && r.ValueKind == JsonValueKind.True;
        var user = "";
        var hasPass = false;
        if (root.TryGetProperty("credentials", out var cred) && cred.ValueKind == JsonValueKind.Object)
        {
            user = cred.TryGetProperty("username", out var u) ? u.GetString() ?? "" : "";
            hasPass = cred.TryGetProperty("has_password", out var hp) && hp.ValueKind == JsonValueKind.True;
        }
        var session = "yok";
        if (root.TryGetProperty("interactive_session", out var sess) && sess.ValueKind == JsonValueKind.Object)
        {
            var su = sess.TryGetProperty("username", out var un) ? un.GetString() : "";
            var sid = sess.TryGetProperty("session_id", out var id) ? id.ToString() : "";
            session = $"{su} (oturum {sid})";
        }

        var jobStatus = "";
        var jobMsg = "";
        var running = false;
        var askRestart = false;
        if (root.TryGetProperty("job", out var job) && job.ValueKind == JsonValueKind.Object)
        {
            jobStatus = job.TryGetProperty("status", out var st) ? st.GetString() ?? "" : "";
            jobMsg = job.TryGetProperty("message", out var m) ? m.GetString() ?? "" : "";
            running = job.TryGetProperty("running", out var run) && run.ValueKind == JsonValueKind.True;
            askRestart = job.TryGetProperty("ask_restart_services", out var ask) && ask.ValueKind == JsonValueKind.True;
            var detail = job.TryGetProperty("detail", out var det) ? det.GetString() : "";
            _licenseResult.Text = string.IsNullOrWhiteSpace(jobMsg)
                ? "Sonuc: henuz is yok."
                : $"Sonuc: {jobStatus} — {jobMsg}" + (string.IsNullOrWhiteSpace(detail) ? "" : "\n" + detail);
        }

        _licenseInfo.Text =
            $"Hazir: {(ready ? "evet" : "hayir")}\n" +
            $"Logo dizin: {(string.IsNullOrWhiteSpace(dir) ? "—" : dir)}\n" +
            $"SYS: {(string.IsNullOrWhiteSpace(sys) ? "—" : sys)}\n" +
            $"SYS kullanici: {(string.IsNullOrWhiteSpace(user) ? "—" : user)}  ·  sifre: {(hasPass ? "kayitli" : "yok")}\n" +
            $"Masaustu oturumu: {session}";

        if (running)
        {
            EnsureLicensePoll();
            return;
        }

        _licensePoll.Stop();
        if (askRestart && !_licenseAskedRestart)
        {
            _licenseAskedRestart = true;
            BeginInvoke(async () => await AskRestartLicenseServicesAsync().ConfigureAwait(true));
        }
    }

    private async Task AskRestartLicenseServicesAsync()
    {
        var answer = MessageBox.Show(
            "Lisans yenileme tamamlandi.\nLogo lisans / urun servisleri yeniden baslatilsin mi?",
            "Servis yeniden baslatma",
            MessageBoxButtons.YesNo,
            MessageBoxIcon.Question);
        if (answer != DialogResult.Yes)
        {
            _status.Text = "Lisans yenilendi; servis yeniden baslatilmadi.";
            return;
        }
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Post,
                "/api/v1/host/logo-license/restart-services",
                new { confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Servis",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        var msg = doc?.RootElement.TryGetProperty("message", out var m) == true
            ? m.GetString()
            : "Servisler yeniden baslatildi.";
        MessageBox.Show(msg ?? "Servisler yeniden baslatildi.", "Servis",
            MessageBoxButtons.OK, MessageBoxIcon.Information);
        await RefreshLicenseAsync().ConfigureAwait(true);
    }
}
