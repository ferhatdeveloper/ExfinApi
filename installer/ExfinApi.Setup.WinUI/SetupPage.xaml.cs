using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace ExfinApi.Setup;

public sealed partial class SetupPage : Page
{
    private SetupDraft _draft = new();

    public SetupPage()
    {
        InitializeComponent();
        LoadDraft();
    }

    private void LoadDraft()
    {
        _draft = SetupInstaller.Load();
        FirmNameBox.Text = _draft.FirmName;
        FirmCodeBox.Text = _draft.FirmCode;
        LogoUserBox.Text = _draft.LogoUser;
        LogoPassBox.Password = _draft.LogoPass;
        SysUserBox.Text = _draft.SysUser;
        FirmNoBox.Text = _draft.FirmNo;
        PeriodBox.Text = _draft.Period;
        ObjectSwitch.IsOn = _draft.ObjectEnabled;
        ObjectWriteSwitch.IsOn = _draft.ObjectWrite;
        DllBox.Text = _draft.DllPath;
        ExeBox.Text = _draft.ExePath;
        ProgIdBox.Text = _draft.ProgId;
        ApiPortBox.Text = _draft.ApiPort;
        ApiKeyBox.Text = _draft.ApiKey;
        PublicUrlBox.Text = _draft.PublicApiUrl;
        ServiceSwitch.IsOn = _draft.InstallService;
        AuthSwitch.IsOn = _draft.AuthRequired;
        FirewallSwitch.IsOn = _draft.OpenFirewall;
        TunnelSwitch.IsOn = _draft.UseTunnel;
        RedisSwitch.IsOn = _draft.UseRedis;
        RedisBox.Text = _draft.RedisUrl;
        RabbitSwitch.IsOn = _draft.UseRabbit;
        RabbitBox.Text = _draft.RabbitUrl;
        RefreshConnections();
        StatusText.Text = "Kurulum dizini: " + ServiceHelper.InstallDir;
    }

    private void RefreshConnections()
    {
        ConnectionList.Items.Clear();
        foreach (var item in _draft.Connections)
            ConnectionList.Items.Add(item.ListLabel);
    }

    private void ConnectionList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (ConnectionList.SelectedIndex < 0 || ConnectionList.SelectedIndex >= _draft.Connections.Count)
            return;
        var item = _draft.Connections[ConnectionList.SelectedIndex];
        ConnNameBox.Text = item.Name;
        ConnCodeBox.Text = item.TenantCode;
        MssqlHostBox.Text = item.MssqlHost;
        MssqlPortBox.Text = item.MssqlPort.ToString();
        MssqlDbBox.Text = item.MssqlDatabase;
        MssqlUserBox.Text = item.MssqlUser;
        MssqlPassBox.Password = item.MssqlPassword;
    }

    private LocalConnection ReadConnection(LocalConnection? existing)
    {
        var item = existing ?? new LocalConnection();
        item.Name = ConnNameBox.Text.Trim();
        item.TenantCode = FirmRegistry.NormalizeFirmCode(ConnCodeBox.Text);
        item.MssqlHost = MssqlHostBox.Text.Trim();
        item.MssqlPort = int.TryParse(MssqlPortBox.Text.Trim(), out var port) ? port : 1433;
        item.MssqlDatabase = MssqlDbBox.Text.Trim();
        item.MssqlUser = MssqlUserBox.Text.Trim();
        if (!string.IsNullOrEmpty(MssqlPassBox.Password))
            item.MssqlPassword = MssqlPassBox.Password;
        item.MssqlDriver = OdbcSupport.ResolveDriver(item.MssqlDriver);
        item.IsActive = true;
        if (_draft.Connections.Count == 0)
            item.IsDefault = true;
        return item;
    }

    private async void AddConnection_Click(object sender, RoutedEventArgs e)
    {
        var item = ReadConnection(null);
        if (string.IsNullOrWhiteSpace(item.MssqlHost) || string.IsNullOrWhiteSpace(item.MssqlDatabase))
        {
            await SetupDialog.Show("Eksik", "MSSQL host ve database gerekli.");
            return;
        }
        _draft.Connections.Add(item);
        RefreshConnections();
    }

    private async void UpdateConnection_Click(object sender, RoutedEventArgs e)
    {
        if (ConnectionList.SelectedIndex < 0)
        {
            await SetupDialog.Show("Seçim", "Güncellenecek dataset seçin.");
            return;
        }
        ReadConnection(_draft.Connections[ConnectionList.SelectedIndex]);
        RefreshConnections();
    }

    private void RemoveConnection_Click(object sender, RoutedEventArgs e)
    {
        if (ConnectionList.SelectedIndex < 0) return;
        _draft.Connections.RemoveAt(ConnectionList.SelectedIndex);
        RefreshConnections();
    }

    private async void TestConnection_Click(object sender, RoutedEventArgs e)
    {
        var item = ConnectionList.SelectedIndex >= 0
            ? ReadConnection(_draft.Connections[ConnectionList.SelectedIndex])
            : ReadConnection(null);
        var (ok, message) = ServiceHelper.TestMssql(
            item.MssqlHost, item.MssqlPort, item.MssqlDatabase, item.MssqlUser, item.MssqlPassword, item.MssqlDriver);
        StatusText.Text = message;
        await SetupDialog.Show("MSSQL", message);
        _ = ok;
    }

    private async void RegisterDll_Click(object sender, RoutedEventArgs e)
    {
        var (ok, message) = ServiceHelper.RegisterObjectDll(DllBox.Text);
        StatusText.Text = message;
        await SetupDialog.Show("Object", message);
        _ = ok;
    }

    private async void Save_Click(object sender, RoutedEventArgs e)
    {
        Collect();
        var (ok, message) = await SetupInstaller.SaveAsync(_draft, text => StatusText.Text = text);
        StatusText.Text = message;
        await SetupDialog.Show(ok ? "Kurulum tamam" : "Kurulum", message);
        if (ok)
            App.Window?.Navigate("login");
    }

    private async void Refresh_Click(object sender, RoutedEventArgs e)
    {
        var port = int.TryParse(ApiPortBox.Text.Trim(), out var parsed) ? parsed : 8000;
        await DataRefreshHelper.RunInteractiveAsync(text => StatusText.Text = text, port);
    }

    private async void Update_Click(object sender, RoutedEventArgs e)
    {
        await UpdateHelper.RunInteractiveAsync(text => StatusText.Text = text);
    }

    private void Login_Click(object sender, RoutedEventArgs e) => App.Window?.Navigate("login");

    private void Collect()
    {
        _draft.FirmName = FirmNameBox.Text;
        _draft.FirmCode = FirmCodeBox.Text;
        _draft.LogoUser = LogoUserBox.Text;
        if (!string.IsNullOrEmpty(LogoPassBox.Password))
            _draft.LogoPass = LogoPassBox.Password;
        _draft.SysUser = SysUserBox.Text;
        if (!string.IsNullOrEmpty(SysPassBox.Password))
            _draft.SysPass = SysPassBox.Password;
        _draft.FirmNo = FirmNoBox.Text;
        _draft.Period = PeriodBox.Text;
        _draft.ObjectEnabled = ObjectSwitch.IsOn;
        _draft.ObjectWrite = ObjectWriteSwitch.IsOn;
        _draft.DllPath = DllBox.Text;
        _draft.ExePath = ExeBox.Text;
        _draft.ProgId = ProgIdBox.Text;
        _draft.ApiPort = ApiPortBox.Text;
        _draft.ApiKey = ApiKeyBox.Text;
        _draft.InstallService = ServiceSwitch.IsOn;
        _draft.AuthRequired = AuthSwitch.IsOn;
        _draft.OpenFirewall = FirewallSwitch.IsOn;
        _draft.UseTunnel = TunnelSwitch.IsOn;
        _draft.UseRedis = RedisSwitch.IsOn;
        _draft.RedisUrl = RedisBox.Text;
        _draft.UseRabbit = RabbitSwitch.IsOn;
        _draft.RabbitUrl = RabbitBox.Text;
    }
}
