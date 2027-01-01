using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

// 安装程序与指定 MRA_CACHE_DIR 的独立启动共用同一份校验、解压与回滚逻辑。
internal static class Package
{
    internal static Cache Prepare(bool smoke)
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

    internal static void Extract(Cache cache, Action<int> progress)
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
