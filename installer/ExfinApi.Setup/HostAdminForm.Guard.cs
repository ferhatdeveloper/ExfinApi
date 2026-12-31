using System.Text.Json;
using System.Windows.Forms;

namespace ExfinApi.Setup;

public sealed partial class HostAdminForm
{
    private readonly CheckBox _guardEnabled = new();
    private readonly CheckBox _guardSkipLocal = new();
    private readonly ListView _guardPending = new();
    private readonly ListView _guardDevices = new();
    private readonly TextBox _guardCode = new();
    private readonly Label _guardState = new();
    private bool _guardSkipSync;

    private TabPage BuildGuardTab()
    {
        var page = new TabPage("RDP koruma");
        UiTheme.StyleTabPage(page);

        var top = new Panel { Dock = DockStyle.Top, Height = 148, Padding = new Padding(12, 8, 12, 4) };
        var hint = UiTheme.CreateSectionHint(
            "Kapaliyken RDP eskisi gibi acilir. Acikken lanly.app baglantisi onay ister. Yerel ve dogrudan baglantilar varsayilan olarak onay istemeden acik kalir; asagidaki kutu kapaninca onlar da onay ister.",
            980);
        hint.Dock = DockStyle.Top;
        hint.Height = 48;

        _guardEnabled.Text = "RDP korumasini ac";
        _guardEnabled.AutoSize = true;
        _guardEnabled.Location = new Point(4, 54);
        _guardEnabled.Click += async (_, _) => await ToggleGuardAsync().ConfigureAwait(true);

        _guardSkipLocal.Text = "Yerel ve dogrudan baglantilar onay istemeden acik kalsin";
        _guardSkipLocal.AutoSize = true;
        _guardSkipLocal.Location = new Point(4, 78);
        _guardSkipLocal.Checked = true;
        _guardSkipLocal.Click += async (_, _) => await ToggleSkipLocalAsync().ConfigureAwait(true);

        _guardState.AutoSize = true;
        _guardState.Location = new Point(180, 56);
        UiTheme.StyleLabel(_guardState, muted: true);
        _guardState.Text = "Durum yuklenmedi";

        var codeLabel = new Label { Text = "Onay kodu", AutoSize = true, Location = new Point(4, 112) };
        UiTheme.StyleLabel(codeLabel);
        _guardCode.Location = new Point(84, 108);
        _guardCode.Width = 90;
        _guardCode.MaxLength = 6;
        UiTheme.StyleTextBox(_guardCode);
        var btnCode = MakeBtn("Kodu onayla", 184, 106, 120);
        btnCode.Click += async (_, _) => await ApproveGuardCodeAsync().ConfigureAwait(true);
        var btnRefresh = MakeBtn("Yenile", 312, 106, 90);
        btnRefresh.Click += async (_, _) => await RefreshGuardAsync().ConfigureAwait(true);

        top.Controls.Add(btnRefresh);
        top.Controls.Add(btnCode);
        top.Controls.Add(_guardCode);
        top.Controls.Add(codeLabel);
        top.Controls.Add(_guardState);
        top.Controls.Add(_guardSkipLocal);
        top.Controls.Add(_guardEnabled);
        top.Controls.Add(hint);

        var split = new SplitContainer
        {
            Dock = DockStyle.Fill,
            Orientation = Orientation.Horizontal,
            SplitterDistance = 220,
        };

        _guardPending.Dock = DockStyle.Fill;
        _guardPending.View = View.Details;
        _guardPending.FullRowSelect = true;
        _guardPending.GridLines = true;
        _guardPending.HideSelection = false;
        _guardPending.Columns.Add("Kod", 70);
        _guardPending.Columns.Add("Kullanici", 140);
        _guardPending.Columns.Add("Cihaz", 160);
        _guardPending.Columns.Add("Adres", 120);
        _guardPending.Columns.Add("Kaynak", 80);
        _guardPending.Columns.Add("QR", 220);

        var pendingBar = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 44, Padding = new Padding(8, 4, 8, 4) };
        var btnApprove = MakeBtn("Onayla", 0, 0, 100);
        btnApprove.Click += async (_, _) => await ApproveSelectedGuardAsync().ConfigureAwait(true);
        var btnDeny = MakeBtn("Reddet", 0, 0, 100);
        btnDeny.Click += async (_, _) => await DenySelectedGuardAsync().ConfigureAwait(true);
        pendingBar.Controls.Add(new Label { Text = "Bekleyen talepler", AutoSize = true, Padding = new Padding(0, 8, 12, 0) });
        pendingBar.Controls.Add(btnApprove);
        pendingBar.Controls.Add(btnDeny);

        var pendingHost = new Panel { Dock = DockStyle.Fill };
        pendingHost.Controls.Add(_guardPending);
        pendingHost.Controls.Add(pendingBar);
        split.Panel1.Controls.Add(pendingHost);

        _guardDevices.Dock = DockStyle.Fill;
        _guardDevices.View = View.Details;
        _guardDevices.FullRowSelect = true;
        _guardDevices.GridLines = true;
        _guardDevices.HideSelection = false;
        _guardDevices.Columns.Add("Cihaz", 200);
        _guardDevices.Columns.Add("Istemci adi", 180);
        _guardDevices.Columns.Add("Platform", 100);
        _guardDevices.Columns.Add("Kimlik", 220);

        var deviceBar = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 44, Padding = new Padding(8, 4, 8, 4) };
        var btnRemove = MakeBtn("Listeden cikar", 0, 0, 130);
        btnRemove.Click += async (_, _) => await RemoveGuardDeviceAsync().ConfigureAwait(true);
        deviceBar.Controls.Add(new Label { Text = "Onayli cihazlar", AutoSize = true, Padding = new Padding(0, 8, 12, 0) });
        deviceBar.Controls.Add(btnRemove);

        var deviceHost = new Panel { Dock = DockStyle.Fill };
        deviceHost.Controls.Add(_guardDevices);
        deviceHost.Controls.Add(deviceBar);
        split.Panel2.Controls.Add(deviceHost);

        page.Controls.Add(split);
        page.Controls.Add(top);
        return page;
    }

    private async Task RefreshGuardAsync()
    {
        if (!await ProbeAsync().ConfigureAwait(true)) return;
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/rdp/guard")
            .ConfigureAwait(true);
        if (!ok)
        {
            _status.Text = HostAdminClient.ErrorMessage(body, status);
            return;
        }
        using var doc = HostAdminClient.Parse(body);
        if (doc is null) return;
        var enabled = doc.RootElement.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True;
        var skipLocal = !(doc.RootElement.TryGetProperty("skip_local_direct", out var skipEl) && skipEl.ValueKind == JsonValueKind.False);
        _guardEnabled.Checked = enabled;
        _guardSkipSync = true;
        _guardSkipLocal.Checked = skipLocal;
        _guardSkipSync = false;
        var pendingCount = doc.RootElement.TryGetProperty("pending_count", out var pc) ? pc.GetInt32() : 0;
        _guardState.Text = enabled
            ? (skipLocal
                ? $"Koruma acik · lanly.app onay ister · {pendingCount} bekleyen talep"
                : $"Koruma acik · tum RDP onay ister · {pendingCount} bekleyen talep")
            : "Koruma kapali · mevcut RDP davranisi";

        _guardPending.Items.Clear();
        if (doc.RootElement.TryGetProperty("pending", out var pending) && pending.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in pending.EnumerateArray())
            {
                var item = new ListViewItem(JsonText(el, "code"));
                item.SubItems.Add(JsonText(el, "username"));
                item.SubItems.Add(FirstText(el, "device_name", "client_name"));
                item.SubItems.Add(JsonText(el, "client_address"));
                item.SubItems.Add(JsonText(el, "source"));
                item.SubItems.Add(JsonText(el, "qr_text"));
                item.Tag = JsonText(el, "id");
                _guardPending.Items.Add(item);
            }
        }

        _guardDevices.Items.Clear();
        if (doc.RootElement.TryGetProperty("devices", out var devices) && devices.ValueKind == JsonValueKind.Array)
        {
            foreach (var el in devices.EnumerateArray())
            {
                var item = new ListViewItem(FirstText(el, "name", "client_name"));
                item.SubItems.Add(JsonText(el, "client_name"));
                item.SubItems.Add(JsonText(el, "platform"));
                item.SubItems.Add(JsonText(el, "id"));
                item.Tag = JsonText(el, "id");
                _guardDevices.Items.Add(item);
            }
        }
        _status.Text = enabled ? "RDP koruma acik" : "RDP koruma kapali";
    }

    private async Task ToggleGuardAsync()
    {
        var enable = _guardEnabled.Checked;
        var text = enable
            ? "RDP korumasi acilsin mi?\nlanly.app baglantilarinda sifre yetmez. Onaysiz cihaz talep olusturur."
            : "RDP korumasi kapatilsin mi?\nSifreyi bilen herkes yeniden baglanabilir.";
        if (MessageBox.Show(text, "RDP koruma", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
        {
            _guardEnabled.Checked = !enable;
            return;
        }
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Post,
                "/api/v1/host/rdp/guard/enable",
                new { enabled = enable, confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            _guardEnabled.Checked = !enable;
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await RefreshGuardAsync().ConfigureAwait(true);
    }

    private async Task ToggleSkipLocalAsync()
    {
        if (_guardSkipSync) return;
        var skip = _guardSkipLocal.Checked;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Post,
                "/api/v1/host/rdp/guard/settings",
                new { skip_local_direct = skip, confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            _guardSkipSync = true;
            _guardSkipLocal.Checked = !skip;
            _guardSkipSync = false;
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await RefreshGuardAsync().ConfigureAwait(true);
    }

    private async Task ApproveSelectedGuardAsync()
    {
        if (_guardPending.SelectedItems.Count == 0 || _guardPending.SelectedItems[0].Tag is not string id)
        {
            MessageBox.Show("Once bekleyen bir talep secin.", "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        await PostGuardApproveAsync($"/api/v1/host/rdp/guard/requests/{id}/approve", new { confirm = true })
            .ConfigureAwait(true);
    }

    private async Task DenySelectedGuardAsync()
    {
        if (_guardPending.SelectedItems.Count == 0 || _guardPending.SelectedItems[0].Tag is not string id)
        {
            MessageBox.Show("Once bekleyen bir talep secin.", "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (MessageBox.Show("Bu baglanti talebi reddedilsin mi?", "RDP koruma",
                MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
            return;
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Post, $"/api/v1/host/rdp/guard/requests/{id}/deny", new { confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await RefreshGuardAsync().ConfigureAwait(true);
    }

    private async Task ApproveGuardCodeAsync()
    {
        var code = _guardCode.Text.Trim();
        if (code.Length != 6)
        {
            MessageBox.Show("6 haneli onay kodunu girin.", "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        await PostGuardApproveAsync("/api/v1/host/rdp/guard/approve-code", new { code, confirm = true })
            .ConfigureAwait(true);
        _guardCode.Clear();
    }

    private async Task PostGuardApproveAsync(string path, object payload)
    {
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Post, path, payload)
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        _status.Text = "Cihaz onaylandi ve beyaz listeye alindi.";
        await RefreshGuardAsync().ConfigureAwait(true);
    }

    private async Task RemoveGuardDeviceAsync()
    {
        if (_guardDevices.SelectedItems.Count == 0 || _guardDevices.SelectedItems[0].Tag is not string id)
        {
            MessageBox.Show("Once bir cihaz secin.", "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (MessageBox.Show("Bu cihaz beyaz listeden cikarilsin mi?\nSonraki baglanti yeniden onay ister.",
                "RDP koruma", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes)
            return;
        var path = $"/api/v1/host/rdp/guard/devices/{Uri.EscapeDataString(id)}?confirm=true";
        var (ok, body, status) = await HostAdminClient.SendAsync(_auth, HttpMethod.Delete, path)
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "RDP koruma",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await RefreshGuardAsync().ConfigureAwait(true);
    }

    private static string JsonText(JsonElement el, string name)
        => el.TryGetProperty(name, out var v) ? v.ToString() : "";

    private static string FirstText(JsonElement el, string a, string b)
    {
        var first = JsonText(el, a);
        return string.IsNullOrWhiteSpace(first) ? JsonText(el, b) : first;
    }
}
