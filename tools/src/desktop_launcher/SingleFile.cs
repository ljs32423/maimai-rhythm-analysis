using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.IO.MemoryMappedFiles;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

// 配置和曲库不随运行缓存迁移。不同应用包可以共用完全相同的一套运行组件。
internal static class SingleFile
{
    internal static readonly string Home = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MRA");
    internal const string Launcher = "节奏分析桌面版.exe";
    internal static readonly string[] ApplicationFiles = {
        Launcher, @"mra\desktop\__main__.py", @"mra\desktop\qml\Main.qml"
    };
    internal static readonly string[] ProgramFiles = {
        @"qml\QtQuick\qtquick2plugin.dll",
        @".tools\python\3.12.10\python.exe",
        @".tools\python\3.12.10\python312.dll",
        @".tools\python\3.12.10\Lib\site-packages\sitecustomize.py",
        @".tools\majdataviewx\6.0.0\MajdataView.exe",
        @".tools\majdataviewx\6.0.0\UnityPlayer.dll",
        @".tools\majdataviewx\6.0.0\GameAssembly.dll",
        @".tools\majdataviewx\6.0.0\MajdataView_Data\StreamingAssets\ffmpeg.exe",
    };

    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = Array.IndexOf(args, "--smoke-test") >= 0;
        try
        {
            if (String.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("MRA_CONFIG")))
                Directory.CreateDirectory(Home);
            Cache cache;
            Process child;
            string signal = @"Local\MRA.Start." + Guid.NewGuid().ToString("N");
            using (var gate = Cache.Gate())
            using (var confirmation = smoke ? null : MemoryMappedFile.CreateNew(signal, 1))
            {
                // 同时打开旧版和新版时也要共用启动锁。只持有到子进程已启动。
                Cache.Enter(gate);
                try
                {
                    cache = Prepare(smoke);
                    var start = new ProcessStartInfo {
                        FileName = Path.Combine(cache.App, Launcher),
                        WorkingDirectory = cache.App,
                        UseShellExecute = false,
                        CreateNoWindow = true,
                        Arguments = smoke ? "--smoke-test" : "",
                        RedirectStandardError = smoke,
                        StandardErrorEncoding = smoke ? Encoding.UTF8 : null
                    };
                    start.EnvironmentVariables["MRA_CONFIG"] = UserConfig();
                    start.EnvironmentVariables["MRA_CACHE_ROOT"] = cache.Root;
                    if (!smoke) start.EnvironmentVariables["MRA_START_SIGNAL"] = signal;
                    child = Process.Start(start);
                }
                finally { gate.ReleaseMutex(); }

                using (child)
                {
                    if (smoke)
                    {
                        Console.Error.Write(child.StandardError.ReadToEnd());
                        child.WaitForExit();
                        if (child.ExitCode != 0) return child.ExitCode;
                    }
                    else if (!Started(child, confirmation))
                        return child.HasExited ? child.ExitCode : 0;
                    cache.Collect(gate, smoke);
                    return 0;
                }
            }
        }
        catch (Exception error)
        {
            string message = "节奏分析启动失败。\n\n" + error.Message;
            if (smoke) Console.Error.WriteLine(message);
            else MessageBox.Show(message, "节奏分析", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }

    // 只接受这次启动的 Qt 窗口发出的确认。上次成功或另一个进程启动成功都不能替代。
    private static bool Started(Process child, MemoryMappedFile confirmation)
    {
        using (var signal = confirmation.CreateViewAccessor(0, 1, MemoryMappedFileAccess.Read))
        {
            for (int i = 0; i < 900; i++)
            {
                if (signal.ReadByte(0) == 1) return true;
                if (child.WaitForExit(100)) break;
            }
            return signal.ReadByte(0) == 1;
        }
    }

    private static string UserConfig()
    {
        string custom = Environment.GetEnvironmentVariable("MRA_CONFIG");
        if (!String.IsNullOrWhiteSpace(custom)) return Path.GetFullPath(custom);
        string config = Path.Combine(Home, "config.json");
        if (File.Exists(config)) return config;

        string folder = AppDomain.CurrentDomain.BaseDirectory;
        string songs = Path.Combine(folder, "songs");
        if (!Directory.Exists(songs)) songs = Path.Combine(folder, @"app\songs");
        if (!Directory.Exists(songs))
        {
            string documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments,
                Environment.SpecialFolderOption.DoNotVerify);
            if (String.IsNullOrEmpty(documents))
                documents = Path.Combine(Environment.GetFolderPath(
                    Environment.SpecialFolder.UserProfile), "Documents");
            songs = Path.Combine(documents, @"节奏分析\songs");
        }
        Directory.CreateDirectory(songs);
        // Windows 路径不能含双引号。用正斜线存绝对路径，避免相对路径指向运行缓存。
        var json = "{\n  \"songs_root\": \"" + songs.Replace('\\', '/') + "\"\n}\n";
        File.WriteAllText(config, json, new UTF8Encoding(false));
        return config;
    }

    private static Cache Prepare(bool smoke)
    {
        foreach (string path in Cache.Locations("E"))
        {
            Cache cache = null;
            try
            {
                cache = new Cache(path);
                if (!cache.Complete)
                {
                    if (smoke) Extract(cache, delegate { });
                    else ShowProgress(cache);
                }
                return cache;
            }
            // 目标盘中途断开、空间不足或不能写入时，仍可从用户目录启动。
            catch (Exception error)
            {
                if (cache != null) cache.Rollback();
                if (!Cache.CanFallback(path, error)) throw;
            }
        }
        throw new IOException("没有可用的运行目录。");
    }

    private static void Extract(Cache cache, Action<int> progress)
    {
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("package.zip"))
        using (var sha = SHA256.Create())
        {
            string digest = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "");
            if (!digest.Equals(Build.Hash, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("程序文件不完整，请重新下载节奏分析.exe。");
            stream.Position = 0;
            using (var zip = new ZipArchive(stream, ZipArchiveMode.Read))
            {
                var files = new Dictionary<string, ZipArchiveEntry>(StringComparer.OrdinalIgnoreCase);
                foreach (var entry in zip.Entries)
                {
                    if (!entry.FullName.StartsWith(Build.Prefix, StringComparison.Ordinal))
                        throw new InvalidDataException("运行包目录结构错误。");
                    if (entry.Name.Length == 0) continue;
                    string relative = entry.FullName.Substring(Build.Prefix.Length);
                    if (relative == "VERSION") continue;
                    int index = relative.IndexOf('/');
                    if (index < 1) throw new InvalidDataException("缺少运行包目录。");
                    string folder = relative.Substring(0, index);
                    string name = relative.Substring(index + 1).Replace('/', '\\');
                    string target;
                    if (folder == "required-programs")
                    {
                        if (cache.HasPrograms) continue;
                        target = cache.Programs;
                    }
                    else if (folder == "app") target = cache.App;
                    else throw new InvalidDataException("未知的运行包目录。");
                    string path = Path.GetFullPath(Path.Combine(target, name));
                    if (!path.StartsWith(target + @"\", StringComparison.OrdinalIgnoreCase)
                        || name.IndexOfAny(new char[] { ':', '\r', '\n', '\t' }) >= 0)
                        throw new InvalidDataException("运行包文件路径无效。");
                    files.Add(path, entry);
                }

                // 先写文件清单，中断时下次启动也能识别未完成的解压目录。
                cache.Begin(files);
                Unpack(files, cache.HasPrograms ? 1 : Math.Min(4, Environment.ProcessorCount), progress);
                cache.Finish();
                progress(100);
            }
        }
    }

    private static void Unpack(Dictionary<string, ZipArchiveEntry> files, int workers, Action<int> progress)
    {
        // 忙碌的磁盘上，数千个小文件逐个等待写入很慢。每个工作线程独立读取嵌入资源，
        // 不共用 ZipArchive 的流位置。只更新应用本身时复用已打开的归档。
        var groups = files.GroupBy(pair => Path.GetDirectoryName(pair.Key), StringComparer.OrdinalIgnoreCase).ToArray();
        int next = -1, count = 0, percent = -1;
        try
        {
            Parallel.For(0, workers, (worker, loop) => {
                using (var reader = worker == 0 ? null : new ZipArchive(
                    Assembly.GetExecutingAssembly().GetManifestResourceStream("package.zip"), ZipArchiveMode.Read))
                {
                    int index;
                    while (!loop.IsExceptional && (index = Interlocked.Increment(ref next)) < groups.Length)
                    {
                        var group = groups[index];
                        Directory.CreateDirectory(group.Key);
                        foreach (var pair in group)
                        {
                            var entry = reader == null ? pair.Value : reader.GetEntry(pair.Value.FullName);
                            using (var input = entry.Open())
                            using (var output = new FileStream(pair.Key, FileMode.CreateNew, FileAccess.Write))
                                input.CopyTo(output);
                            lock (groups)
                            {
                                int value = ++count * 99 / files.Count;
                                if (percent != value) progress(percent = value);
                            }
                        }
                    }
                }
            });
        }
        catch (AggregateException error) { throw error.Flatten().InnerExceptions[0]; }
    }

    private static void ShowProgress(Cache cache)
    {
        Application.EnableVisualStyles();
        Exception failure = null;
        using (var form = new Form {
            Text = "节奏分析", StartPosition = FormStartPosition.CenterScreen,
            FormBorderStyle = FormBorderStyle.FixedDialog, ControlBox = false,
            ClientSize = new Size(380, 96), AutoScaleMode = AutoScaleMode.Dpi
        })
        {
            var label = new Label { Left = 20, Top = 20, AutoSize = true, Text = "正在校验程序文件…" };
            var bar = new ProgressBar { Left = 20, Top = 52, Width = 340, Height = 18 };
            form.Controls.Add(label);
            form.Controls.Add(bar);
            bool running = true;
            form.FormClosing += (sender, args) => { args.Cancel = running; };
            form.Shown += async delegate {
                IProgress<int> progress = new Progress<int>(value => {
                    label.Text = "正在准备运行文件，首次启动需要一点时间…  " + value + "%";
                    bar.Value = value;
                });
                try { await Task.Run(() => Extract(cache, progress.Report)); }
                catch (Exception error) { failure = error; }
                finally { running = false; form.Close(); }
            };
            Application.Run(form);
        }
        if (failure != null) throw failure;
    }
}
