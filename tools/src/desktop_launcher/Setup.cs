using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media.Imaging;

internal sealed class Setup
{
    private readonly Installation install;
    internal readonly Window Window;
    private readonly TextBox folder;
    private readonly CheckBox shortcut;
    private readonly Button primary, secondary, openFolder;
    private readonly TextBlock status, percent, detail, error, space, destination;
    private readonly ProgressBar gauge;
    private readonly StackPanel options, progress;
    private CancellationTokenSource active;
    private string installed;

    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = Array.IndexOf(args, "--smoke-test") >= 0;
        // 双击始终显示安装界面，包括以前设置过 MRA_CACHE_DIR 的电脑。
        if (smoke || Array.IndexOf(args, "--portable") >= 0)
            return SingleFile.Run(smoke, () => Package.Prepare(smoke), false);
        try
        {
            var install = new Installation(SingleFile.Home,
                Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory));
            new Setup(install).Window.ShowDialog();
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.GetBaseException().Message, "无法打开安装程序", MessageBoxButton.OK, MessageBoxImage.Error);
            return 1;
        }
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr handle, int attribute, ref int value, int size);

    internal Setup(Installation install)
    {
        this.install = install;
        var assembly = Assembly.GetExecutingAssembly();
        using (var xml = assembly.GetManifestResourceStream("setup.xaml"))
            Window = (Window)XamlReader.Load(xml);
        using (var icon = assembly.GetManifestResourceStream("logo.ico"))
        {
            var frames = new IconBitmapDecoder(icon, BitmapCreateOptions.PreservePixelFormat,
                                               BitmapCacheOption.OnLoad).Frames;
            Window.Icon = Find<Image>("Logo").Source = frames.OrderByDescending(f => f.PixelWidth).First();
        }
        Window.SourceInitialized += delegate {
            int enabled = 1;
            DwmSetWindowAttribute(new WindowInteropHelper(Window).Handle, 20, ref enabled, sizeof(int));
        };
        Find<TextBlock>("Version").Text = Build.Version;
        folder = Find<TextBox>("Folder");
        shortcut = Find<CheckBox>("Shortcut");
        primary = Find<Button>("Primary");
        secondary = Find<Button>("Secondary");
        openFolder = Find<Button>("OpenFolder");
        status = Find<TextBlock>("Status");
        percent = Find<TextBlock>("Percent");
        destination = Find<TextBlock>("Destination");
        detail = Find<TextBlock>("Detail");
        error = Find<TextBlock>("Error");
        space = Find<TextBlock>("Space");
        gauge = Find<ProgressBar>("Gauge");
        options = Find<StackPanel>("Options");
        progress = Find<StackPanel>("Progress");
        shortcut.IsChecked = install.CreateShortcut;
        folder.TextChanged += delegate { Refresh(); };
        folder.Text = install.SuggestedFolder();
        Find<Button>("Browse").Click += delegate {
            try
            {
                string path = FolderPicker.Select(Window, folder.Text);
                if (path != null) folder.Text = Installation.BrowseTarget(path);
            }
            catch (Exception ex) { ShowError(ex.Message); }
        };
        primary.Click += async delegate {
            if (installed != null) Open(true);
            else await Install();
        };
        secondary.Click += delegate { Window.Close(); };
        openFolder.Click += delegate { Open(false); };
        Window.PreviewKeyDown += (sender, e) => {
            if (e.Key == Key.Escape) { e.Handled = true; Window.Close(); }
        };
        Window.Closing += (sender, e) => {
            if (active == null) return;
            e.Cancel = true;
            active.Cancel();
            secondary.IsEnabled = false;
            status.Text = "正在取消安装…";
        };
    }

    private T Find<T>(string name) where T : class { return (T)Window.FindName(name); }

    private void Open(bool launch)
    {
        try
        {
            Process.Start(new ProcessStartInfo {
                FileName = launch ? Installation.Entry(installed) : installed,
                WorkingDirectory = installed, UseShellExecute = !launch
            });
            if (launch) Window.Close();
        }
        catch (Exception ex) { detail.Text = ex.Message; }
    }

    private static string Size(long bytes)
    {
        return bytes >= (1L << 30) ? (bytes / 1073741824.0).ToString("0.0") + " GB"
                                   : Math.Ceiling(bytes / 1048576.0) + " MB";
    }

    private void ShowError(string text)
    {
        error.Text = text;
        error.Visibility = String.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
    }

    private Installation.Plan Refresh()
    {
        primary.IsEnabled = false;
        primary.Content = "开始安装";
        space.Text = "";
        try
        {
            var plan = Installation.Inspect(folder.Text);
            space.Text = "所需空间 " + Size(plan.Required) + "      ·      " +
                         plan.Drive.Name[0] + " 盘可用 " + Size(plan.Available);
            if (plan.Existing) primary.Content = "更新或修复";
            if (plan.Available < plan.Required) throw new IOException("剩余空间不足，请换一个磁盘。");
            ShowError("");
            primary.IsEnabled = true;
            return plan;
        }
        catch (Exception ex) { ShowError(ex.Message); return null; }
    }

    private async Task Install()
    {
        var plan = Refresh();
        if (plan == null || active != null) return;
        bool link = shortcut.IsChecked == true;
        var cancel = active = new CancellationTokenSource();
        options.Visibility = primary.Visibility = Visibility.Collapsed;
        progress.Visibility = Visibility.Visible;
        status.Text = "正在校验安装包…";
        destination.Text = plan.Root;
        destination.ToolTip = plan.Root;
        gauge.Value = 0;
        gauge.IsIndeterminate = true;
        percent.Text = detail.Text = "";
        IProgress<int> updates = new Progress<int>(value => {
            if (active != cancel || cancel.IsCancellationRequested) return;
            status.Text = value == 100 ? "正在设置启动入口…" : "正在安装节奏分析…";
            gauge.IsIndeterminate = false;
            gauge.Value = value;
            percent.Text = value + "%";
        });
        try
        {
            string result = await Task.Run(() => install.Install(plan.Root, link, updates.Report, cancel.Token));
            installed = plan.Root;
            status.Text = "安装完成";
            detail.Text = result;
            percent.Text = "100%";
            gauge.IsIndeterminate = false;
            gauge.Value = 100;
            secondary.Content = "完成";
            primary.Content = "立即启动";
            openFolder.Visibility = Visibility.Visible;
        }
        catch (OperationCanceledException)
        {
            progress.Visibility = Visibility.Collapsed;
            options.Visibility = Visibility.Visible;
            Refresh();
        }
        catch (Exception ex)
        {
            progress.Visibility = Visibility.Collapsed;
            options.Visibility = Visibility.Visible;
            Refresh();
            ShowError(ex is UnauthorizedAccessException ? "无法写入此目录，请选择有写入权限的文件夹。" :
                      "安装失败。" + ex.GetBaseException().Message);
        }
        finally
        {
            active = null;
            cancel.Dispose();
            primary.Visibility = Visibility.Visible;
            secondary.IsEnabled = true;
        }
    }
}

// 使用 Windows 文件夹选择器，支持粘贴路径、切换磁盘和新建目录。
internal static class FolderPicker
{
    [ComImport, Guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")]
    private class FileOpenDialog { }

    [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IShellItem
    {
        void BindToHandler();
        void GetParent();
        void GetDisplayName(uint kind, [MarshalAs(UnmanagedType.LPWStr)] out string name);
    }

    [ComImport, Guid("42F85136-DB7E-439C-85F1-E4075D135FC8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IFileDialog
    {
        [PreserveSig] int Show(IntPtr owner);
        void SetFileTypes();
        void SetFileTypeIndex();
        void GetFileTypeIndex();
        void Advise();
        void Unadvise();
        void SetOptions(uint options);
        void GetOptions(out uint options);
        void SetDefaultFolder();
        void SetFolder(IShellItem folder);
        void GetFolder();
        void GetCurrentSelection();
        void SetFileName();
        void GetFileName();
        void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string title);
        void SetOkButtonLabel();
        void SetFileNameLabel();
        void GetResult(out IShellItem result);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int SHCreateItemFromParsingName(string path, IntPtr context, ref Guid id,
                                                          out IShellItem item);

    internal static string Select(Window owner, string current)
    {
        var dialog = (IFileDialog)new FileOpenDialog();
        IShellItem initial = null, item = null;
        try
        {
            uint options;
            dialog.GetOptions(out options);
            dialog.SetOptions(options | 0x20 | 0x40); // FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM
            dialog.SetTitle("选择节奏分析的安装位置");
            Guid id = typeof(IShellItem).GUID;
            if (Directory.Exists(current) &&
                SHCreateItemFromParsingName(current, IntPtr.Zero, ref id, out initial) == 0)
                dialog.SetFolder(initial);
            int hr = dialog.Show(new WindowInteropHelper(owner).Handle);
            if (hr == unchecked((int)0x800704C7)) return null;
            Marshal.ThrowExceptionForHR(hr);
            dialog.GetResult(out item);
            string name;
            item.GetDisplayName(0x80058000, out name); // SIGDN_FILESYSPATH
            return name;
        }
        finally
        {
            if (initial != null) Marshal.ReleaseComObject(initial);
            if (item != null) Marshal.ReleaseComObject(item);
            Marshal.ReleaseComObject(dialog);
        }
    }
}
