using System;
using System.Diagnostics;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Text;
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
        // 安装后的入口只查找自己旁边的这一版程序，不依赖下载的安装包。
        return Run(Array.IndexOf(args, "--smoke-test") >= 0, delegate {
            string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            var cache = new Cache(root, false);
            if (!cache.Complete)
                throw new IOException("安装文件不完整，请重新打开安装包并选择原目录修复。");
            return cache;
        }, true);
    }

    internal static int Run(bool smoke, Func<Cache> prepare, bool installed)
    {
        try
        {
            if (String.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("MRA_CONFIG")))
                Directory.CreateDirectory(Home);
            Cache cache;
            Process child;
            string signal = @"Local\MRA.Start." + Guid.NewGuid().ToString("N");
            using (var gate = Cache.Gate(installed))
            using (var confirmation = smoke ? null : MemoryMappedFile.CreateNew(signal, 1))
            {
                // 同时打开旧版和新版时也要共用启动锁。只持有到子进程已启动。
                Cache.Enter(gate);
                try
                {
                    cache = prepare();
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
                    cache.Collect(gate, smoke, installed);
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
}
