using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

// 版本目录只存可重建的运行文件。更换 EXE 时保留曲库和配置。
internal static class SingleFile
{
    private static readonly string Home = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MRA");
    private static readonly string Runtime = Path.Combine(Home, Build.Hash.Substring(0, 16));
    private static readonly string Ready = Path.Combine(Runtime, ".ready");
    private const string Launcher = @"app\节奏分析桌面版.exe";
    private static readonly string[] Required = {
        Launcher, @"app\mra\desktop\__main__.py", @"app\mra\desktop\qml\Main.qml",
        @"required-programs\qml\QtQuick\qtquick2plugin.dll",
        @"required-programs\.tools\python\3.12.10\python.exe",
        @"required-programs\.tools\majdataviewx\6.0.0\MajdataView.exe",
        @"required-programs\.tools\majdata_bridge\MajdataBridge.exe",
        @"required-programs\.tools\ffprobe\6.1.1\ffprobe.exe"
    };

    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = Array.IndexOf(args, "--smoke-test") >= 0;
        try
        {
            string config;
            // 同时双击两次时，另一个进程等待解压完成。
            using (var gate = new Mutex(false, @"Local\MRA.SingleFile"))
            {
                try { gate.WaitOne(); }
                catch (AbandonedMutexException) { } // 上次启动中断，本次重新检查。
                try
                {
                    if (!File.Exists(Ready) || !HasRuntime())
                    {
                        if (smoke) Extract(delegate { });
                        else ShowProgress();
                    }
                    config = UserConfig();
                }
                finally { gate.ReleaseMutex(); }
            }

            var start = new ProcessStartInfo {
                FileName = Path.Combine(Runtime, Launcher),
                WorkingDirectory = Path.Combine(Runtime, "app"),
                UseShellExecute = false,
                CreateNoWindow = true,
                Arguments = smoke ? "--smoke-test" : "",
                RedirectStandardError = smoke,
                StandardErrorEncoding = smoke ? Encoding.UTF8 : null
            };
            start.EnvironmentVariables["MRA_CONFIG"] = config;
            using (var child = Process.Start(start))
            {
                if (!smoke) return 0;
                Console.Error.Write(child.StandardError.ReadToEnd());
                child.WaitForExit();
                return child.ExitCode;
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

    private static bool HasRuntime()
    {
        return Array.TrueForAll(Required, file => File.Exists(Path.Combine(Runtime, file)));
    }

    private static void Extract(Action<int> progress)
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
                Directory.CreateDirectory(Runtime);
                File.Delete(Ready);
                string root = Runtime + Path.DirectorySeparatorChar;
                int count = 0, percent = -1;
                foreach (var entry in zip.Entries)
                {
                    if (!entry.FullName.StartsWith(Build.Prefix, StringComparison.Ordinal))
                        throw new InvalidDataException("运行包目录结构错误。");
                    string relative = entry.FullName.Substring(Build.Prefix.Length);
                    if (relative.Length == 0) continue;
                    string path = Path.GetFullPath(Path.Combine(root, relative));
                    if (!path.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("运行包文件路径无效。");
                    if (entry.Name.Length == 0)
                        Directory.CreateDirectory(path);
                    else
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        using (var input = entry.Open())
                        using (var output = File.Create(path))
                            input.CopyTo(output);
                    }
                    int value = ++count * 100 / zip.Entries.Count;
                    if (value != percent)
                    {
                        percent = value;
                        progress(value);
                    }
                }
                if (!HasRuntime()) throw new InvalidDataException("程序缺少必要的运行文件。");
                File.WriteAllText(Ready, Build.Hash);
                progress(100);
            }
        }
    }

    private static void ShowProgress()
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
                try { await Task.Run(() => Extract(progress.Report)); }
                catch (Exception error) { failure = error; }
                finally { running = false; form.Close(); }
            };
            Application.Run(form);
        }
        if (failure != null) throw failure;
    }
}
