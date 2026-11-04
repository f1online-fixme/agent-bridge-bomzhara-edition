// start_srv.exe — кликабельный запуск agent-bridge.
// Логика запуска остаётся в start_srv.ps1 рядом с exe.
// Пересборка: scripts\build_start_srv.ps1

using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class StartSrv
{
    private static int Main(string[] args)
    {
        try { Console.OutputEncoding = Encoding.UTF8; } catch { }
        try { Console.Title = "agent-bridge"; } catch { }

        string root = AppDomain.CurrentDomain.BaseDirectory
            .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        string script = Path.Combine(root, "start_srv.ps1");

        if (!File.Exists(script))
        {
            Console.Error.WriteLine("[start_srv] не найден start_srv.ps1 рядом с exe:");
            Console.Error.WriteLine("  " + script);
            Pause();
            return 1;
        }

        Environment.SetEnvironmentVariable("PSExecutionPolicyPreference", "Bypass");
        Environment.SetEnvironmentVariable("PYTHONIOENCODING", "utf-8");

        string shell = FindShell();
        if (shell == null)
        {
            Console.Error.WriteLine("[start_srv] не найден pwsh.exe или powershell.exe");
            Pause();
            return 1;
        }

        var psi = new ProcessStartInfo
        {
            FileName = shell,
            Arguments = "-NoProfile -ExecutionPolicy Bypass -File " + Quote(script) + ExtraArgs(args),
            WorkingDirectory = root,
            UseShellExecute = false,
        };

        try
        {
            using (Process proc = Process.Start(psi))
            {
                if (proc == null)
                {
                    Console.Error.WriteLine("[start_srv] не удалось запустить " + shell);
                    Pause();
                    return 1;
                }
                var sw = Stopwatch.StartNew();
                proc.WaitForExit();
                sw.Stop();

                // Если окно закрывается почти сразу (сервер уже запущен,
                // ошибка и т.п.), не даём консоли исчезнуть до прочтения.
                if (proc.ExitCode != 0 || sw.Elapsed.TotalSeconds < 3)
                {
                    if (proc.ExitCode != 0)
                        Console.Error.WriteLine("[start_srv] процесс завершился с кодом " + proc.ExitCode);
                    Pause();
                }
                return proc.ExitCode;
            }
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("[start_srv] ошибка запуска: " + ex.Message);
            Pause();
            return 1;
        }
    }

    private static string FindShell()
    {
        string fromPath = FindOnPath("pwsh.exe");
        if (fromPath != null) return fromPath;

        string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        string pwsh = Path.Combine(programFiles, @"PowerShell\7\pwsh.exe");
        if (File.Exists(pwsh)) return pwsh;

        string fromPathWindows = FindOnPath("powershell.exe");
        if (fromPathWindows != null) return fromPathWindows;

        string system = Environment.GetFolderPath(Environment.SpecialFolder.System);
        string windowsPowerShell = Path.Combine(system, @"WindowsPowerShell\v1.0\powershell.exe");
        if (File.Exists(windowsPowerShell)) return windowsPowerShell;
        return null;
    }

    private static string FindOnPath(string exe)
    {
        string path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in path.Split(Path.PathSeparator))
        {
            if (String.IsNullOrWhiteSpace(dir)) continue;
            try
            {
                string candidate = Path.Combine(dir.Trim(), exe);
                if (File.Exists(candidate)) return candidate;
            }
            catch { }
        }
        return null;
    }

    private static string ExtraArgs(string[] args)
    {
        if (args == null || args.Length == 0) return "";
        var sb = new StringBuilder();
        foreach (string arg in args)
        {
            sb.Append(' ');
            sb.Append(Quote(arg));
        }
        return sb.ToString();
    }

    private static string Quote(string value)
    {
        return "\"" + (value ?? "").Replace("\"", "\\\"") + "\"";
    }

    private static void Pause()
    {
        if (Console.IsInputRedirected) return;
        Console.WriteLine();
        Console.WriteLine("Нажмите Enter для выхода...");
        Console.ReadLine();
    }
}
