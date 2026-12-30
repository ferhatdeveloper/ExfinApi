using System.Text;
using System.Text.Json;

namespace ExfinApi.Setup;

/// <summary>
/// Host API_KEY: .env yanında data/host_api_key.json.
/// Anahtar loglanmaz.
/// </summary>
public static class HostApiKeyStore
{
    public static string FilePath =>
        Path.Combine(ServiceHelper.InstallDir, "data", "host_api_key.json");

    public static string? Load()
    {
        try
        {
            if (!File.Exists(FilePath)) return null;
            using var doc = JsonDocument.Parse(File.ReadAllText(FilePath, Encoding.UTF8));
            if (doc.RootElement.TryGetProperty("api_key", out var key))
            {
                var value = key.GetString()?.Trim();
                return string.IsNullOrWhiteSpace(value) ? null : value;
            }
        }
        catch
        {
            // Bozuk dosya yok sayılır; .env esas kaynaktır.
        }
        return null;
    }

    public static void Save(string apiKey)
    {
        var value = (apiKey ?? "").Trim();
        if (value.Length == 0) return;
        var dir = Path.GetDirectoryName(FilePath);
        if (!string.IsNullOrEmpty(dir))
            Directory.CreateDirectory(dir);
        var json = JsonSerializer.Serialize(new Dictionary<string, string>
        {
            ["api_key"] = value,
            ["updated_at"] = DateTime.UtcNow.ToString("o"),
        });
        File.WriteAllText(FilePath, json + "\n", new UTF8Encoding(false));
    }
}
