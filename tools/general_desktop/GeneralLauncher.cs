using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class GeneralLauncher
{
    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        bool checkPackage = args.Length == 1 && args[0] == "--verify-package";
        string python = Path.Combine(root, "runtime", checkPackage ? "python.exe" : "pythonw.exe");
        try
        {
            if (!File.Exists(python))
                throw new FileNotFoundException("找不到随包附带的 Python。请先完整解压 ZIP，再双击 General.exe。");
            var launch = new ProcessStartInfo
            {
                FileName = python,
                WorkingDirectory = root,
                Arguments = "-E -s -B -m tools.general_desktop" + (checkPackage ? " --verify-package" : ""),
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (var process = Process.Start(launch))
            {
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            MessageBox.Show(error.Message, "General 无法打开", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
