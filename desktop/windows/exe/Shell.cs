// M58: the player as one Windows executable (ADHDPlayer.exe).
//
// The exe is the shell: window, tray and autostart. The "brains" (player.html, the Python worker, the player keys)
// are plain files that the exe unpacks once into a "player" folder beside itself, so editing them needs no rebuild.
// A different exe version always writes runtime\ there, and the player files only when it is newer than the files
// already there (Payload.cs); the listener's data folders (cache, auth, state, library, browser) are never in the
// payload and are never touched. No program is in the payload: Python, ffmpeg and the rest are found on the PC or
// downloaded from their official sources (docs/adr/0002, 0003, 0005).
//
//   ADHDPlayer.exe
//   player\                 the player source (music.py, player.html, desktop\, sources\ ...)
//   player\runtime\python   embedded Python 3.11 with the worker's packages; not in the exe: the first start
//                           downloads it from python.org and PyPI (Runtime.cs, desktop\windows\runtime-lock.json)
//   player\runtime\tools    MUSIC_TOOLS: ffmpeg only as the separate copy the listener asked for, or what
//                           an older exe unpacked (the exe carries no ffmpeg: ffmpeg_tool.py finds or installs one)
//   player\runtime\webview2 WebView2Loader.dll
//   player\webview          the window's own browser profile (autoplay allowed)
//
// Written for the C# 5 compiler that ships with Windows (.NET Framework 4.x csc.exe), so no SDK is needed to build
// (but for admin_keys_helper.c, which build.py leaves out when there is no C compiler).
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace AdhdPlayer
{
    static class Program
    {
        public const string PlayerUrl = "http://127.0.0.1:8791/";
        public const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        public const string RunName = "ADHD Player";
        public static string Exe, Home, Root, Runtime, LogPath;
        public static Process Worker;

        [STAThread]
        static int Main(string[] args)
        {
            Exe = Application.ExecutablePath;
            Home = Path.GetDirectoryName(Exe);
            Runtime = Path.Combine(Path.Combine(Home, "player"), "runtime");
            // --root <folder>: run the player source from another folder (a git checkout) with this exe's runtimes,
            // so edits in the checkout show up in the window at once. Default: the folder unpacked beside the exe.
            Root = Arg(args, "--root") ?? Environment.GetEnvironmentVariable("ADHD_PLAYER_ROOT") ?? Path.Combine(Home, "player");
            LogPath = Path.Combine(Path.Combine(Home, "player"), "shell.log");
            AppDomain.CurrentDomain.AssemblyResolve += FromResources;
            if (Arg(args, "--admin-keys") != null)   // as administrator, beside the running player: AdminKeys.Ask
                return AdminKeys.Apply(Arg(args, "--admin-keys"), args[args.Length - 1]);

            bool owner;
            var single = new Mutex(true, @"Local\ADHDPlayerShell", out owner);
            if (!owner && Has(args, "--replace"))   // started by a self-update: wait for the old exe to exit
            {
                try { owner = single.WaitOne(TimeSpan.FromSeconds(20)); }
                catch (AbandonedMutexException) { owner = true; }
            }
            var showSignal = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\ADHDPlayerShow");
            if (!owner && !Has(args, "--extract-only"))
            {
                showSignal.Set();   // a second launch only brings the running window forward
                return 0;
            }
            // A new exe downloaded quietly while the player ran and not swapped in at the last quit (a shutdown) takes this
            // exe's place now, before anything opens (#485): the new one starts and waits for this one to exit.
            SelfUpdate.Forward = SelfUpdate.Quoted(args);
            if (!Has(args, "--extract-only") && !Has(args, "--prepare") && !Has(args, "--no-window") && SelfUpdate.SwapStaged(true))
                return 0;
            try
            {
                Unpack.IfNeeded(Path.Combine(Home, "player"));
                if (Has(args, "--extract-only")) return 0;
                if (Has(args, "--prepare"))   // CI and headless use: unpack, get Python and its packages, exit
                    return PythonRuntime.Ensure() && PythonRuntime.Failure == "" ? 0 : 5;
                if (Has(args, "--no-window"))   // CI smoke test and headless use: start the worker, report, exit
                    return EnsureWorker(TimeSpan.FromSeconds(ArgInt(args, "--wait", 90))) ? 0 : 3;
                return RunWindow(args, showSignal);
            }
            catch (Exception ex)
            {
                Log("fatal " + ex);
                MessageBox.Show("ADHD Player could not start:\n" + ex.Message + "\n\nDetails: " + LogPath, "ADHD Player");
                return 4;
            }
            finally { GC.KeepAlive(single); }
        }

        // Kept out of Main so the WebView2 assemblies are resolved only after AssemblyResolve is in place.
        [MethodImpl(MethodImplOptions.NoInlining)]
        static int RunWindow(string[] args, EventWaitHandle showSignal)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            ThreadPool.QueueUserWorkItem(delegate { SelfUpdate.CleanUp(); });
            var shell = new Shell(Has(args, "--background"));
            ThreadPool.RegisterWaitForSingleObject(showSignal, delegate { shell.ShowFromOtherThread(); }, null, -1, false);
            // The keys (keys.py): holding both player keys shows the window for a look; after reassigning (or letting go)
            // it goes back to how it was.
            var peek = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\ADHDPlayerPeek");
            var unpeek = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\ADHDPlayerUnpeek");
            ThreadPool.RegisterWaitForSingleObject(peek, delegate { shell.PeekFromOtherThread(true); }, null, -1, false);
            ThreadPool.RegisterWaitForSingleObject(unpeek, delegate { shell.PeekFromOtherThread(false); }, null, -1, false);
            Application.Run(shell.Context);
            return 0;
        }

        // ---- worker -----------------------------------------------------------------------------------------

        public static bool Ping()
        {
            try
            {
                var request = (HttpWebRequest)WebRequest.Create(PlayerUrl + "api/ping");
                request.Timeout = 1500;
                request.Proxy = null;
                using (var response = (HttpWebResponse)request.GetResponse())
                    return (int)response.StatusCode == 200;
            }
            catch (WebException) { return false; }
        }

        static void PingInfo(out string root, out int pid)
        {
            root = null; pid = 0;
            try
            {
                using (var web = new WebClient())
                {
                    web.Proxy = null;
                    web.Encoding = System.Text.Encoding.UTF8;
                    var data = new System.Web.Script.Serialization.JavaScriptSerializer()
                        .Deserialize<System.Collections.Generic.Dictionary<string, object>>(web.DownloadString(PlayerUrl + "api/ping"));
                    object r, p;
                    if (data.TryGetValue("root", out r) && r != null) root = Convert.ToString(r);
                    if (data.TryGetValue("pid", out p) && p != null) pid = Convert.ToInt32(p);
                }
            }
            catch (Exception ex) { Log("ping info " + ex.Message); }
        }

        // The worker process from its command line: "...pythonw.exe -X utf8 -B "<root>\music.py" ensure-worker|worker".
        static void FindWorkerProcess(out string root, out int pid)
        {
            root = null; pid = 0;
            try
            {
                using (var search = new System.Management.ManagementObjectSearcher(
                    "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='pythonw.exe' OR Name='python.exe'"))
                    foreach (System.Management.ManagementObject process in search.Get())
                    {
                        string line = Convert.ToString(process["CommandLine"]) ?? "";
                        var match = System.Text.RegularExpressions.Regex.Match(line, @"""([A-Za-z]:\\[^""]*?)\\music\.py""\s+(ensure-worker|worker)\b",
                                                                              System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                        if (!match.Success)
                            match = System.Text.RegularExpressions.Regex.Match(line, @"(?:^|\s)([A-Za-z]:\\\S*?)\\music\.py\s+(ensure-worker|worker)\b",
                                                                              System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                        if (!match.Success) continue;
                        root = match.Groups[1].Value.Trim();
                        pid = Convert.ToInt32(process["ProcessId"]);
                        Log("worker process " + pid + " runs from " + root);
                        return;
                    }
            }
            catch (Exception ex) { Log("find worker " + ex.Message); }
        }

        static bool SameFolder(string a, string b)
        {
            try
            {
                return string.Equals(Path.GetFullPath(a).TrimEnd('\\'), Path.GetFullPath(b).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase);
            }
            catch (Exception) { return false; }
        }

        // Stop the other folder's worker and its keys process (pythonw running <root>\desktop\windows\hotkeys\keys.py).
        static void StopForeign(string root, int pid)
        {
            try { if (pid > 0) Process.GetProcessById(pid).Kill(); }
            catch (Exception ex) { Log("stop worker " + pid + ": " + ex.Message); }
            try
            {
                string keys = Path.Combine(root, @"desktop\windows\hotkeys\keys.py");
                using (var search = new System.Management.ManagementObjectSearcher(
                    "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='pythonw.exe' OR Name='python.exe'"))
                    foreach (System.Management.ManagementObject process in search.Get())
                    {
                        string line = Convert.ToString(process["CommandLine"]) ?? "";
                        if (line.IndexOf(keys, StringComparison.OrdinalIgnoreCase) >= 0)
                            try { Process.GetProcessById(Convert.ToInt32(process["ProcessId"])).Kill(); } catch (Exception) { }
                    }
            }
            catch (Exception ex) { Log("stop keys: " + ex.Message); }
            for (int i = 0; i < 50 && Ping(); i++) Thread.Sleep(200);
        }

        public static string Python(bool windowless)
        {
            string chosen = Environment.GetEnvironmentVariable("MUSIC_PYTHON");
            if (!string.IsNullOrEmpty(chosen) && File.Exists(chosen)) return chosen;
            return Path.Combine(Path.Combine(Runtime, "python"), windowless ? "pythonw.exe" : "python.exe");
        }

        // The exe runs its own worker (2026-12-08: the server is built in; the exe is standalone). If 8791
        // already answers: our own worker (same folder) is simply used; a worker from another folder (an old checkout
        // started by Task Scheduler) is stopped, with its keys process, its data is copied next to the exe on the
        // first start, and ours starts in its place.
        public static bool EnsureWorker(TimeSpan wait)
        {
            if (Ping())
            {
                string root; int pid;
                PingInfo(out root, out pid);
                if (root == null) FindWorkerProcess(out root, out pid);   // an older worker's ping has no folder
                if (root == null || SameFolder(root, Root)) { Log("worker already answers on " + PlayerUrl); EnsureHotkeys(); return true; }
                Log("a worker from " + root + " (pid " + pid + ") holds " + PlayerUrl + ": replacing it with this exe's own");
                StopForeign(root, pid);
                // First start next to no data of our own: take the listener's data from that folder (Migrate.cs).
                if (!Migrate.HasData(Root) && Migrate.HasData(root)) Migrate.Import(root);
            }
            // The exe carries no Python: the first start downloads it (Runtime.cs). Nothing to do when it is there.
            if (!PythonRuntime.Ensure()) { Log("no Python to run the worker with: " + PythonRuntime.Failure); return false; }
            var start = new ProcessStartInfo(Python(true), "-X utf8 -B \"" + Path.Combine(Root, "music.py") + "\" ensure-worker");
            start.WorkingDirectory = Root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.EnvironmentVariables["MUSIC_TOOLS"] = Path.Combine(Runtime, "tools");
            start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
            Log("starting worker: " + start.FileName + " " + start.Arguments);
            Process worker = Process.Start(start);
            Worker = worker;
            // An exit with code 0 is another worker that holds the lock, not a failure (WorkerStart.cs, issue #294).
            if (!WorkerStart.Wait(Ping, delegate { return worker.HasExited; }, delegate { return worker.ExitCode; }, wait,
                                  delegate { return DateTime.UtcNow; }, delegate(int ms) { Thread.Sleep(ms); }, Log))
                return false;
            EnsureHotkeys();
            return true;
        }

        // The player keys (desktop\windows\hotkeys\keys.py) run as their own pythonw process. The worker starts them too,
        // but a worker that was already running may be older, so the shell makes sure one copy runs (keys.py itself
        // exits when another copy holds its mutex).
        public static void EnsureHotkeys()
        {
            try
            {
                string script = Path.Combine(Path.Combine(Path.Combine(Path.Combine(Root, "desktop"), "windows"), "hotkeys"), "keys.py");
                if (!File.Exists(script)) { Log("keys: missing " + script); return; }
                var start = new ProcessStartInfo(Python(true), "-X utf8 -B \"" + script + "\"");
                start.WorkingDirectory = Root;
                start.UseShellExecute = false;
                start.CreateNoWindow = true;
                Process.Start(start);
                Log("keys started: " + script);
            }
            catch (Exception ex) { Log("keys " + ex.Message); }
        }

        // ---- autostart (HKCU Run key, replaces the Task Scheduler entry for the exe) ---------------------------

        public static bool Autostart
        {
            get
            {
                using (var key = Registry.CurrentUser.OpenSubKey(RunKey))
                    return key != null && key.GetValue(RunName) != null;
            }
            set
            {
                using (var key = Registry.CurrentUser.CreateSubKey(RunKey))
                {
                    if (value) key.SetValue(RunName, "\"" + Exe + "\" --background");
                    else key.DeleteValue(RunName, false);
                }
            }
        }

        // ---- helpers -----------------------------------------------------------------------------------------

        static Assembly FromResources(object sender, ResolveEventArgs e)
        {
            string name = new AssemblyName(e.Name).Name;
            using (Stream raw = Assembly.GetExecutingAssembly().GetManifestResourceStream("AdhdPlayer." + name + ".dll"))
            {
                if (raw == null) return null;
                var bytes = new byte[raw.Length];
                int read = 0;
                while (read < bytes.Length) read += raw.Read(bytes, read, bytes.Length - read);
                return Assembly.Load(bytes);
            }
        }

        public static void Log(string line)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(LogPath));
                File.AppendAllText(LogPath, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " " + line + "\r\n");
            }
            catch (Exception) { }
        }

        static bool Has(string[] args, string flag) { return Array.IndexOf(args, flag) >= 0; }

        static string Arg(string[] args, string flag)
        {
            int i = Array.IndexOf(args, flag);
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : null;
        }

        static int ArgInt(string[] args, string flag, int fallback)
        {
            int value;
            return int.TryParse(Arg(args, flag), out value) ? value : fallback;
        }
    }

    static class Unpack
    {
        // Unpack the embedded player. A marker holds the payload id; the same exe never unpacks again, so edits to
        // the unpacked files survive restarts. What a different exe writes is decided in Payload.cs: always its
        // runtimes, and the player's own files only when an update from main has not already brought newer ones.
        public static void IfNeeded(string player)
        {
            Payload.Apply(delegate { return Assembly.GetExecutingAssembly().GetManifestResourceStream("AdhdPlayer.payload.zip"); },
                          player, Id(), Payload.ParseTime(Text("AdhdPlayer.build-time.txt")), Program.Log);
        }

        public static string Id() { return Text("AdhdPlayer.payload-id.txt"); }

        static string Text(string resource)
        {
            using (Stream raw = Assembly.GetExecutingAssembly().GetManifestResourceStream(resource))
            {
                if (raw == null) return "";
                using (var reader = new StreamReader(raw))
                    return reader.ReadToEnd().Trim();
            }
        }
    }

    sealed class Shell
    {
        public readonly ApplicationContext Context = new ApplicationContext();
        readonly NotifyIcon tray = new NotifyIcon();
        readonly Control invoker = new Control();
        FramedWindow window;
        WebView2 page;
        VolumeStrip volume;
        KeyCommands keyCommands;
        bool quitting;

        public Shell(bool background)
        {
            invoker.CreateControl();
            // The skip key's straight way to the page (KeyCommands.cs, #540): made here, on the UI thread, which is
            // where the page's web messages must be posted from.
            try { keyCommands = new KeyCommands(PostKeyCommand); }
            catch (Exception ex) { Program.Log("key window " + ex.Message); }
            tray.Icon = Icon.ExtractAssociatedIcon(Program.Exe);
            tray.Text = "ADHD Player";
            Updates.Start(invoker, Quit);
            Accounts.Start(invoker);
            // Everything that is not the web page lives in the tray's right-click menu (The owner 2026-12-08): sign-ins,
            // updates, autostart, quit. Rebuilt each time it opens, so it shows the current state.
            var menu = new ContextMenuStrip();
            menu.ShowCheckMargin = true;
            menu.ShowImageMargin = false;
            menu.Opening += delegate { FillTrayMenu(menu); };
            menu.Items.Add("…");   // an empty strip does not open at all
            tray.ContextMenuStrip = menu;
            Updates.Changed += delegate { UpdateTrayText(); };
            Accounts.Changed += delegate { UpdateTrayText(); };
            tray.MouseClick += delegate(object s, MouseEventArgs e) { if (e.Button == MouseButtons.Left) TrayClick(); };
            tray.Visible = true;
            // At login (--background) only the worker starts, as the Task Scheduler entry did: no window, no sound
            // until the listener opens the player from the tray or launches the exe again.
            if (background) ThreadPool.QueueUserWorkItem(delegate { Program.EnsureWorker(TimeSpan.FromSeconds(120)); });
            else ShowWindow();
        }

        void FillTrayMenu(ContextMenuStrip menu)
        {
            menu.Items.Clear();
            bool shown = window != null && window.Visible && window.WindowState != FormWindowState.Minimized;
            var show = menu.Items.Add(shown ? "Скрыть плеер" : "Показать плеер");
            show.Font = new Font(show.Font, FontStyle.Bold);
            show.Click += delegate { if (shown) window.Hide(); else ShowWindow(); };
            menu.Items.Add(new ToolStripSeparator());

            string drive = Accounts.Text("drive");
            var driveItem = menu.Items.Add(drive == "ok" ? "Google Drive: вход выполнен · войти заново"
                                         : drive == "reconnecting" ? "Google Drive: жду вход в браузере…"
                                         : drive == "expired" ? "Google Drive: вход истёк · войти"
                                         : drive == "none" ? "Google Drive: войти"
                                         : drive == "needs-client" ? "Google Drive: нужен файл клиента OAuth · повторить"
                                         : "Google Drive: ?");
            if (drive == "needs-client")   // dev/drive-connection.md: the sign-in has no OAuth client to sign in with
                driveItem.ToolTipText = "Положи JSON клиента OAuth (тип Desktop app) в player\\state\\drive\\oauth-client.json";
            if (drive == "expired" || drive == "none") driveItem.Font = new Font(driveItem.Font, FontStyle.Bold);
            driveItem.Enabled = drive != "reconnecting" && drive != "";
            driveItem.Click += delegate { Accounts.Post("api/drive-login"); };

            string youtube = Accounts.Text("youtube");
            var ytItem = menu.Items.Add(youtube == "True" ? "YouTube Music: вход выполнен · войти заново" : "YouTube Music: войти");
            if (youtube == "False") ytItem.Font = new Font(ytItem.Font, FontStyle.Bold);
            ytItem.Click += delegate { new YouTubeLoginForm().Show(); };
            if (Accounts.Text("firefox") == "True")
                menu.Items.Add("YouTube Music: войти через Firefox").Click += delegate { Accounts.Post("api/youtube-login"); };

            // ffmpeg is not inside the exe (ffmpeg_tool.py): which one the player uses, and how to change it.
            string ffmpeg = Accounts.Text("ffmpeg");
            if (ffmpeg == "ok" || ffmpeg == "installing" || ffmpeg == "question" || ffmpeg == "missing")
            {
                string version = Accounts.Text("ffmpeg_version");
                bool own = Accounts.Text("ffmpeg_source") == "folder";
                var tool = new ToolStripMenuItem(ffmpeg == "ok" ? "ffmpeg " + version + (own ? " · в папке плеера" : " · системный")
                                               : ffmpeg == "installing" ? "ffmpeg: ставлю…"
                                               : ffmpeg == "question" ? "ffmpeg " + version + " не подходит · что делать?"
                                               : "ffmpeg не найден · поставить");
                menu.Items.Add(tool);
                if (ffmpeg == "question" || ffmpeg == "missing") tool.Font = new Font(tool.Font, FontStyle.Bold);
                tool.Enabled = ffmpeg != "installing";
                if (!own)
                    tool.DropDownItems.Add(ffmpeg == "missing" ? "Поставить в систему (winget)" : "Обновить системный (winget)").Click +=
                        delegate { Accounts.Post("api/ffmpeg", "{\"action\":\"system\"}"); };
                tool.DropDownItems.Add(own ? "Обновить копию в папке плеера" : "Отдельная копия в папке плеера").Click +=
                    delegate { Accounts.Post("api/ffmpeg", "{\"action\":\"folder\"}"); };
                if (ffmpeg == "question")
                    tool.DropDownItems.Add("Оставить как есть").Click += delegate { Accounts.Post("api/ffmpeg", "{\"action\":\"keep\"}"); };
            }

            if (GitHubLogin.SignedIn())
                menu.Items.Add("GitHub: вход выполнен · выйти").Click += delegate { GitHubLogin.SignOut(); Updates.CheckNow(); };
            else if (Updates.Feed.Text("mode") != "git")
            {
                var gh = menu.Items.Add("GitHub (обновления): войти");
                gh.Font = new Font(gh.Font, FontStyle.Bold);
                gh.Click += delegate { Updates.SignIn(null); };
            }
            menu.Items.Add(new ToolStripSeparator());

            var updates = new ToolStripMenuItem("Обновления");   // updates install themselves: no "есть новое" (#486)
            var sub = updates.DropDown as ToolStripDropDownMenu;
            if (sub != null) { sub.ShowCheckMargin = true; sub.ShowImageMargin = false; }
            Updates.Fill(updates.DropDownItems);
            menu.Items.Add(updates);

            // The window's view (#564): chosen here, followed by the page (player.html displayMode). «Сам» picks it by
            // the window's shape, as before.
            var view = new ToolStripMenuItem("Вид окна");
            string current = DisplayMode;
            foreach (var pair in new[] { new[] { "auto", "Сам, по форме окна" }, new[] { "timeline", "Шкала времени" }, new[] { "playlist", "Список" } })
            {
                string mode = pair[0];
                var item = new ToolStripMenuItem(pair[1]);
                item.Checked = mode == current;
                item.Click += delegate { SetDisplayMode(mode); };
                view.DropDownItems.Add(item);
            }
            menu.Items.Add(view);

            var autostart = new ToolStripMenuItem("Запускать вместе с Windows");
            autostart.Checked = Program.Autostart;
            autostart.Click += delegate
            {
                try { Program.Autostart = !autostart.Checked; }
                catch (Exception ex) { Program.Log("autostart " + ex.Message); }
            };
            menu.Items.Add(autostart);

            // Windows keeps the player keys from hearing anything while a program started as administrator is active;
            // this lets them (docs/adr/0008). Windows asks for consent, so it cannot be on from the start.
            var overAdmin = new ToolStripMenuItem(AdminKeys.Outdated ? "Клавиши поверх окон администратора · обновить"
                                                                     : "Клавиши поверх окон администратора");
            overAdmin.Checked = AdminKeys.On;
            bool turnOn = !AdminKeys.On || AdminKeys.Outdated;
            overAdmin.Click += delegate { ThreadPool.QueueUserWorkItem(delegate { AdminKeys.Ask(turnOn); }); };
            if (AdminKeys.Available || AdminKeys.On) menu.Items.Add(overAdmin);
            menu.Items.Add("Открыть папку плеера").Click += delegate { Process.Start("explorer.exe", "\"" + Program.Root + "\""); };
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("Выход").Click += delegate { Quit(); };
            Accounts.Refresh();
        }

        // Hovering the tray icon: what plays, and what needs a sign-in.
        void UpdateTrayText()
        {
            string title = window != null ? window.Bar.Title : "";
            if (title.StartsWith("ADHD Player · ", StringComparison.Ordinal)) title = title.Substring("ADHD Player · ".Length);
            else if (title == "ADHD Player") title = "";
            string head = title == "" ? "ADHD Player" : "▶ " + title;
            string text = "";
            string drive = Accounts.Text("drive");
            if (drive == "expired" || drive == "none") text += "\nGoogle Drive: нужен вход";
            if (Accounts.Text("youtube") == "False") text += "\nYouTube Music: нужен вход";
            if (Accounts.Text("ffmpeg") == "question" || Accounts.Text("ffmpeg") == "missing") text += "\nffmpeg: нужен ответ";
            if (Updates.Feed != null && Updates.Feed.Text("mode") == "none") text += "\nGitHub: нужен вход для обновлений";
            // Only an update the listener chose to see (#486): «Агрессивные обновления» swaps the exe while it plays.
            if (SelfUpdate.Busy && !SelfUpdate.Quiet)
            {
                string got = Download.Megabytes();
                text += got == "" ? "\nОбновляю exe…" : "\nОбновляю exe · " + got;
            }
            // What the player costs the computer: the worker's, this exe's and the window's processes and what they
            // started (resource_usage.py; refreshed with the sign-ins, every 30 s).
            if (Accounts.Text("cpu") != "")
                text += "\nПК: ЦП " + Accounts.Text("cpu") + "%" +
                    (Accounts.Text("cpu_peak") != "" ? " (пик " + Accounts.Text("cpu_peak") + "%)" : "") +
                    (Accounts.Text("ram_mib") != "" ? " · " + Accounts.Text("ram_mib") + " МБ" : "");
            // Windows shows at most 127 characters: a long track name gives way, the status lines stay.
            int room = 127 - text.Length;
            if (head.Length > room) head = head.Substring(0, Math.Max(1, room - 1)) + "…";
            SetTrayText(head + text);
        }

        // NotifyIcon.Text refuses more than 63 characters on .NET Framework, while Windows itself takes 127.
        void SetTrayText(string text)
        {
            if (text.Length > 127) text = text.Substring(0, 126) + "…";
            try
            {
                const BindingFlags hidden = BindingFlags.NonPublic | BindingFlags.Instance;
                Type type = typeof(NotifyIcon);
                type.GetField("text", hidden).SetValue(tray, text);
                if ((bool)type.GetField("added", hidden).GetValue(tray))
                    type.GetMethod("UpdateIcon", hidden).Invoke(tray, new object[] { true });
            }
            catch (Exception)
            {
                tray.Text = text.Length > 63 ? text.Substring(0, 62) + "…" : text;
            }
        }

        public void ShowFromOtherThread() { invoker.BeginInvoke((MethodInvoker)ShowWindow); }

        bool peeking, shownBeforePeek;
        public void PeekFromOtherThread(bool show) { invoker.BeginInvoke((MethodInvoker)delegate { Peek(show); }); }

        void Peek(bool show)
        {
            bool visible = window != null && window.Visible && window.WindowState != FormWindowState.Minimized;
            if (show)
            {
                if (peeking) return;
                peeking = true;
                shownBeforePeek = visible;
                if (!visible) ShowWindow();
            }
            else
            {
                if (!peeking) return;
                peeking = false;
                if (!shownBeforePeek && window != null) window.Hide();
            }
        }

        // Docked (no taskbar button), the tray icon is the window's button: a click shows it or hides it.
        // Otherwise a click brings the window forward, as before.
        void TrayClick()
        {
            if (window != null && window.Visible && window.WindowState != FormWindowState.Minimized && window.Docked)
                window.Hide();
            else ShowWindow();
        }

        void ShowWindow()
        {
            if (window == null) CreateWindow();
            if (window.WindowState == FormWindowState.Minimized) window.WindowState = FormWindowState.Normal;
            window.Show();
            window.Activate();
        }

        void CreateWindow()
        {
            window = new FramedWindow();
            window.Text = "ADHD Player";
            window.Icon = tray.Icon;
            // First launch: a narrow full-height column at the right edge, like a compact desktop music player.
            // After that the window opens where it was left.
            window.Restore(WindowFile);
            // The volume strip at the bottom is the exe's own (#425): the page is told below not to draw its own.
            volume = new VolumeStrip(Look.Bar, Look.Seam);
            volume.Dock = DockStyle.Bottom;
            window.Controls.Add(volume);
            page = new WebView2();
            page.Dock = DockStyle.Fill;
            page.DefaultBackgroundColor = Color.FromArgb(10, 10, 10);
            window.Controls.Add(page);
            page.BringToFront();   // docked last, so it fills what the title bar and the volume strip leave
            // Closing the window hides it: the music keeps playing. Quit is in the tray menu.
            window.FormClosing += delegate(object s, FormClosingEventArgs e)
            {
                window.Save(WindowFile);
                if (!quitting && e.CloseReason == CloseReason.UserClosing) { e.Cancel = true; window.Hide(); }
            };
            window.Shown += delegate { volume.Start(); OpenPage(); };
            window.CreateControl();
        }

        public const string NativeVolumeScript = "window.ADHD_NATIVE_VOLUME = true;";

        // A key command from keys.py (KeyCommands.cs): to the player page as a web message, only while the player's
        // own page is open (not the start messages, nor a page of another site). True when the page was handed it.
        bool PostKeyCommand(string json)
        {
            var core = page == null ? null : page.CoreWebView2;
            if (core == null || !(core.Source ?? "").StartsWith(Program.PlayerUrl, StringComparison.OrdinalIgnoreCase)) return false;
            core.PostWebMessageAsJson(json);
            return true;
        }

        // The window's view (#564): auto, timeline or playlist, kept in player\state\display-mode.txt. The page reads it
        // before its scripts run (window.ADHD_DISPLAY_MODE) and gets a change as a web message; an older page ignores both.
        static readonly string[] DisplayModes = { "auto", "timeline", "playlist" };
        static string DisplayFile { get { return Path.Combine(Path.Combine(Program.Root, "state"), "display-mode.txt"); } }
        static string DisplayMode
        {
            get
            {
                try
                {
                    string mode = File.Exists(DisplayFile) ? File.ReadAllText(DisplayFile).Trim() : "";
                    return Array.IndexOf(DisplayModes, mode) >= 0 ? mode : "auto";
                }
                catch { return "auto"; }
            }
            set
            {
                try { Directory.CreateDirectory(Path.GetDirectoryName(DisplayFile)); File.WriteAllText(DisplayFile, value); }
                catch (Exception ex) { Program.Log("display mode " + ex.Message); }
            }
        }
        static string DisplayScript(string mode) { return "window.ADHD_DISPLAY_MODE = \"" + mode + "\";"; }
        string displayScriptId;

        async void SetDisplayMode(string mode)
        {
            DisplayMode = mode;
            var core = page == null ? null : page.CoreWebView2;
            if (core == null) return;
            try
            {
                if (displayScriptId != null) core.RemoveScriptToExecuteOnDocumentCreated(displayScriptId);
                displayScriptId = await core.AddScriptToExecuteOnDocumentCreatedAsync(DisplayScript(mode));
            }
            catch (Exception ex) { Program.Log("display mode " + ex.Message); }
            PostKeyCommand("{\"via\":\"window\",\"cmd\":\"display\",\"mode\":\"" + mode + "\"}");
        }

        static string WindowFile { get { return Path.Combine(Path.Combine(Program.Home, "player"), "window.txt"); } }

        async void OpenPage()
        {
            try
            {
                CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(Program.Runtime, "webview2"));
                var options = new CoreWebView2EnvironmentOptions("--autoplay-policy=no-user-gesture-required");
                string profile = Path.Combine(Path.Combine(Program.Home, "player"), "webview");
                var env = await CoreWebView2Environment.CreateAsync(null, profile, options);
                await page.EnsureCoreWebView2Async(env);
                var core = page.CoreWebView2;
                core.Settings.IsStatusBarEnabled = false;
                // Before any page script runs: this exe draws the volume strip itself, so the page keeps its own hidden
                // (player.html renderVolume, #425). An older exe does not say it, and its page draws the strip as before.
                await core.AddScriptToExecuteOnDocumentCreatedAsync(NativeVolumeScript);
                displayScriptId = await core.AddScriptToExecuteOnDocumentCreatedAsync(DisplayScript(DisplayMode));
                // The bar shows the page's title: the track that plays.
                core.DocumentTitleChanged += delegate
                {
                    window.Bar.Title = core.DocumentTitle;
                    window.Text = window.Bar.Title;
                    UpdateTrayText();
                };
                // Links to other sites open in the normal browser, never inside the player window.
                core.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e)
                {
                    e.Handled = true;
                    OpenOutside(e.Uri);
                };
                core.NavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
                {
                    if (e.Uri.StartsWith(Program.PlayerUrl, StringComparison.OrdinalIgnoreCase) || e.Uri.StartsWith("data:")) return;
                    e.Cancel = true;
                    OpenOutside(e.Uri);
                };
                core.NavigateToString(Message("Starting the player…<br><small>The first start takes your data from the old player folder: a few minutes.</small>"));
                // A first launch downloads Python and its packages (Runtime.cs): the window says what is going on.
                Action step = delegate { invoker.BeginInvoke((MethodInvoker)delegate { ShowStep(core); }); };
                PythonRuntime.Changed += step;
                bool ready = false;
                try
                {
                    for (int attempt = 0; attempt < 20 && !ready; attempt++)
                    {
                        ready = await System.Threading.Tasks.Task.Run(() => Program.EnsureWorker(TimeSpan.FromSeconds(120)));
                        if (ready || PythonRuntime.Present) break;
                        // No Python and the download failed: usually no internet yet. Keep trying while the window is open.
                        core.NavigateToString(Message("Не удалось скачать Python для плеера.<br><small>Нужен интернет: python.org и pypi.org. " +
                                                      "Попробую снова через 30 секунд.<br>" + WebUtility.HtmlEncode(PythonRuntime.Failure) +
                                                      "<br>Log: " + WebUtility.HtmlEncode(Program.LogPath) + "</small>"));
                        await System.Threading.Tasks.Task.Delay(30000);
                    }
                }
                finally { PythonRuntime.Changed -= step; }
                // With Python there, a worker that has not answered yet is still starting (a long start, or one that
                // autostart began): the window keeps waiting and opens the player when it answers (issue #294).
                if (!ready && PythonRuntime.Present)
                {
                    core.NavigateToString(Message("Waiting for the player…<br><small>It is taking longer than usual; the player opens " +
                                                  "as soon as it answers.<br>Log: " + WebUtility.HtmlEncode(Program.LogPath) + "</small>"));
                    Program.Log("the window keeps waiting for the worker");
                    ready = await System.Threading.Tasks.Task.Run(() => WorkerStart.KeepWaiting(Program.Ping, delegate { return quitting; },
                                                                                               delegate(int ms) { Thread.Sleep(ms); }));
                    if (ready) Program.Log("worker answers: opening the player");
                }
                if (ready) core.Navigate(Program.PlayerUrl);
                else if (!PythonRuntime.Present) core.NavigateToString(Message("The local player did not start.<br><small>Log: " +
                                                                               WebUtility.HtmlEncode(Program.LogPath) + "</small>"));
            }
            catch (Exception ex)
            {
                Program.Log("window " + ex);
                MessageBox.Show(window, "The player window could not open (is Microsoft Edge WebView2 installed?)\n\n" +
                                ex.Message, "ADHD Player");
            }
        }

        // The step of a first launch, written into the page that is already shown (no reload, no flicker).
        static void ShowStep(CoreWebView2 core)
        {
            string step = PythonRuntime.Step;
            if (step == "") return;
            string html = "Первый запуск: готовлю плеер<br><small>" + WebUtility.HtmlEncode(step) +
                          "</small><br><small>Нужен интернет. Это один раз, около минуты.</small>";
            try { core.ExecuteScriptAsync("document.body.innerHTML = " + new System.Web.Script.Serialization.JavaScriptSerializer().Serialize(html)); }
            catch (Exception ex) { Program.Log("step " + ex.Message); }
        }

        static string Message(string html)
        {
            return "<body style=\"background:#0a0a0a;color:#bbb;font:14px system-ui;padding:24px\">" + html + "</body>";
        }

        static void OpenOutside(string uri)
        {
            if (uri.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || uri.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
                Process.Start(new ProcessStartInfo(uri) { UseShellExecute = true });
        }

        // Quit closes the window and the tray. The worker keeps preparing music in the background, as it does
        // without the app; the next launch shows it again.
        void Quit()
        {
            quitting = true;
            // An exe update that is downloading stops and deletes its part file (issue #106), and one that has its file
            // is not swapped in: the listener quit, no new window may open. Wait a moment for that; whatever is left
            // then is removed at the next start.
            if (SelfUpdate.Busy)
            {
                SelfUpdate.Cancel();
                for (int waited = 0; waited < 30 && SelfUpdate.Busy; waited++) Thread.Sleep(100);
            }
            // A new exe downloaded quietly takes this one's place now, so the next start is the new one (#485). After a
            // swap by the menu or by aggressive updates (which quits through here) there is nothing left to swap.
            SelfUpdate.SwapStaged(false);
            tray.Visible = false;
            if (window != null) window.Close();
            Context.ExitThread();
        }
    }
}
