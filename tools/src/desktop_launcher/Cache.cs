using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

// 每套依赖旁边放一个或多个小的应用目录，保持 ../required-programs 的相对布局。
internal sealed class Cache
{
    public readonly string Root, App, Programs;
    public readonly bool Complete, HasPrograms;
    private const string Manifest = ".mra-files";
    private const string Ready = ".ready";
    private const string Bundle = "required-programs";
    private static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;
    private static readonly string Home = SingleFile.Home;
    private static readonly string Local = Path.Combine(Home, "cache");
    private static readonly string Custom = Environment.GetEnvironmentVariable("MRA_CACHE_DIR");

    private static string Key(string value)
    {
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(value)), 0, 8)
                .Replace("-", "").ToLowerInvariant();
    }

    public static Mutex Gate(bool installed = false)
    {
        // 构建检查使用自己的锁，不让隔离解压阻塞日常启动。
        if (installed || String.IsNullOrWhiteSpace(Custom)) return new Mutex(false, @"Local\MRA.SingleFile");
        string key = Key(Path.GetFullPath(Custom).TrimEnd('\\').ToUpperInvariant());
        return new Mutex(false, @"Local\MRA.SingleFile." + key);
    }

    public static void Enter(Mutex gate, CancellationToken cancel = default(CancellationToken))
    {
        try
        {
            if (!cancel.CanBeCanceled) gate.WaitOne();
            else if (WaitHandle.WaitAny(new WaitHandle[] { gate, cancel.WaitHandle }) == 1)
                cancel.ThrowIfCancellationRequested();
        }
        catch (AbandonedMutexException) { } // 上次启动中断，仍需检查完成标记。
    }

    private static bool StorageError(Exception error)
    {
        return error is IOException || error is UnauthorizedAccessException
            || error is System.Security.SecurityException;
    }

    internal static DirectorySecurity OwnerAccess(SecurityIdentifier user)
    {
        var acl = new DirectorySecurity();
        acl.SetOwner(user);
        acl.SetAccessRuleProtection(true, false);
        acl.AddAccessRule(new FileSystemAccessRule(user, FileSystemRights.FullControl,
            InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
            PropagationFlags.None, AccessControlType.Allow));
        return acl;
    }

    private static string Preferred(string driveName)
    {
        try
        {
            var drive = new DriveInfo(driveName);
            if (drive.DriveType != DriveType.Fixed || !drive.IsReady || drive.DriveFormat != "NTFS")
                return null;
            // 可执行文件不能放进其他本地账户也能改写的公用目录。
            SecurityIdentifier user;
            using (var identity = WindowsIdentity.GetCurrent()) user = identity.User;
            string parent = Path.Combine(drive.RootDirectory.FullName, "MRA");
            Directory.CreateDirectory(parent);
            if (Link(parent)) return null;
            string root = Path.Combine(parent, Key(user.Value));
            var directory = Directory.CreateDirectory(root, OwnerAccess(user));
            if (Link(root)) return null;
            var actual = directory.GetAccessControl();
            if (!actual.AreAccessRulesProtected || !user.Equals(actual.GetOwner(typeof(SecurityIdentifier))))
                return null;
            foreach (FileSystemAccessRule rule in actual.GetAccessRules(true, true, typeof(SecurityIdentifier)))
                if (rule.AccessControlType == AccessControlType.Allow && !user.Equals(rule.IdentityReference))
                    return null;
            return root;
        }
        catch (Exception error)
        {
            if (!StorageError(error)) throw;
            return null;
        }
    }

    public static IEnumerable<string> Locations(string driveName)
    {
        // 构建检查和自定义缓存永远不扫描用户的默认缓存。
        if (!String.IsNullOrWhiteSpace(Custom))
        {
            yield return Path.GetFullPath(Custom);
            yield break;
        }
        string preferred = Preferred(driveName);
        if (preferred != null) yield return preferred;
        yield return Local;
    }

    public static bool CanFallback(string path, Exception error)
    {
        return String.IsNullOrWhiteSpace(Custom) && !Names.Equals(path, Local) && StorageError(error);
    }

    private static bool Link(string path)
    {
        return (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0;
    }

    private static bool Valid(string directory, string hash, string[] required)
    {
        string ready = Path.Combine(directory, Ready);
        return Directory.Exists(directory) && !Link(directory) && File.Exists(ready) && !Link(ready)
            && new FileInfo(ready).Length == hash.Length && File.ReadAllText(ready) == hash
            && File.Exists(Path.Combine(directory, Manifest))
            && !Link(Path.Combine(directory, Manifest))
            && Array.TrueForAll(required, name => File.Exists(Path.Combine(directory, name))
                && !Link(Path.Combine(directory, name)));
    }

    // 安装或修复时检查整份清单。日常打开时只检查启动必需文件。
    private static bool FilesPresent(string directory, string hash)
    {
        var known = ReadList(directory, hash.Substring(0, 16));
        if (known == null) return false;
        foreach (var entry in known)
        {
            string path = Path.GetFullPath(Path.Combine(directory, entry.Key));
            if (!path.StartsWith(directory + @"\", StringComparison.OrdinalIgnoreCase)) return false;
            var file = new FileInfo(path);
            if (!file.Exists || file.Length != entry.Value ||
                (file.Attributes & FileAttributes.ReparsePoint) != 0) return false;
        }
        return true;
    }

    // 缺文件、意外退出或遇到同名陌生目录时，绝不在原目录里覆盖文件。
    private static string Slot(string parent, string prefix, string hash, string subdir, string[] required,
                               bool verify, out bool exists)
    {
        string stem = prefix + hash.Substring(0, 16);
        var candidates = Directory.Exists(parent) ? Directory.GetDirectories(parent, stem + "*") : new string[0];
        // 修复时原文件可能正被占用，优先使用最近完成的那份。
        foreach (string candidate in candidates.Where(path =>
            Regex.IsMatch(Path.GetFileName(path), "^" + stem + "(-[0-9]+)?$") && !Link(path))
            .OrderByDescending(path => File.GetLastWriteTimeUtc(Path.Combine(path, subdir, Ready))))
        {
            string directory = Path.Combine(candidate, subdir);
            if (Valid(directory, hash, required) && (!verify || FilesPresent(directory, hash)))
            {
                exists = true;
                return candidate;
            }
        }
        exists = false;
        for (int n = 0; ; n++)
        {
            string candidate = Path.Combine(parent, stem + (n == 0 ? "" : "-" + n));
            if (!Directory.Exists(candidate) && !File.Exists(candidate)) return candidate;
        }
    }

    public Cache(string root, bool create = true, bool verify = false)
    {
        Root = root;
        if (create) Directory.CreateDirectory(root);
        if (Directory.Exists(root) && Link(root)) throw new IOException("运行目录不能是链接。");
        string family = Slot(root, "r-", Build.RuntimeHash, Bundle, SingleFile.ProgramFiles, verify, out HasPrograms);
        Programs = Path.Combine(family, Bundle);
        App = HasPrograms ? Slot(family, "app-", Build.Hash, "", SingleFile.ApplicationFiles, verify, out Complete)
                          : Path.Combine(family, "app-" + Build.Hash.Substring(0, 16));
    }

    private static void WriteList(string directory, string hash, Dictionary<string, ZipArchiveEntry> files)
    {
        Directory.CreateDirectory(directory);
        if (Link(directory)) throw new IOException("缓存目录不能是链接。");
        string prefix = directory + @"\";
        using (var output = new FileStream(Path.Combine(directory, Manifest), FileMode.CreateNew))
        using (var writer = new StreamWriter(output, new UTF8Encoding(false)))
        {
            writer.WriteLine("MRA1 " + hash);
            foreach (var item in files)
                if (item.Key.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                    writer.WriteLine(item.Value.Length + "\t" + item.Key.Substring(prefix.Length));
        }
    }

    public void Begin(Dictionary<string, ZipArchiveEntry> files)
    {
        if (!HasPrograms) WriteList(Programs, Build.RuntimeHash, files);
        WriteList(App, Build.Hash, files);
    }

    public void Finish()
    {
        if (!Array.TrueForAll(SingleFile.ProgramFiles, name => File.Exists(Path.Combine(Programs, name)))
            || !Array.TrueForAll(SingleFile.ApplicationFiles, name => File.Exists(Path.Combine(App, name))))
            throw new InvalidDataException("程序缺少必要的运行文件。");
        if (!HasPrograms) File.WriteAllText(Path.Combine(Programs, Ready), Build.RuntimeHash);
        File.WriteAllText(Path.Combine(App, Ready), Build.Hash);
    }

    public void Rollback()
    {
        // 例如 E 盘写到一半空间不足。只撤回本次新建的目录，绝不清理正在复用的组件。
        if (Complete) return;
        Try(delegate { Remove(App, ReadList(App, Build.Hash.Substring(0, 16))); });
        if (HasPrograms) return;
        Try(delegate {
            Remove(Programs, ReadList(Programs, Build.RuntimeHash.Substring(0, 16)));
            Directory.Delete(Path.GetDirectoryName(Programs));
        });
    }

    // 回收仅限清单中列出的文件。未知文件、用户曲库、链接、损坏的标记均使整个候选目录保留。
    private static Dictionary<string, long> ReadList(string directory, string id)
    {
        string marker = Path.Combine(directory, Manifest);
        if (Link(directory) || Link(marker)) return null;
        using (var reader = File.OpenText(marker))
        {
            string header = reader.ReadLine();
            if (header == null || !Regex.IsMatch(header, "^MRA1 " + id + "[0-9a-f]{48}$")) return null;
            string ready = Path.Combine(directory, Ready);
            if (File.Exists(ready) && (Link(ready) || File.ReadAllText(ready) != header.Substring(5)))
                return null;
            var files = new Dictionary<string, long>(Names);
            string line;
            while ((line = reader.ReadLine()) != null)
            {
                int tab = line.IndexOf('\t');
                long size;
                if (tab < 1 || !long.TryParse(line.Substring(0, tab), out size) || size < 0) return null;
                string file = line.Substring(tab + 1);
                if (files.ContainsKey(file)) return null;
                files.Add(file, size);
            }
            if (files.Count == 0) return null;
            return files;
        }
    }

    private static bool Check(DirectoryInfo directory, string prefix, Dictionary<string, long> known,
                              List<string> files, List<string> dirs, bool incomplete)
    {
        foreach (var entry in directory.EnumerateFileSystemInfos())
        {
            if ((entry.Attributes & FileAttributes.ReparsePoint) != 0) return false;
            string relative = prefix + entry.Name;
            if (entry is DirectoryInfo)
            {
                string subdir = relative + @"\";
                if (Names.Equals(entry.Name, "profiles") || Names.Equals(entry.Name, "outputs")
                    || (entry.Name != "__pycache__" &&
                        !known.Keys.Any(name => name.StartsWith(subdir, StringComparison.OrdinalIgnoreCase)))
                    || !Check((DirectoryInfo)entry, subdir, known, files, dirs, incomplete)) return false;
                dirs.Add(relative);
                continue;
            }
            if (Names.Equals(entry.Name, "config.json") || Names.Equals(entry.Name, "maidata.txt")
                || Names.Equals(entry.Name, "track.mp3") || entry.Extension.Equals(".mp4", StringComparison.OrdinalIgnoreCase))
                return false;
            if (relative == Ready || relative == Manifest) continue;
            long size;
            if (!known.TryGetValue(relative, out size))
            {
                // 旧版本的解释器会在对应源码旁写入字节码。
                var source = Regex.Match(relative, @"^(.*\\)__pycache__\\([^\\]+)\.cpython-312(\.opt-[12])?\.pyc$");
                if (!source.Success || !known.ContainsKey(source.Groups[1].Value + source.Groups[2].Value + ".py"))
                    return false;
            }
            else if (size >= 0 && ((FileInfo)entry).Length != size &&
                     (!incomplete || ((FileInfo)entry).Length > size)) return false;
            // Windows 允许重命名某些正在执行的映像的上级目录，单独检查可执行文件。
            if (entry.Extension.Equals(".exe", StringComparison.OrdinalIgnoreCase))
                using (File.Open(entry.FullName, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { }
            files.Add(relative);
        }
        return true;
    }

    private static void Remove(string directory, Dictionary<string, long> known)
    {
        if (known == null || Link(directory)) return;
        string ready = Path.Combine(directory, Ready);
        bool incomplete = !File.Exists(ready);
        if (!incomplete)
            using (File.Open(ready, FileMode.Open, FileAccess.Read, FileShare.None)) { }
        var files = new List<string>();
        var dirs = new List<string>();
        if (!Check(new DirectoryInfo(directory), "", known, files, dirs, incomplete)) return;
        // 先原子改名。仍有启动器、播放器或其他程序持有文件时 Windows 会拒绝改名。
        string parent = Path.GetDirectoryName(directory);
        string name = Path.GetFileName(directory);
        if (!name.StartsWith(".old-", StringComparison.Ordinal))
        {
            string retired = Path.Combine(parent, ".old-" + name);
            Directory.Move(directory, retired);
            directory = retired;
        }
        foreach (string file in files) File.Delete(Path.Combine(directory, file));
        foreach (string subdir in dirs) Directory.Delete(Path.Combine(directory, subdir));
        File.Delete(Path.Combine(directory, Ready));
        File.Delete(Path.Combine(directory, Manifest));
        Directory.Delete(directory);
    }

    private void CollectFamily(string family)
    {
        var match = Regex.Match(Path.GetFileName(family), @"^r-([0-9a-f]{16})(-[0-9]+)?$");
        if (!match.Success || Link(family)) return;
        foreach (string folder in Directory.GetDirectories(family))
        {
            var app = Regex.Match(Path.GetFileName(folder), @"^(\.old-)?app-([0-9a-f]{16})(-[0-9]+)?$");
            if (app.Success && !Names.Equals(folder, App) && !Link(folder))
                Try(delegate { Remove(folder, ReadList(folder, app.Groups[2].Value)); });
        }
        if (Names.Equals(family, Path.GetDirectoryName(App))) return;
        string[] remaining = Directory.GetFileSystemEntries(family);
        if (remaining.Length == 1 && (Path.GetFileName(remaining[0]) == Bundle ||
                                     Path.GetFileName(remaining[0]) == ".old-" + Bundle))
        {
            Remove(remaining[0], ReadList(remaining[0], match.Groups[1].Value));
            if (!Directory.EnumerateFileSystemEntries(family).Any()) Directory.Delete(family);
        }
    }

    private void CollectLegacy(string root)
    {
        // 老包没有逐文件清单，仅处理完整的同类布局，任何无法识别的文件都保留。
        if (!Directory.Exists(root) || Link(root)) return;
        var legacy = new Regex(@"^(\.old-)?([0-9a-f]{16})$");
        var candidates = Directory.GetDirectories(root).Where(path => legacy.IsMatch(Path.GetFileName(path))).ToList();
        if (candidates.Count == 0) return;
        var known = new Dictionary<string, long>(Names) { { "VERSION", -1 } };
        var app = ReadList(App, Build.Hash.Substring(0, 16));
        var programs = ReadList(Programs, Build.RuntimeHash.Substring(0, 16));
        if (app == null || programs == null) return;
        foreach (string name in app.Keys)
            known.Add(@"app\" + name, -1);
        foreach (string name in programs.Keys)
            known.Add(Bundle + @"\" + name, -1);
        foreach (string path in candidates)
        {
            var match = legacy.Match(Path.GetFileName(path));
            Try(delegate {
                string ready = Path.Combine(path, Ready), version = Path.Combine(path, "VERSION");
                if (Link(path) || Link(ready) || File.Exists(Path.Combine(path, Manifest))
                    || !Regex.IsMatch(File.ReadAllText(ready),
                    "^" + match.Groups[2].Value + "[0-9a-f]{48}$")) return;
                if (!match.Groups[1].Success && (Link(version)
                    || !Regex.IsMatch(File.ReadAllText(version).Trim(), @"^v\d+\.\d+\.\d+$")
                    || !Array.TrueForAll(SingleFile.ApplicationFiles, name => File.Exists(Path.Combine(path, "app", name)))
                    || !Array.TrueForAll(SingleFile.ProgramFiles, name => File.Exists(Path.Combine(path, Bundle, name)))))
                    return;
                Remove(path, known);
            });
        }
    }

    private static void Try(Action work)
    {
        // 进程刚退出时映像和文件句柄可能尚未完全释放。仍被占用就留到下次启动。
        for (int attempt = 0; ; attempt++)
        {
            try { work(); return; }
            catch (Exception error)
            {
                if (!StorageError(error)) throw;
                int code = error.HResult & 0xffff;
                if (attempt >= 2 || (code != 5 && code != 32 && code != 33)) return;
                Thread.Sleep(50 << attempt);
            }
        }
    }

    public void Collect(Mutex gate, bool smoke, bool installed)
    {
        // 只在本次启动成功后进行。并发版本依靠启动锁和桌面进程持有的文件句柄保护。
        Enter(gate);
        try
        {
            Try(delegate {
                foreach (string root in (installed ? new[] { Root } : new[] { Root, Local }).Distinct(Names))
                {
                    if (!Names.Equals(root, Root) && (!String.IsNullOrWhiteSpace(Custom) || smoke)) continue;
                    if (!Directory.Exists(root) || Link(root)) continue;
                    foreach (string family in Directory.GetDirectories(root, "r-*"))
                        Try(delegate { CollectFamily(family); });
                }
                if (installed) return;
                if (!String.IsNullOrWhiteSpace(Custom)) CollectLegacy(Root);
                else if (!smoke) CollectLegacy(Home);
            });
        }
        finally { gate.ReleaseMutex(); }
    }
}
