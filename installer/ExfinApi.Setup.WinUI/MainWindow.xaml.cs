using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;

namespace ExfinApi.Setup;

public sealed partial class MainWindow : Window
{
    public MainWindow()
    {
        InitializeComponent();
        Title = "EXFIN API";
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1180, 780));

        SetupDialog.ShowAsync = ShowAsync;
        SetupDialog.ConfirmAsync = ConfirmAsync;
        SetupDialog.ExitApp = Close;

        var odbc = OdbcSupport.EnsureDriverInstalled();
        if (!odbc.Ok)
        {
            var warned = false;
            Activated += async (_, _) =>
            {
                if (warned || Content?.XamlRoot is null) return;
                warned = true;
                await ShowAsync("ODBC sürücüsü", odbc.Message);
            };
        }

        var forceSetup = Environment.GetCommandLineArgs().Any(arg =>
            string.Equals(arg, "--setup", StringComparison.OrdinalIgnoreCase)
            || string.Equals(arg, "/setup", StringComparison.OrdinalIgnoreCase));

        if (!forceSetup && FirmRegistry.IsSetupCompleted())
            Navigate("login");
        else
            Navigate("setup");
    }

    public void Navigate(string tag)
    {
        foreach (var item in Nav.MenuItems.OfType<NavigationViewItem>())
        {
            if (string.Equals(item.Tag as string, tag, StringComparison.OrdinalIgnoreCase))
            {
                Nav.SelectedItem = item;
                break;
            }
        }
        ShowPage(tag);
    }

    private void Nav_SelectionChanged(NavigationView sender, NavigationViewSelectionChangedEventArgs args)
    {
        if (args.SelectedItem is NavigationViewItem item && item.Tag is string tag)
            ShowPage(tag);
    }

    private void ShowPage(string tag)
    {
        var page = tag switch
        {
            "setup" => typeof(SetupPage),
            "host" => typeof(HostPage),
            _ => typeof(LoginPage),
        };
        if (ContentFrame.CurrentSourcePageType != page)
            ContentFrame.Navigate(page);
    }

    private async Task ShowAsync(string title, string text)
    {
        var dialog = new ContentDialog
        {
            Title = title,
            Content = text,
            CloseButtonText = "Tamam",
            XamlRoot = Content.XamlRoot,
        };
        await dialog.ShowAsync();
    }

    private async Task<bool> ConfirmAsync(string title, string text)
    {
        var dialog = new ContentDialog
        {
            Title = title,
            Content = text,
            PrimaryButtonText = "Evet",
            CloseButtonText = "Hayır",
            DefaultButton = ContentDialogButton.Primary,
            XamlRoot = Content.XamlRoot,
        };
        return await dialog.ShowAsync() == ContentDialogResult.Primary;
    }
}
