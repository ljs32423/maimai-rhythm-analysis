using System;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

// 检查路径时不写入磁盘。只有用户确认后才创建目录和入口。
internal sealed class Installation
{
    internal const string Product = "节奏分析";
    private const string Marker = ".mra-install";
    private const string Signature = "MRA Windows 1";
    private const string LinkDescription = "Maimai Rhythm Analysis";
    private readonly string settings, desktop;
    internal readonly string Previous;
    internal readonly bool CreateShortcut = true;

    internal Installation(string home, string desktop)
    {
        this.desktop = desktop;
        settings = Path.Combine(home, "install.txt");
        if (!File.Exists(settings) || new FileInfo(settings).Length > 4096) return;
        string[] lines = File.ReadAllLines(settings);
        if (lines.Length != 3 || lines[0] != Signature || !LocalPath(lines[1])) return;
        Previous = lines[1];
        CreateShortcut = lines[2] == "1";
    }

    internal string SuggestedFolder()
    {
        if (Previous != null) return Previous;
        var drive = DriveInfo.GetDrives().FirstOrDefault(d => d.Name == @"E:\" &&
            d.DriveType == DriveType.Fixed && d.IsReady && d.DriveFormat == "NTFS");
        if (drive != null) return Path.Combine(drive.Name, Product);
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                            "Programs", Product);
    }

    internal static string Entry(string root) { return Path.Combine(root, Product + ".exe"); }

    internal static string BrowseTarget(string path)
    {
        if (Path.GetPathRoot(path) == path || (!File.Exists(Path.Combine(path, Marker)) &&
            !String.Equals(Path.GetFileName(path), Product, StringComparison.OrdinalIgnoreCase) &&
            Directory.EnumerateFileSystemEntries(path).Any()))
            return Path.Combine(path, Product);
        return path;
    }

    private static bool LocalPath(string value)
    {
        return Regex.IsMatch(value, @"^[a-zA-Z]:\\") && value.Length > 3;
    }

    private static bool IsLink(string path)
    {
        try { return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0; }
        catch (FileNotFoundException) { return false; }
        catch (DirectoryNotFoundException) { return false; }
    }

    internal sealed class Plan
    {
        internal string Root;
        internal DriveInfo Drive;
        internal bool Existing;
        internal long Required, Available;
    }

    private static long RequiredSpace(Cache cache)
    {
        return (cache.HasPrograms ? 0 : Build.RuntimeBytes) + (cache.Complete ? 0 : Build.AppBytes)
               + 4 * 1024 * 1024;
    }

    internal static Plan Inspect(string path)
    {
        path = path.Trim().Trim('"').Replace('/', '\\').TrimEnd('\\');
        if (!LocalPath(path)) throw new IOException(@"请输入完整的文件夹路径，例如 D:\节奏分析。");
        foreach (string part in path.Substring(3).Split('\\'))
            if (part.Length == 0 || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 ||
                part.EndsWith(" ") || part.EndsWith(".") ||
                Regex.IsMatch(part, @"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)", RegexOptions.IgnoreCase))
                throw new IOException("文件夹名称无效，请检查安装路径。");
        if (path.Length > Build.MaxRoot)
            throw new IOException("路径太长，请选择不超过 " + Build.MaxRoot + " 个字符的安装位置。");
        string root = Path.GetFullPath(path);
        var drive = new DriveInfo(Path.GetPathRoot(root));
        if ((drive.DriveType != DriveType.Fixed && drive.DriveType != DriveType.Removable) || !drive.IsReady)
            throw new IOException("所选磁盘不可用，请选择本机磁盘。");
        for (string p = root; p != null; p = Path.GetDirectoryName(p))
        {
            if (IsLink(p)) throw new IOException("安装路径中有链接，请直接选择实际文件夹。");
            if (File.Exists(p)) throw new IOException("路径中存在同名文件，请选择其他文件夹。");
        }

        string marker = Path.Combine(root, Marker);
        bool existing = File.Exists(marker) && !IsLink(marker) && new FileInfo(marker).Length < 64
                        && File.ReadAllText(marker) == Signature;
        if (!existing && Directory.Exists(root) && Directory.EnumerateFileSystemEntries(root).Any())
            throw new IOException("此文件夹里已有其他文件，请选择空文件夹或原安装目录。");
        string entry = Entry(root);
        if (IsLink(entry) || Directory.Exists(entry) || (File.Exists(entry) && !IsLauncher(entry)))
            throw new IOException("此处有同名程序，无法覆盖。请换一个文件夹。");

        var cache = new Cache(root, false);
        return new Plan {
            Root = root, Drive = drive, Existing = existing, Available = drive.AvailableFreeSpace,
            Required = RequiredSpace(cache)
        };
    }

    private static bool IsLauncher(string path)
    {
        try { return AssemblyName.GetAssemblyName(path).Name == "MRA.Launcher"; }
        catch (BadImageFormatException) { return false; }
    }

    // 临时文件与目标位于同一目录。升级写入失败时原有入口仍然可用。
    private static void WriteAtomically(string file, Action<Stream> write)
    {
        string temp = Path.Combine(Path.GetDirectoryName(file), ".mra-" + Guid.NewGuid().ToString("N"));
        try
        {
            using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write)) write(output);
            if (File.Exists(file)) File.Replace(temp, file, null);
            else File.Move(temp, file);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }

    private static void Deploy(Plan plan, Action<int> progress, CancellationToken cancel)
    {
        string root = plan.Root;
        if (plan.Available < plan.Required) throw new IOException("剩余空间不足，请换一个磁盘。");
        bool created = !Directory.Exists(root);
        if (created && plan.Drive.DriveFormat == "NTFS")
        {
            using (var user = WindowsIdentity.GetCurrent())
                Directory.CreateDirectory(root, Cache.OwnerAccess(user.User));
        }
        else Directory.CreateDirectory(root);
        string marker = Path.Combine(root, Marker);
        bool marked = false;
        Cache cache = null;
        try
        {
            if (!plan.Existing)
            {
                using (var file = new FileStream(marker, FileMode.CreateNew, FileAccess.Write))
                using (var writer = new StreamWriter(file, new UTF8Encoding(false))) writer.Write(Signature);
                marked = true;
            }
            cancel.ThrowIfCancellationRequested();
            cache = new Cache(root, false, true);
            cancel.ThrowIfCancellationRequested();
            if (plan.Drive.AvailableFreeSpace < RequiredSpace(cache))
                throw new IOException("需要重新安装缺失的组件，当前磁盘空间不足。");
            if (!cache.Complete)
                Package.Extract(cache, value => {
                    cancel.ThrowIfCancellationRequested();
                    progress(value);
                });
            cancel.ThrowIfCancellationRequested();
            WriteAtomically(Entry(root), output => {
                using (var input = Assembly.GetExecutingAssembly().GetManifestResourceStream("launcher.exe"))
                    input.CopyTo(output);
            });
        }
        catch
        {
            if (cache != null) cache.Rollback();
            if (marked && !Directory.EnumerateFileSystemEntries(root).Any(p => p != marker))
            {
                File.Delete(marker);
                if (created) Directory.Delete(root);
            }
            throw;
        }
    }

    // 仅重用自己创建且目标相符的快捷方式。保留同名的其他应用和用户自建入口。
    private string MakeShortcut(string root)
    {
        if (String.IsNullOrEmpty(desktop) || !Directory.Exists(desktop))
            throw new DirectoryNotFoundException();
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        string target = Entry(root);
        for (int i = 1; i <= 100; i++)
        {
            string name = Product + (i == 1 ? "" : " (" + i + ")") + ".lnk";
            string path = Path.Combine(desktop, name);
            if (IsLink(path) || Directory.Exists(path)) continue;
            dynamic link = shell.CreateShortcut(path);
            if (File.Exists(path))
            {
                if (link.Description != LinkDescription || link.Arguments != "") continue;
                var comparer = StringComparer.OrdinalIgnoreCase;
                if (comparer.Equals((string)link.TargetPath, target)) return name;
                if (Previous == null || !comparer.Equals((string)link.TargetPath, Entry(Previous))) continue;
            }
            link.TargetPath = target;
            link.WorkingDirectory = root;
            link.IconLocation = target + ",0";
            link.Description = LinkDescription;
            link.Save();
            return name;
        }
        throw new IOException();
    }

    internal string Install(string path, bool shortcut, Action<int> progress, CancellationToken cancel)
    {
        using (var gate = Cache.Gate(true))
        {
            Cache.Enter(gate, cancel);
            try
            {
                cancel.ThrowIfCancellationRequested();
                var plan = Inspect(path);
                Deploy(plan, progress, cancel);
                string message = "";
                if (shortcut)
                {
                    try
                    {
                        string name = Path.GetFileNameWithoutExtension(MakeShortcut(plan.Root));
                        message = "桌面快捷方式「" + name + "」已就绪。";
                    }
                    catch { message = "未能创建桌面快捷方式，可从安装目录打开节奏分析.exe。"; }
                }
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(settings));
                    WriteAtomically(settings, output => {
                        using (var writer = new StreamWriter(output, new UTF8Encoding(false)))
                            writer.WriteLine(Signature + "\n" + plan.Root + "\n" + (shortcut ? "1" : "0"));
                    });
                }
                catch { message = "未能记住安装位置，下次更新请手动选择此目录。"; }
                return message;
            }
            finally { gate.ReleaseMutex(); }
        }
    }
}
