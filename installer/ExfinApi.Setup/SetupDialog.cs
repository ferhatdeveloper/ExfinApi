namespace ExfinApi.Setup;

/// <summary>WinForms ve WinUI ortak diyalog köprüsü. Şifre yazılmaz.</summary>
public static class SetupDialog
{
    public static Func<string, string, Task>? ShowAsync { get; set; }
    public static Func<string, string, Task<bool>>? ConfirmAsync { get; set; }
    public static Action? ExitApp { get; set; }

    public static Task Show(string title, string text)
    {
        if (ShowAsync is null) return Task.CompletedTask;
        return ShowAsync(title, text);
    }

    public static Task<bool> Confirm(string title, string text)
    {
        if (ConfirmAsync is null) return Task.FromResult(false);
        return ConfirmAsync(title, text);
    }
}
