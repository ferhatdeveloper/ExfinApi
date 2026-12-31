using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace ExfinApi.Setup;

public sealed partial class LoginPage : Page
{
    private LogoIdentifyResult? _identify;
    private string _pendingUser = "";
    private string _pendingPass = "";
    private string _hubBaseUrl = "";

    public LoginPage()
    {
        InitializeComponent();
        var profile = FirmRegistry.LoadProfile();
        HintText.Text = profile is null
            ? "Önce kurulumu tamamlayın."
            : $"{profile.FirmName} ({profile.FirmCode})";
        var port = HostAdminClient.ReadApiPort();
        PortBox.Text = port.ToString();
    }

    private async void Primary_Click(object sender, RoutedEventArgs e)
    {
        if (FirmPanel.Visibility == Visibility.Visible)
            await SelectFirmAsync();
        else
            await IdentifyAsync();
    }

    private void Back_Click(object sender, RoutedEventArgs e)
    {
        FirmPanel.Visibility = Visibility.Collapsed;
        CredentialPanel.Visibility = Visibility.Visible;
        BackButton.Visibility = Visibility.Collapsed;
        PrimaryButton.Content = "Devam";
        FirmList.Items.Clear();
        _identify = null;
    }

    private void Setup_Click(object sender, RoutedEventArgs e) => App.Window?.Navigate("setup");

    private void Host_Click(object sender, RoutedEventArgs e) => App.Window?.Navigate("host");

    private async void Refresh_Click(object sender, RoutedEventArgs e)
    {
        var port = int.TryParse(PortBox.Text.Trim(), out var parsed) ? parsed : 8000;
        await DataRefreshHelper.RunInteractiveAsync(text => StatusText.Text = text, port);
    }

    private async void Update_Click(object sender, RoutedEventArgs e)
    {
        await UpdateHelper.RunInteractiveAsync(text => StatusText.Text = text);
    }

    private async Task IdentifyAsync()
    {
        var user = string.IsNullOrWhiteSpace(UserBox.Text) ? DefaultLoginCredentials.LogoUsername : UserBox.Text.Trim();
        var pass = string.IsNullOrEmpty(PassBox.Password) ? DefaultLoginCredentials.LogoPassword : PassBox.Password;
        if (string.IsNullOrEmpty(user) || string.IsNullOrEmpty(pass))
        {
            await SetupDialog.Show("Eksik", "ERP kullanıcı ve şifre gerekli.");
            return;
        }

        var port = int.TryParse(PortBox.Text.Trim(), out var parsed) ? parsed : 8000;
        StatusText.Text = "API kontrol ediliyor...";
        var ok = false;
        var health = "";
        foreach (var candidate in HubCandidates(port))
        {
            (ok, health) = await ApiClient.HealthAtAsync(candidate);
            if (!ok) continue;
            _hubBaseUrl = candidate;
            break;
        }
        if (!ok)
        {
            StatusText.Text = health;
            await SetupDialog.Show("API yok", health);
            return;
        }

        StatusText.Text = "Kimlik doğrulanıyor...";
        var result = await ApiClient.LogoIdentifyAsync(_hubBaseUrl, user, pass);
        if (!result.Success || result.Firms.Count == 0)
        {
            StatusText.Text = result.Error ?? "Giriş başarısız";
            await SetupDialog.Show("Giriş", result.Error ?? "Giriş başarısız");
            return;
        }

        _pendingUser = user;
        _pendingPass = pass;
        _identify = result;
        FirmList.Items.Clear();
        var selected = 0;
        for (var i = 0; i < result.Firms.Count; i++)
        {
            FirmList.Items.Add(result.Firms[i]);
            if (result.Firms[i].IsDefault) selected = i;
        }
        if (FirmList.Items.Count > 0)
            FirmList.SelectedIndex = selected;

        if (result.Firms.Count == 1)
        {
            await SelectFirmAsync();
            return;
        }

        CredentialPanel.Visibility = Visibility.Collapsed;
        FirmPanel.Visibility = Visibility.Visible;
        BackButton.Visibility = Visibility.Visible;
        PrimaryButton.Content = "Bağlan";
        StatusText.Text = "Firma seçip Bağlan'a tıklayın.";
    }

    private async Task SelectFirmAsync()
    {
        if (FirmList.SelectedItem is not FirmChoice firm)
        {
            await SetupDialog.Show("Seçim", "Bir firma seçin.");
            return;
        }

        var port = int.TryParse(PortBox.Text.Trim(), out var parsed) ? parsed : 8000;
        var target = ApiClient.NormalizeBaseUrl(firm.ApiBaseUrl, port);
        StatusText.Text = "Bağlanıyor...";
        var (ok, health) = await ApiClient.HealthAtAsync(target);
        if (!ok)
        {
            StatusText.Text = health;
            await SetupDialog.Show("API yok", health);
            return;
        }

        var login = await ApiClient.LogoLoginAtAsync(target, firm.FirmCode, _pendingUser, _pendingPass, firm.FirmNo, firm.Period);
        if (!login.Success || string.IsNullOrWhiteSpace(login.AccessToken))
        {
            StatusText.Text = login.Error ?? "Bağlantı başarısız";
            await SetupDialog.Show("Giriş", login.Error ?? "Bağlantı başarısız");
            return;
        }

        FirmRegistry.SaveSession(new UserSession
        {
            AccessToken = login.AccessToken!,
            FirmCode = login.FirmCode ?? firm.FirmCode,
            Username = login.Username ?? _pendingUser,
            DisplayName = login.DisplayName ?? _pendingUser,
            ApiBaseUrl = login.ApiBaseUrl ?? target,
            LoggedInAt = DateTimeOffset.UtcNow,
        });
        StatusText.Text = "Oturum açıldı.";
        await SetupDialog.Show("Oturum", $"Giriş tamam.\nFirma: {login.FirmName ?? login.FirmCode}");
        App.Window?.Navigate("host");
    }

    private static List<string> HubCandidates(int port)
    {
        var list = new List<string> { ApiClient.LocalBaseUrl(port) };
        var profileUrl = FirmRegistry.LoadProfile()?.ExfinApiUrl?.Trim().TrimEnd('/');
        if (!string.IsNullOrWhiteSpace(profileUrl) && !list.Contains(profileUrl, StringComparer.OrdinalIgnoreCase))
            list.Add(profileUrl);
        var envUrl = HostAdminClient.ReadEnvValue("PUBLIC_API_URL") ?? HostAdminClient.ReadEnvValue("EXFIN_PUBLIC_API_URL");
        envUrl = envUrl?.Trim().TrimEnd('/');
        if (!string.IsNullOrWhiteSpace(envUrl) && !list.Contains(envUrl, StringComparer.OrdinalIgnoreCase))
            list.Add(envUrl!);
        return list;
    }
}
