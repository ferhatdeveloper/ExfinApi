using System.Text.Json;
using System.Windows.Forms;

namespace ExfinApi.Setup;

public sealed partial class HostAdminForm
{
    private readonly Label _addonStatus = new();
    private readonly ListView _desktopApps = new();
    private readonly ListView _publishedApps = new();
    private readonly TextBox _addonFilter = new();
    private readonly TextBox _addonName = new();
    private readonly TextBox _addonPath = new();
    private readonly TextBox _addonAlias = new();
    private List<AddonCandidate> _desktopRows = new();
    private List<PublishedAddon> _publishedRows = new();

    private sealed class AddonCandidate
    {
        public string Name { get; set; } = "";
        public string Path { get; set; } = "";
    }

    private sealed class PublishedAddon
    {
        public string Alias { get; set; } = "";
        public string Name { get; set; } = "";
    }

    private TabPage BuildAddonsTab()
    {
        var page = new TabPage("Eklentiler");
        UiTheme.StyleTabPage(page);

        var hint = UiTheme.CreateSectionHint(
            "Windows App islemleri bu PC uzerindeki WinForm'da yapilir.\n" +
            "Masaustu kisayolu secilince tam program yolu eslestirilir. Yayinlanan uygulamalar SERVIQ Apps izgarasinda ikon olarak gorunur.",
            920);
        hint.Location = new Point(12, 8);
        hint.Size = new Size(920, 40);

        _addonStatus.Location = new Point(12, 50);
        _addonStatus.Size = new Size(920, 22);
        UiTheme.StyleLabel(_addonStatus, muted: true);
        _addonStatus.Text = "Durum: —";

        var desktopLbl = new Label { Text = "PC masaustu eslestirmesi", Location = new Point(12, 78), Size = new Size(280, 20) };
        UiTheme.StyleLabel(desktopLbl);
        _addonFilter.Location = new Point(300, 74);
        _addonFilter.Width = 280;
        UiTheme.StyleTextBox(_addonFilter);
        _addonFilter.PlaceholderText = "Uygulama veya yol ara";
        _addonFilter.TextChanged += (_, _) => BindDesktopApps();

        _desktopApps.Location = new Point(12, 102);
        _desktopApps.Size = new Size(920, 168);
        _desktopApps.View = View.Details;
        _desktopApps.FullRowSelect = true;
        _desktopApps.GridLines = true;
        _desktopApps.HideSelection = false;
        _desktopApps.Columns.Add("Uygulama", 280);
        _desktopApps.Columns.Add("PC program yolu", 620);
        _desktopApps.SelectedIndexChanged += (_, _) => PickDesktopApp();

        var nameLbl = new Label { Text = "Gorunen ad", Location = new Point(12, 280), Size = new Size(90, 22) };
        UiTheme.StyleLabel(nameLbl, muted: true);
        _addonName.Location = new Point(108, 276);
        _addonName.Width = 240;
        UiTheme.StyleTextBox(_addonName);

        var aliasLbl = new Label { Text = "Takma ad", Location = new Point(360, 280), Size = new Size(70, 22) };
        UiTheme.StyleLabel(aliasLbl, muted: true);
        _addonAlias.Location = new Point(434, 276);
        _addonAlias.Width = 180;
        UiTheme.StyleTextBox(_addonAlias);

        var pathLbl = new Label { Text = "PC yolu", Location = new Point(12, 312), Size = new Size(90, 22) };
        UiTheme.StyleLabel(pathLbl, muted: true);
        _addonPath.Location = new Point(108, 308);
        _addonPath.Width = 506;
        UiTheme.StyleTextBox(_addonPath);

        var btnRefresh = MakeBtn("Yenile", 630, 276, 90);
        btnRefresh.Click += async (_, _) => await RefreshAddonsAsync().ConfigureAwait(true);
        var btnPublish = MakeBtn("Windows App ekle", 728, 276, 140);
        btnPublish.Click += async (_, _) => await PublishAddonAsync().ConfigureAwait(true);
        var btnRemove = MakeBtn("Kaldir", 728, 308, 140);
        btnRemove.Click += async (_, _) => await UnpublishAddonAsync().ConfigureAwait(true);

        var publishedLbl = new Label { Text = "Yayinlanan Windows App uygulamalari", Location = new Point(12, 344), Size = new Size(360, 20) };
        UiTheme.StyleLabel(publishedLbl);

        _publishedApps.Location = new Point(12, 368);
        _publishedApps.Size = new Size(920, 120);
        _publishedApps.View = View.Details;
        _publishedApps.FullRowSelect = true;
        _publishedApps.GridLines = true;
        _publishedApps.HideSelection = false;
        _publishedApps.Columns.Add("Uygulama", 420);
        _publishedApps.Columns.Add("Takma ad", 240);

        page.Controls.Add(hint);
        page.Controls.Add(_addonStatus);
        page.Controls.Add(desktopLbl);
        page.Controls.Add(_addonFilter);
        page.Controls.Add(_desktopApps);
        page.Controls.Add(nameLbl);
        page.Controls.Add(_addonName);
        page.Controls.Add(aliasLbl);
        page.Controls.Add(_addonAlias);
        page.Controls.Add(pathLbl);
        page.Controls.Add(_addonPath);
        page.Controls.Add(btnRefresh);
        page.Controls.Add(btnPublish);
        page.Controls.Add(btnRemove);
        page.Controls.Add(publishedLbl);
        page.Controls.Add(_publishedApps);
        return page;
    }

    private async Task RefreshAddonsAsync()
    {
        if (!await ProbeAsync().ConfigureAwait(true)) return;
        _status.Text = "Windows App eklentileri aliniyor...";

        var rdp = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/rdp").ConfigureAwait(true);
        var published = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/remoteapp").ConfigureAwait(true);
        var candidates = await HostAdminClient.SendAsync(_auth, HttpMethod.Get, "/api/v1/host/remoteapp/candidates")
            .ConfigureAwait(true);

        if (!published.Ok)
        {
            _status.Text = HostAdminClient.ErrorMessage(published.Body, published.Status);
            return;
        }
        if (!candidates.Ok)
        {
            _status.Text = HostAdminClient.ErrorMessage(candidates.Body, candidates.Status);
            return;
        }

        var rdpText = "RDP: —";
        if (rdp.Ok)
        {
            using var rdpDoc = HostAdminClient.Parse(rdp.Body);
            if (rdpDoc is not null)
            {
                var enabled = rdpDoc.RootElement.TryGetProperty("enabled", out var en) && en.ValueKind == JsonValueKind.True;
                rdpText = enabled ? "RDP: acik" : "RDP: kapali";
            }
        }

        _publishedRows = new List<PublishedAddon>();
        using (var doc = HostAdminClient.Parse(published.Body))
        {
            if (doc is not null
                && doc.RootElement.TryGetProperty("apps", out var arr)
                && arr.ValueKind == JsonValueKind.Array)
            {
                var enforced = doc.RootElement.TryGetProperty("allow_list_enforced", out var al)
                    && al.ValueKind == JsonValueKind.True;
                _addonStatus.Text = $"{rdpText}  ·  Allow list: {(enforced ? "acik" : "kapali")}";
                foreach (var el in arr.EnumerateArray())
                {
                    _publishedRows.Add(new PublishedAddon
                    {
                        Alias = el.TryGetProperty("alias", out var a) ? a.GetString() ?? "" : "",
                        Name = el.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "",
                    });
                }
            }
        }

        _desktopRows = new List<AddonCandidate>();
        using (var doc = HostAdminClient.Parse(candidates.Body))
        {
            JsonElement rows = default;
            var hasRows = doc is not null
                && (doc.RootElement.TryGetProperty("programs", out rows)
                    || doc.RootElement.TryGetProperty("apps", out rows));
            if (hasRows && rows.ValueKind == JsonValueKind.Array)
            {
                foreach (var el in rows.EnumerateArray())
                {
                    var source = el.TryGetProperty("source", out var s) ? s.GetString() ?? "" : "";
                    if (!string.Equals(source, "desktop", StringComparison.OrdinalIgnoreCase))
                        continue;
                    var path = "";
                    if (el.TryGetProperty("launch_path", out var lp)) path = lp.GetString() ?? "";
                    if (string.IsNullOrWhiteSpace(path) && el.TryGetProperty("path", out var p))
                        path = p.GetString() ?? "";
                    _desktopRows.Add(new AddonCandidate
                    {
                        Name = el.TryGetProperty("name", out var n) ? n.GetString() ?? "" : "",
                        Path = path,
                    });
                }
            }
        }

        BindDesktopApps();
        BindPublishedApps();
        _status.Text = $"{_desktopRows.Count} masaustu eslesmesi · {_publishedRows.Count} Windows App";
    }

    private void BindDesktopApps()
    {
        var q = (_addonFilter.Text ?? "").Trim();
        _desktopApps.Items.Clear();
        foreach (var row in _desktopRows)
        {
            if (q.Length > 0
                && row.Name.IndexOf(q, StringComparison.OrdinalIgnoreCase) < 0
                && row.Path.IndexOf(q, StringComparison.OrdinalIgnoreCase) < 0)
                continue;
            var item = new ListViewItem(row.Name);
            item.SubItems.Add(row.Path);
            item.Tag = row;
            _desktopApps.Items.Add(item);
        }
    }

    private void BindPublishedApps()
    {
        _publishedApps.Items.Clear();
        foreach (var row in _publishedRows)
        {
            var item = new ListViewItem(string.IsNullOrWhiteSpace(row.Name) ? row.Alias : row.Name);
            item.SubItems.Add(row.Alias);
            item.Tag = row;
            _publishedApps.Items.Add(item);
        }
    }

    private void PickDesktopApp()
    {
        if (_desktopApps.SelectedItems.Count == 0 || _desktopApps.SelectedItems[0].Tag is not AddonCandidate row)
            return;
        _addonName.Text = row.Name;
        _addonPath.Text = row.Path;
        if (string.IsNullOrWhiteSpace(_addonAlias.Text))
        {
            var alias = new string(row.Name.Where(ch => char.IsLetterOrDigit(ch) || ch is '.' or '_' or '-').ToArray());
            _addonAlias.Text = alias;
        }
    }

    private async Task PublishAddonAsync()
    {
        var name = _addonName.Text.Trim();
        var path = _addonPath.Text.Trim();
        if (name.Length == 0 || path.Length == 0)
        {
            MessageBox.Show(
                "Masaustu eslestirmesi icin PC program yolu gerekli.",
                "Eklentiler",
                MessageBoxButtons.OK,
                MessageBoxIcon.Information);
            return;
        }
        if (MessageBox.Show(
                $"{name} Windows App olarak eklensin mi?",
                "Eklentiler",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question) != DialogResult.Yes)
            return;

        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth,
                HttpMethod.Post,
                "/api/v1/host/remoteapp",
                new { name, path, alias = _addonAlias.Text.Trim(), confirm = true })
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Eklentiler",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        _addonName.Clear();
        _addonPath.Clear();
        _addonAlias.Clear();
        await RefreshAddonsAsync().ConfigureAwait(true);
    }

    private async Task UnpublishAddonAsync()
    {
        if (_publishedApps.SelectedItems.Count == 0 || _publishedApps.SelectedItems[0].Tag is not PublishedAddon row)
        {
            MessageBox.Show("Once yayinlanan bir uygulama secin.", "Eklentiler",
                MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }
        if (MessageBox.Show(
                $"{row.Name} Windows App listesinden kaldirilsin mi?",
                "Eklentiler",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning) != DialogResult.Yes)
            return;

        var encoded = Uri.EscapeDataString(row.Alias);
        var (ok, body, status) = await HostAdminClient.SendAsync(
                _auth, HttpMethod.Delete, $"/api/v1/host/remoteapp/{encoded}?confirm=true")
            .ConfigureAwait(true);
        if (!ok)
        {
            MessageBox.Show(HostAdminClient.ErrorMessage(body, status), "Eklentiler",
                MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        await RefreshAddonsAsync().ConfigureAwait(true);
    }
}
