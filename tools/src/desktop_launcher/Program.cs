using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

// WinExe 只负责选择运行时、保留启动错误和退出码。窗口生命周期由 Qt 管理。
internal static class Program
{
    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;

    [STAThread]
    private static int Main(string[] args)
    {
        bool smoke = Array.IndexOf(args, "--smoke-test") >= 0;
        string bundle = Path.GetFullPath(Path.Combine(Root, @"..\required-programs"));
        bool packaged = Directory.Exists(bundle);
        try
        {
            var start = new ProcessStartInfo
            {
                WorkingDirectory = Root,
                FileName = Path.Combine(Root, @".venv\Scripts\python.exe"),
                Arguments = "-X utf8 -m mra.desktop",
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardError = true,
                StandardErrorEncoding = Encoding.UTF8
            };
            if (packaged)
            {
                // 配套解释器使用独立的 ._pth，由 sitecustomize 加入应用目录。
                start.FileName = Path.Combine(bundle, @".tools\python\3.12.10\python.exe");
                start.Arguments = "-B " + start.Arguments;
                start.EnvironmentVariables["MRA_APP_ROOT"] = Root;
            }
            else if (!File.Exists(start.FileName))
            {
                string launcher = Path.Combine(Environment.GetFolderPath(
                    Environment.SpecialFolder.Windows), "py.exe");
                start.FileName = File.Exists(launcher) ? launcher : "python.exe";
                if (start.FileName == launcher)
                    start.Arguments = "-3 " + start.Arguments;
            }
            if (smoke)
            {
                start.Arguments += " --smoke-test";
                start.EnvironmentVariables["QT_QPA_PLATFORM"] = "offscreen";
                start.EnvironmentVariables["QT_QUICK_BACKEND"] = "software";
            }

            using (var child = Process.Start(start))
            {
                // 运行期间持续消费 stderr，避免 Qt 日志堵住管道，只保留末尾诊断。
                var errors = new StringBuilder();
                string line;
                while ((line = child.StandardError.ReadLine()) != null)
                {
                    errors.AppendLine(line);
                    if (errors.Length > 2000)
                        errors.Remove(0, errors.Length - 2000);
                }
                child.WaitForExit();
                if (child.ExitCode == 0)
                    return 0;
                throw new Exception("退出码 " + child.ExitCode + "\n" + errors);
            }
        }
        catch (Exception error)
        {
            string hint;
            if (error.Message.Contains("无法加载桌面界面"))
                hint = packaged
                    ? "请重新完整解压程序，或打开安装包并选择「更新或修复」。"
                    : "请检查下方提示的界面文件是否完整，更新完成后重新打开程序。";
            else
                hint = packaged
                    ? "请确认 app 和 required-programs 已完整解压到同一目录。"
                    : "请确认已安装 Python 3.12，并在项目目录运行 python -m pip install -r requirements.txt。";
            string message = "桌面应用运行失败。\n" + hint + "\n\n" + error.Message;
            if (smoke)
                Console.Error.WriteLine(message);
            else
                MessageBox.Show(message, "Maimai Rhythm Analysis",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
