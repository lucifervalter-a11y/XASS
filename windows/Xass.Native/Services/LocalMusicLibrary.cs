using System.Security.Cryptography;

namespace Xass.Native.Services;

public sealed record LocalCollection(IReadOnlyList<string> Paths, int Backups, bool Limited, int Unavailable);

public sealed class MusicQueueRow(int index, string path, string title, bool exists)
    : System.ComponentModel.INotifyPropertyChanged
{
    public int Index { get; } = index;
    public string Path { get; } = path;
    public bool Exists { get; } = exists;
    private string? embeddedTitle;
    public string Title => embeddedTitle ?? title;
    public string Artist { get; private set; } = "";
    public string Display => Title + (Artist.Length == 0 ? "" : " · " + Artist)
        + (Exists ? "" : " · файл не найден");
    public event System.ComponentModel.PropertyChangedEventHandler? PropertyChanged;
    public void SetLabels(string? name, string? performer)
    {
        string next = string.IsNullOrWhiteSpace(name) ? title : name;
        string who = performer ?? "";
        if (Title == next && Artist == who) return;
        embeddedTitle = string.IsNullOrWhiteSpace(name) ? null : name;
        Artist = who;
        PropertyChanged?.Invoke(this, new(nameof(Display)));
    }
    public bool Matches(string filter) =>
        Title.Contains(filter, StringComparison.CurrentCultureIgnoreCase)
        || Artist.Contains(filter, StringComparison.CurrentCultureIgnoreCase)
        || title.Contains(filter, StringComparison.CurrentCultureIgnoreCase);
}

/// <summary>Local-only library. No uploads, credentials, network drives or Telegram archive.</summary>
public static class LocalMusicLibrary
{
    internal const int Limit = 10000;
    private const int FolderLimit = 2048;
    private const long ByteLimit = 256L * 1024 * 1024;
    private const FileAttributes Skip = FileAttributes.ReparsePoint | FileAttributes.Offline
                                      | FileAttributes.System | FileAttributes.Hidden;
    private static readonly EnumerationOptions Enumeration = new()
        { IgnoreInaccessible = true, RecurseSubdirectories = false, AttributesToSkip = Skip };

    public static LocalCollection Discover(string music, string data, CancellationToken token)
    {
        var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var visited = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var pending = new Queue<DirectoryInfo>();
        int errors = 0, backups = 0, examined = 0;
        bool limited = false;
        // Windows profile relocation can make the known folder itself a
        // junction. Resolve only that root, never links inside the library.
        // Keep the resolved physical paths so the audio player still rejects
        // reparse points without an exception to its path checks.
        try
        {
            if (Local(music) && Directory.Exists(music) &&
                string.Equals(Path.GetFullPath(music),Environment.GetFolderPath(Environment.SpecialFolder.MyMusic),
                              StringComparison.OrdinalIgnoreCase))
            {
                var known = new DirectoryInfo(music);
                if (known.LinkTarget is string link && Local(link) && known.ResolveLinkTarget(false) is DirectoryInfo resolved
                    && Local(resolved.FullName) && Ordinary(resolved) && resolved.Name.Equals(known.Name,StringComparison.OrdinalIgnoreCase))
                    music=resolved.FullName;
            }
        }
        catch (Exception ex) when (FileProblem(ex)) { errors++; }
        foreach (var target in new[]{music, Path.Combine(data,"Music")})
            if (Local(target) && Directory.Exists(target)) pending.Enqueue(new DirectoryInfo(target));
        while (pending.TryDequeue(out var dir))
        {
            token.ThrowIfCancellationRequested();
            if (!visited.Add(dir.FullName)) continue;
            if (visited.Count > FolderLimit) { limited = true; break; }
            try
            {
                if (!Ordinary(dir)) continue;
                foreach (var entry in dir.EnumerateFileSystemInfos("*", Enumeration))
                {
                    token.ThrowIfCancellationRequested();
                    if (++examined > 100000 || paths.Count >= Limit) { limited = true; break; }
                    if ((entry.Attributes & Skip) != 0) continue;
                    if (entry is DirectoryInfo sub)
                    {
                        if (pending.Count + visited.Count < FolderLimit) pending.Enqueue(sub);
                        else limited = true;
                        continue;
                    }
                    if (entry is not FileInfo f || !Supported(f.Extension) || f.FullName.Length > 4096) continue;
                    try
                    {
                        if (f.Length is < 1 or > ByteLimit || !Ordinary(f) ||
                            !string.Equals(Format(f), f.Extension, StringComparison.OrdinalIgnoreCase))
                            { errors++; continue; }
                        paths.Add(f.FullName);
                    }
                    catch (Exception ex) when (FileProblem(ex)) { errors++; }
                }
            }
            catch (Exception ex) when (FileProblem(ex)) { errors++; }
            if (examined > 100000 || paths.Count >= Limit) break;
        }
        try { backups = Candidates(data,token).Count(); }
        catch (Exception ex) when (FileProblem(ex)) { errors++; }
        return new LocalCollection(paths.OrderBy(p=>Path.GetFileNameWithoutExtension(p), StringComparer.CurrentCultureIgnoreCase)
            .ThenBy(p=>p,StringComparer.OrdinalIgnoreCase).ToArray(), backups, limited, errors);
    }

    private static bool Supported(string suffix) => suffix.ToLowerInvariant() is ".mp3" or ".flac" or ".wav" or ".ogg";
    private static bool FileProblem(Exception e) => e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException;

    private static bool Local(string path)
    {
        if (string.IsNullOrWhiteSpace(path) || !Path.IsPathFullyQualified(path)
            || path.StartsWith(@"\\",StringComparison.Ordinal) || path.StartsWith("//",StringComparison.Ordinal)) return false;
        try
        {
            string full = Path.GetFullPath(path);
            string? root = Path.GetPathRoot(full);
            return root is not null && !string.Equals(Path.TrimEndingDirectorySeparator(full),
                Path.TrimEndingDirectorySeparator(root),StringComparison.OrdinalIgnoreCase)
                && new DriveInfo(root).DriveType is DriveType.Fixed or DriveType.Removable;
        }
        catch (Exception e) when (FileProblem(e)) {return false;}
    }
    private static bool Ordinary(FileSystemInfo node)
    {
        // AppData is normally hidden. Check the directory chain for links
        // and on-demand cloud placeholders, not for hidden ancestors.
        var parent = node is DirectoryInfo dir ? dir : ((FileInfo)node).Directory;
        while (parent != null)
        {
            if ((parent.Attributes & (FileAttributes.ReparsePoint | FileAttributes.Offline)) != 0) return false;
            parent=parent.Parent;
        }
        return (node.Attributes & Skip) == 0;
    }
    private static string Format(FileInfo file)
    {
        using var handle=file.Open(FileMode.Open,FileAccess.Read,FileShare.Read);
        Span<byte> bytes=stackalloc byte[16];
        if (handle.ReadAtLeast(bytes,12,false)<12) return "";
        if (bytes.StartsWith("ID3"u8) || (bytes[0]==255 && (bytes[1]&224)==224)) return ".mp3";
        if (bytes.StartsWith("OggS"u8)) return ".ogg";
        if (bytes.StartsWith("fLaC"u8)) return ".flac";
        return bytes.StartsWith("RIFF"u8) && bytes[8..].StartsWith("WAVE"u8) ? ".wav" : "";
    }
    private static bool HashName(string name) => name.Length==64 && name.All(Uri.IsHexDigit);

    private static IEnumerable<FileInfo> Candidates(string data,CancellationToken token)
    {
        if (!Local(data)) yield break;
        var store = new DirectoryInfo(Path.Combine(data,"music-store"));
        if (!store.Exists || !Ordinary(store)) yield break;
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var group in store.EnumerateDirectories("*",Enumeration).Take(100))
        {
            if (!HashName(group.Name) || !Ordinary(group)) continue;
            foreach (var item in group.EnumerateFiles("*.bin",Enumeration).Take(Limit))
            {
                token.ThrowIfCancellationRequested();
                string id=Path.GetFileNameWithoutExtension(item.Name);
                if (!HashName(id) || !Ordinary(item) || item.Length is < 12 or > ByteLimit || !seen.Add(id)) continue;
                if (seen.Count>Limit) yield break;
                yield return item;
            }
        }
    }

    // Only after a local confirmation. Use a private subfolder, never replace
    // existing music, and never move or rename an agent's original replica.
    public static async Task<(int Added,int Skipped)> RestoreAsync(string data,CancellationToken token)
    {
        if (!Local(data)) throw new InvalidOperationException("Нужна локальная папка XASS.");
        int added=0,skipped=0;
        var folder = new DirectoryInfo(Path.Combine(data,"Music"));
        if (!Ordinary(new DirectoryInfo(data))) throw new IOException("Недоступная папка XASS.");
        folder.Create();
        if (!Ordinary(folder)) throw new IOException("Недоступная папка музыки.");
        foreach (var source in Candidates(data,token))
        {
            string? stage=null;
            try
            {
                token.ThrowIfCancellationRequested();
                var ext=Format(source);
                if (!Supported(ext)) {skipped++;continue;}
                var name=Path.GetFileNameWithoutExtension(source.Name);
                var target=Path.Combine(folder.FullName,"Из XASS · "+name[..12]+ext);
                if (File.Exists(target)) continue;
                if (!Ordinary(source) || !Ordinary(folder)) {skipped++;continue;}
                using var input = source.Open(FileMode.Open,FileAccess.Read,FileShare.Read);
                if (input.Length is < 12 or > ByteLimit) {skipped++;continue;}
                var temp=Path.Combine(folder.FullName,"."+Guid.NewGuid().ToString("N")+".part");
                await using (var output = new FileStream(temp,FileMode.CreateNew,FileAccess.ReadWrite,FileShare.None,
                                                         81920, FileOptions.Asynchronous))
                {
                    stage=temp;
                    await input.CopyToAsync(output,token);
                    output.Position=0;
                    var hash=Convert.ToHexString(await SHA256.HashDataAsync(output,token));
                    if (!string.Equals(hash,name,StringComparison.OrdinalIgnoreCase)) {skipped++;continue;}
                }
                if (!Ordinary(folder) || !Ordinary(source)) {skipped++;continue;}
                File.Move(temp,target,overwrite:false);
                stage=null; added++;
            }
            catch(Exception e) when (FileProblem(e)){skipped++;}
            finally { if(stage!=null && Ordinary(folder)) File.Delete(stage); }
        }
        return (added,skipped);
    }
}
