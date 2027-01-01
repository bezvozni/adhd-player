// The player window's own frame: no Windows title bar, our own slim dark one with our own buttons, in the spirit of
// a compact desktop music player (a thin strip, small glyphs, the window docked to the screen edge).
//
// The window stays a normal resizable Windows window underneath (WS_THICKFRAME + WS_CAPTION), so Aero Snap, Win+arrows,
// the minimize animation and the taskbar keep working: WM_NCCALCSIZE only hands the whole window to the client area,
// a 4 px strip around the page answers WM_NCHITTEST as the resize edges, and dragging the bar runs Windows' own move
// loop (WM_NCLBUTTONDOWN + HTCAPTION).
//
// Docked, the window has no taskbar button: it lives in the tray, and a tray click shows or hides it. Resized or moved
// to anything else, it is a normal window with its taskbar button again (ITaskbarList, Windows' own API).
//
// Buttons, right to left: close (hides; the music keeps playing), maximize/restore, minimize, dock right.
// "Dock right" makes the window a narrow full-height column at the right edge of the screen; pressed again it goes
// back to where it was. The first launch opens docked; after that the window reopens where it was left
// (player\window.txt).
//
// Left of the buttons: the update pill (2026-12-08: the title bar shows that an update is
// available and offers to install it). It reads the worker's /api/update every 10 s: "✓ <commit>" when the player is current, a red
// "↑ Обновить · N" when main is ahead. A click opens the menu: what is new, update now, check now, and the auto-update
// settings (web part; worker logic, restarted between tracks; the exe itself), and "Войти через GitHub" when the exe
// has no token yet (GitHubLogin.cs).
//
// C# 5 only (the csc.exe that ships with Windows).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace AdhdPlayer
{
    static class Look
    {
        public static readonly Color Bar = Color.FromArgb(22, 22, 24);
        public static readonly Color Edge = Color.FromArgb(38, 38, 42);
        // The seam where the exe's own parts (the title bar, the volume strip) meet the page, so the listener sees where
        // the web part of the window begins and ends (the owner, 2026-12-31, #425).
        public static readonly Color Seam = Color.FromArgb(70, 70, 78);
        public static readonly Color Text = Color.FromArgb(178, 178, 184);
        public static readonly Color Dim = Color.FromArgb(110, 110, 118);
        public static readonly Color Hover = Color.FromArgb(46, 46, 52);
        public static readonly Color Accent = Color.FromArgb(214, 32, 56);   // the player's red
        public static readonly Color CloseHover = Color.FromArgb(196, 43, 28);
        public const int BarHeight = 28;
        public const int Border = 4;
        public const int DockWidth = 400;
    }

    sealed class FramedWindow : Form
    {
        const int WM_NCCALCSIZE = 0x0083, WM_NCHITTEST = 0x0084;
        const int HTCLIENT = 1, HTLEFT = 10, HTRIGHT = 11, HTTOP = 12, HTTOPLEFT = 13, HTTOPRIGHT = 14,
                  HTBOTTOM = 15, HTBOTTOMLEFT = 16, HTBOTTOMRIGHT = 17;

        public readonly TitleBar Bar;
        Rectangle undocked = Rectangle.Empty;   // where "dock right" returns to

        public FramedWindow()
        {
            FormBorderStyle = FormBorderStyle.Sizable;
            BackColor = Look.Edge;
            MinimumSize = new Size(260, 160);
            Bar = new TitleBar(this);
            Bar.Dock = DockStyle.Top;
            Controls.Add(Bar);
            Padding = new Padding(Look.Border);
        }

        public bool Docked
        {
            get
            {
                if (WindowState != FormWindowState.Normal) return false;
                var area = Screen.FromControl(this).WorkingArea;
                return Bounds.Right == area.Right && Bounds.Top == area.Top && Bounds.Height == area.Height &&
                       Bounds.Width == Math.Min(Look.DockWidth, area.Width);
            }
        }

        public void ToggleDock()
        {
            if (Docked && !undocked.IsEmpty) { Bounds = undocked; return; }
            if (WindowState != FormWindowState.Normal) WindowState = FormWindowState.Normal;
            undocked = Bounds;
            DockRight(Screen.FromControl(this));
        }

        public void DockRight(Screen screen)
        {
            var area = screen.WorkingArea;
            int width = Math.Min(Look.DockWidth, area.Width);
            Bounds = new Rectangle(area.Right - width, area.Top, width, area.Height);
        }

        public void ToggleMaximize()
        {
            WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            // Maximized, the frame strip would only waste pixels at the screen edges.
            Padding = WindowState == FormWindowState.Maximized ? new Padding(0) : new Padding(Look.Border);
            if (Bar != null) Bar.Invalidate();
            UpdateTaskbar();
        }

        protected override void OnMove(EventArgs e) { base.OnMove(e); UpdateTaskbar(); }

        protected override void OnVisibleChanged(EventArgs e)
        {
            base.OnVisibleChanged(e);
            // Showing a window gives it its taskbar button back: take it away again once the show is done.
            onTaskbar = true;
            if (Visible && IsHandleCreated) BeginInvoke((MethodInvoker)UpdateTaskbar);
        }

        // The owner 2026-12-08: docked like a compact desktop player, the window lives in the tray only (no taskbar button;
        // a tray click shows or hides it). Any other size or place: a normal window with its taskbar button.
        // ITaskbarList is Windows' own API for this; toggling Form.ShowInTaskbar would recreate the window and the page.
        bool onTaskbar = true;

        public void UpdateTaskbar()
        {
            if (!IsHandleCreated || !Visible) return;
            bool want = !Docked;
            if (want == onTaskbar) return;
            try
            {
                var list = (ITaskbarList)new TaskbarList();
                list.HrInit();
                if (want) list.AddTab(Handle); else list.DeleteTab(Handle);
                onTaskbar = want;
            }
            catch (Exception ex) { Program.Log("taskbar " + ex.Message); }
        }

        [ComImport, Guid("56FDF342-FD6D-11d0-958A-006097C9A090"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface ITaskbarList
        {
            void HrInit();
            void AddTab(IntPtr hwnd);
            void DeleteTab(IntPtr hwnd);
            void ActivateTab(IntPtr hwnd);
            void SetActiveAlt(IntPtr hwnd);
        }

        [ComImport, Guid("56FDF344-FD6D-11d0-958A-006097C9A090"), ClassInterface(ClassInterfaceType.None)]
        class TaskbarList { }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                // The whole window is client area. Maximized, Windows sizes the window past the screen by the frame
                // width, so pull the client back to the monitor's working area.
                if (WindowState == FormWindowState.Maximized)
                {
                    var p = (NcCalcSizeParams)Marshal.PtrToStructure(m.LParam, typeof(NcCalcSizeParams));
                    var area = Screen.FromHandle(Handle).WorkingArea;
                    p.Rect0 = new Rect { Left = area.Left, Top = area.Top, Right = area.Right, Bottom = area.Bottom };
                    Marshal.StructureToPtr(p, m.LParam, false);
                }
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == WM_NCHITTEST)
            {
                base.WndProc(ref m);
                if (WindowState != FormWindowState.Normal || (int)m.Result != HTCLIENT) return;
                var at = PointToClient(new Point(unchecked((short)(long)m.LParam), unchecked((short)((long)m.LParam >> 16))));
                int edge = Look.Border + 2;
                bool left = at.X < edge, right = at.X >= ClientSize.Width - edge;
                bool top = at.Y < edge, bottom = at.Y >= ClientSize.Height - edge;
                int hit = top ? (left ? HTTOPLEFT : right ? HTTOPRIGHT : HTTOP)
                        : bottom ? (left ? HTBOTTOMLEFT : right ? HTBOTTOMRIGHT : HTBOTTOM)
                        : left ? HTLEFT : right ? HTRIGHT : HTCLIENT;
                m.Result = (IntPtr)hit;
                return;
            }
            base.WndProc(ref m);
        }

        // player\window.txt: "x,y,width,height,maximized". Missing or off every screen: open docked right.
        public void Restore(string file)
        {
            StartPosition = FormStartPosition.Manual;
            try
            {
                if (File.Exists(file))
                {
                    var parts = File.ReadAllText(file).Trim().Split(',');
                    var box = new Rectangle(int.Parse(parts[0], CultureInfo.InvariantCulture), int.Parse(parts[1], CultureInfo.InvariantCulture),
                                            int.Parse(parts[2], CultureInfo.InvariantCulture), int.Parse(parts[3], CultureInfo.InvariantCulture));
                    foreach (var screen in Screen.AllScreens)
                        if (screen.WorkingArea.IntersectsWith(box) && box.Width >= MinimumSize.Width && box.Height >= MinimumSize.Height)
                        {
                            Bounds = box;
                            if (parts.Length > 4 && parts[4] == "1") WindowState = FormWindowState.Maximized;
                            return;
                        }
                }
            }
            catch (Exception ex) { Program.Log("window.txt " + ex.Message); }
            DockRight(Screen.PrimaryScreen);
        }

        public void Save(string file)
        {
            try
            {
                var box = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                File.WriteAllText(file, string.Join(",", box.X, box.Y, box.Width, box.Height,
                                                    WindowState == FormWindowState.Maximized ? 1 : 0));
            }
            catch (Exception ex) { Program.Log("window.txt " + ex.Message); }
        }

        [StructLayout(LayoutKind.Sequential)]
        struct Rect { public int Left, Top, Right, Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        struct NcCalcSizeParams { public Rect Rect0, Rect1, Rect2; public IntPtr Pos; }
    }

    // The worker's update state (updates.py), fetched off the UI thread.
    sealed class UpdateFeed
    {
        const string Url = Program.PlayerUrl + "api/update";
        readonly Control ui;
        readonly System.Threading.Timer timer;
        public Dictionary<string, object> State;   // null: the worker is down or too old to know /api/update
        public event EventHandler Changed;

        public UpdateFeed(Control ui)
        {
            this.ui = ui;
            timer = new System.Threading.Timer(delegate { Fetch(null); }, null, 3000, 10000);
        }

        public void Send(string json) { ThreadPool.QueueUserWorkItem(delegate { Fetch(json); }); }

        void Fetch(string body)
        {
            Dictionary<string, object> data = null;
            try
            {
                using (var web = new WebClient())
                {
                    web.Encoding = Encoding.UTF8;
                    string text;
                    if (body == null) text = web.DownloadString(Url);
                    else
                    {
                        web.Headers[HttpRequestHeader.ContentType] = "application/json";
                        text = web.UploadString(Url, body);
                    }
                    data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(text);
                }
            }
            catch (Exception) { data = null; }
            if (!ui.IsHandleCreated) return;
            try
            {
                ui.BeginInvoke((MethodInvoker)delegate
                {
                    State = data;
                    if (Changed != null) Changed(this, EventArgs.Empty);
                });
            }
            catch (InvalidOperationException) { }
        }

        public string Text(string key)
        {
            object v;
            return State != null && State.TryGetValue(key, out v) && v != null ? Convert.ToString(v, CultureInfo.InvariantCulture) : "";
        }

        // The worker's "versions" (#444): {"page": {"sha", "at"}, "worker": {"sha", "at"}}, or null from an older worker.
        public Dictionary<string, object> Versions()
        {
            object v;
            return State != null && State.TryGetValue("versions", out v) ? v as Dictionary<string, object> : null;
        }

        public int Number(string key)
        {
            int n;
            return int.TryParse(Text(key), out n) ? n : 0;
        }

        public bool Setting(string key)
        {
            object all, v;
            if (State == null || !State.TryGetValue("settings", out all)) return false;
            var map = all as Dictionary<string, object>;
            return map != null && map.TryGetValue(key, out v) && v is bool && (bool)v;
        }

        public List<string> List(string key)
        {
            var list = new List<string>();
            object v;
            if (State != null && State.TryGetValue(key, out v) && v is IEnumerable && !(v is string))
                foreach (var item in (IEnumerable)v) list.Add(Convert.ToString(item, CultureInfo.InvariantCulture));
            return list;
        }
    }

    // What the title-bar pill and the tray menu share: the worker's update state, the exe self-update, the update menu.
    static class Updates
    {
        public static UpdateFeed Feed;
        public static event EventHandler Changed;
        static Control ui;
        static Action quit;
        static System.Threading.Timer exeCheck;
        static double seenBoundary;           // the worker's last track boundary already seen
        static string cancelledTag = "";      // the release whose download the listener cancelled: not again by itself
        static long exeCheckedAt;             // the last ask of GitHub Releases, DateTime.UtcNow.Ticks (Interlocked)
        static int exeChecking;               // 1 while one asks (Interlocked): the timer and the feed never ask twice
        static string failedTag = "";         // the release whose last automatic swap failed, and when (UI thread)
        static DateTime failedAt;
        static readonly TimeSpan FailedWait = TimeSpan.FromMinutes(10);

        // The cancelled release is kept across restarts: the autostart at the next login must not download it again.
        static string CancelledFile { get { return Path.Combine(Path.Combine(Program.Root, "state"), "exe-cancelled.txt"); } }

        public static void Start(Control owner, Action quitForUpdate)
        {
            ui = owner;
            quit = quitForUpdate;
            try { if (File.Exists(CancelledFile)) cancelledTag = File.ReadAllText(CancelledFile).Trim(); }
            catch (Exception) { }
            SelfUpdate.ReadStaged();
            Feed = new UpdateFeed(owner);
            Feed.Changed += delegate { CheckExeOften(); AutoExe(); Raise(); };
            // The exe itself: ask GitHub Releases at start and every 30 minutes (every minute with aggressive updates).
            exeCheck = new System.Threading.Timer(delegate { CheckExe(); }, null, 15000, 30 * 60 * 1000);
        }

        static void Raise() { if (Changed != null) Changed(null, EventArgs.Empty); }

        static void Later(Action action)
        {
            try { if (ui != null && ui.IsHandleCreated) ui.BeginInvoke((MethodInvoker)delegate { action(); }); }
            catch (InvalidOperationException) { }
        }

        static void CheckExe()
        {
            // Not while an exe downloads: a new answer would change the size and digest the download is checked against.
            if (SelfUpdate.Busy || Interlocked.CompareExchange(ref exeChecking, 1, 0) != 0) return;
            Interlocked.Exchange(ref exeCheckedAt, DateTime.UtcNow.Ticks);
            try { SelfUpdate.Check(); }
            finally { Interlocked.Exchange(ref exeChecking, 0); }
            Later(delegate { AutoExe(); Raise(); });
        }

        // «Агрессивные обновления» (#444): the worker's answer comes every 10 s; ask GitHub Releases once a minute.
        static void CheckExeOften()
        {
            long last = Interlocked.Read(ref exeCheckedAt);
            if (Feed.Setting("aggressive") && !SelfUpdate.Busy && Interlocked.CompareExchange(ref exeChecking, 0, 0) == 0 &&
                DateTime.UtcNow.Ticks - last > TimeSpan.FromSeconds(60).Ticks)
                ThreadPool.QueueUserWorkItem(delegate { CheckExe(); });
        }

        // "Автообновление exe": swap right after a track ends or is skipped (the worker reports that moment), so the
        // short pause while the window reopens falls between tracks. «Агрессивные обновления» (#444): at once, mid-track
        // too, whatever auto_exe says. Otherwise (#485) the new exe is downloaded quietly and swapped in when the listener
        // quits or at the next start, so the music is never cut for it. A release the listener cancelled stays cancelled.
        static void AutoExe()
        {
            double boundary;
            double.TryParse(Feed.Text("boundary_at"), NumberStyles.Float, CultureInfo.InvariantCulture, out boundary);
            bool fresh = boundary > seenBoundary && seenBoundary > 0;
            if (boundary > 0) seenBoundary = Math.Max(seenBoundary, boundary);
            bool now = Feed.Setting("aggressive") || (fresh && Feed.Setting("auto_exe"));
            // A swap of this release that failed is not tried again by itself for FailedWait (a download that does not
            // match, a locked old exe): an automatic retry every 10 s would download it again and again.
            bool failedLately = SelfUpdate.LatestTag == failedTag && DateTime.UtcNow - failedAt < FailedWait;
            if (failedLately || !SelfUpdate.Available || SelfUpdate.Busy || SelfUpdate.LatestTag == cancelledTag) return;
            if (now) ApplyExe();
            else if (SelfUpdate.Staged != SelfUpdate.LatestTag) StageExe();
        }

        // A new exe the listener should hear of: only with «Агрессивные обновления» on, or a release they cancelled. Without
        // the box it downloads quietly and waits for the next quit or start (#485), also through a failed try's wait.
        public static bool ExeNews()
        {
            return SelfUpdate.Available && SelfUpdate.Staged != SelfUpdate.LatestTag && !(SelfUpdate.Busy && SelfUpdate.Quiet) &&
                   (Feed != null && Feed.Setting("aggressive") || SelfUpdate.LatestTag == cancelledTag);
        }

        // Quietly (#485): download and check the new exe for the next quit or start; the running exe stays as it is.
        static void StageExe()
        {
            string tag = SelfUpdate.LatestTag;
            ThreadPool.QueueUserWorkItem(delegate
            {
                bool ok = SelfUpdate.Stage();
                bool failed = !ok && !Download.Cancelled && SelfUpdate.Error != "";   // a cancel is no failure
                Later(delegate
                {
                    if (failed) { failedTag = tag; failedAt = DateTime.UtcNow; }
                    Raise();
                });
            });
        }

        // One line of the versions the menu shows: a short commit and when it began, local time.
        static string VersionText(Dictionary<string, object> versions, string part)
        {
            object v;
            var one = versions != null && versions.TryGetValue(part, out v) ? v as Dictionary<string, object> : null;
            if (one == null || !one.TryGetValue("sha", out v) || Convert.ToString(v) == "") return "?";
            string text = Convert.ToString(v, CultureInfo.InvariantCulture);
            double at;
            if (one.TryGetValue("at", out v) && v != null &&
                double.TryParse(Convert.ToString(v, CultureInfo.InvariantCulture), NumberStyles.Float, CultureInfo.InvariantCulture, out at) &&
                at > 0 && at < 253402300799)   // seconds up to the year 9999: AddSeconds throws past it
            {
                DateTime when = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(at).ToLocalTime();
                text += "  ·  с " + when.ToString(when.Date == DateTime.Today ? "HH:mm" : "dd.MM HH:mm", CultureInfo.InvariantCulture);
            }
            return text;
        }

        public static void ApplyExe()
        {
            Raise();
            // While it downloads, the pill and the menu show the megabytes: repaint them once a second.
            var ticks = new System.Threading.Timer(delegate { Later(Raise); }, null, 1000, 1000);
            string tag = SelfUpdate.LatestTag;
            ThreadPool.QueueUserWorkItem(delegate
            {
                bool ok = false;
                try { ok = SelfUpdate.Apply(delegate { Later(delegate { if (quit != null) quit(); }); }); }
                finally { ticks.Dispose(); }
                bool failed = !ok && !Download.Cancelled && SelfUpdate.Error != "";   // a cancel is no failure
                Later(delegate
                {
                    if (failed) { failedTag = tag; failedAt = DateTime.UtcNow; }
                    Raise();
                });
            });
        }

        // The menu's cancel item: the download stops and its part file is deleted. Automatic updates leave this
        // release alone; "Обновить exe сейчас" or a newer release starts again.
        static void CancelExe()
        {
            cancelledTag = SelfUpdate.LatestTag;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(CancelledFile));
                File.WriteAllText(CancelledFile, cancelledTag);
            }
            catch (Exception) { }
            SelfUpdate.Cancel();
            Raise();
        }

        public static void CheckNow()
        {
            Feed.Send("{\"action\":\"check\"}");
            // Not while a download runs: a newer answer would replace the size and digest it is checked against.
            if (SelfUpdate.Busy) { Raise(); return; }
            ThreadPool.QueueUserWorkItem(delegate { SelfUpdate.Check(); Later(Raise); });
        }

        public static void SignIn(IWin32Window owner)
        {
            var form = new GitHubLoginForm(CheckNow);
            if (owner != null) form.Show(owner); else form.Show();
        }

        // The update menu: in the pill's drop-down and in the tray's "Обновления".
        public static void Fill(ToolStripItemCollection items, IWin32Window owner)
        {
            Action<string, bool> info = delegate(string text, bool bold)
            {
                var item = items.Add(text);
                item.Enabled = false;
                if (bold) item.Font = new Font(item.Font, FontStyle.Bold);
            };
            if (Feed.State == null) { info("Воркер не отвечает", false); return; }
            string mode = Feed.Text("mode");
            info("Сейчас: " + (Feed.Text("current") == "" ? "?" : Feed.Text("current")) +
                 (Feed.Text("latest") != "" ? "   ·   main: " + Feed.Text("latest") : "") +
                 (mode == "git" ? "   (git)" : mode == "token" ? "   (токен)" : ""), false);
            int behind = Feed.Number("behind");
            if (behind > 0)
            {
                var now = items.Add("Обновить сейчас (" + behind + ")");
                now.Font = new Font(now.Font, FontStyle.Bold);
                now.Click += delegate { Feed.Send("{\"action\":\"apply\"}"); };
                foreach (var subject in Feed.List("subjects")) info("   • " + (subject.Length > 70 ? subject.Substring(0, 69) + "…" : subject), false);
                if (Feed.Text("restart") == "True") info("   воркер перезапустится, музыка прервётся на пару секунд", false);
                if (Feed.Text("waiting") == "True") info("   применится после текущего трека", false);
            }
            else info("Обновлений нет", false);
            if (Feed.Text("error") != "") info(Feed.Text("error"), false);
            var versions = Feed.Versions();
            if (versions != null)
            {
                info("Интерфейс: " + VersionText(versions, "page"), false);
                info("Воркер: " + VersionText(versions, "worker"), false);
            }
            info("exe: " + SelfUpdate.Current + (SelfUpdate.LatestTag != "" ? "   ·   последний: " + SelfUpdate.LatestTag : ""), false);
            if (SelfUpdate.Busy && Download.Cancelled) info("Отменяю обновление exe…", false);
            else if (SelfUpdate.Busy)
            {
                string got = Download.Megabytes();
                info("Скачиваю exe" + (got != "" ? ": " + got : "…"), false);
                items.Add("Отменить обновление exe").Click += delegate { CancelExe(); };
            }
            else if (SelfUpdate.Available && SelfUpdate.Staged == SelfUpdate.LatestTag)
                info("Новый exe скачан: встанет при выходе или при следующем запуске", false);
            else if (SelfUpdate.Available)
            {
                var exeNow = items.Add("Обновить exe сейчас (окно откроется заново)");
                exeNow.Font = new Font(exeNow.Font, FontStyle.Bold);
                exeNow.Click += delegate { ApplyExe(); };
            }
            if (SelfUpdate.Error != "") info(SelfUpdate.Error, false);
            if (mode == "none" || (mode == "token" && GitHubLogin.SignedIn()))
            {
                if (GitHubLogin.SignedIn())
                    items.Add("GitHub: вход выполнен · Выйти").Click += delegate { GitHubLogin.SignOut(); CheckNow(); };
                else
                {
                    var login = items.Add("Войти через GitHub (для обновлений)");
                    login.Font = new Font(login.Font, FontStyle.Bold);
                    login.Click += delegate { SignIn(owner); };
                }
            }
            items.Add("Проверить обновления").Click += delegate { CheckNow(); };
            items.Add(new ToolStripSeparator());
            AddSetting(items, "Автообновление интерфейса (веб)", "auto_web");
            AddSetting(items, "Автообновление логики (перезапуск между треками)", "auto_core");
            AddSetting(items, "Автообновление exe из Releases (между треками)", "auto_exe");
            AddSetting(items, "Агрессивные обновления (сразу, даже посреди трека)", "aggressive");
        }

        static void AddSetting(ToolStripItemCollection items, string text, string key)
        {
            var item = new ToolStripMenuItem(text);
            item.Checked = Feed.Setting(key);
            item.Click += delegate
            {
                Feed.Send("{\"settings\":{\"" + key + "\":" + (item.Checked ? "false" : "true") + "}}");
            };
            items.Add(item);
        }
    }

    sealed class TitleBar : Control
    {
        const int WM_NCLBUTTONDOWN = 0x00A1, HTCAPTION = 2;
        [DllImport("user32.dll")] static extern bool ReleaseCapture();
        [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hwnd, int msg, IntPtr wparam, IntPtr lparam);

        enum Button { None, Dock, Minimize, Maximize, Close }

        readonly FramedWindow window;
        Button hover = Button.None, pressed = Button.None;
        int lastDown;
        string title = "ADHD Player";
        UpdateFeed feed { get { return Updates.Feed; } }
        bool pillHover;

        public TitleBar(FramedWindow window)
        {
            this.window = window;
            Height = Look.BarHeight;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint |
                     ControlStyles.ResizeRedraw, true);
            Font = new Font("Segoe UI", 9f);
            BackColor = Look.Bar;
            Updates.Changed += delegate { if (IsHandleCreated) Invalidate(); };
        }

        // ---- update pill ----

        string PillText()
        {
            if (feed == null || feed.State == null) return "";
            string busy = feed.Text("busy");
            if (busy == "apply" || busy == "restart") return "Обновляю…";
            if (SelfUpdate.Busy && !SelfUpdate.Quiet)
            {
                if (Download.Cancelled) return "Отменяю обновление exe…";
                string got = Download.Megabytes();
                return got == "" ? "Обновляю exe…" : "Обновляю exe · " + got;
            }
            int behind = feed.Number("behind");
            if (behind > 0) return "↑ Обновить · " + behind;
            if (Updates.ExeNews()) return "↑ Новый exe";
            if (feed.Text("mode") == "none") return "⚠ Войти в GitHub";
            if (feed.Text("error") != "") return "⚠ обновления";
            string current = feed.Text("current");
            return current == "" ? "✓" : "✓ " + current;
        }

        bool PillLoud()
        {
            return feed != null && feed.State != null && (feed.Number("behind") > 0 || feed.Text("busy") != "" || Updates.ExeNews() ||
                                                          (SelfUpdate.Busy && !SelfUpdate.Quiet));
        }

        Rectangle Pill()
        {
            string text = PillText();
            if (text == "") return Rectangle.Empty;
            int width = TextRenderer.MeasureText(text, Font).Width + 14;
            return new Rectangle(Width - 4 * ButtonWidth - width - 8, 5, width, Height - 11);
        }

        void ShowUpdateMenu()
        {
            var menu = new ContextMenuStrip();
            menu.ShowImageMargin = false;
            menu.ShowCheckMargin = true;
            Updates.Fill(menu.Items, FindForm());
            var pill = Pill();
            menu.Show(this, new Point(Math.Max(0, pill.Right - menu.PreferredSize.Width), Height));
        }

        public string Title
        {
            get { return title; }
            set { title = string.IsNullOrEmpty(value) ? "ADHD Player" : value; Invalidate(); }
        }

        const int ButtonWidth = 40;

        Rectangle Slot(Button b)
        {
            int index = b == Button.Close ? 1 : b == Button.Maximize ? 2 : b == Button.Minimize ? 3 : 4;
            return new Rectangle(Width - index * ButtonWidth, 0, ButtonWidth, Height);
        }

        Button At(Point p)
        {
            foreach (Button b in new[] { Button.Close, Button.Maximize, Button.Minimize, Button.Dock })
                if (Slot(b).Contains(p)) return b;
            return Button.None;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            var now = At(e.Location);
            bool overPill = Pill().Contains(e.Location);
            if (now != hover || overPill != pillHover) { hover = now; pillHover = overPill; Invalidate(); }
            base.OnMouseMove(e);
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            hover = Button.None;
            pillHover = false;
            Invalidate();
            base.OnMouseLeave(e);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button != MouseButtons.Left) return;
            pressed = At(e.Location);
            if (pressed != Button.None) { Invalidate(); return; }
            if (Pill().Contains(e.Location)) { ShowUpdateMenu(); return; }
            int now = Environment.TickCount;
            if (now - lastDown <= SystemInformation.DoubleClickTime) { lastDown = 0; window.ToggleMaximize(); return; }
            lastDown = now;
            // Windows' own move loop: dragging to a screen edge snaps, dragging a maximized window restores it.
            ReleaseCapture();
            SendMessage(window.Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            var was = pressed;
            pressed = Button.None;
            Invalidate();
            if (was == Button.None || At(e.Location) != was) return;
            if (was == Button.Close) window.Close();
            // Docked there is no taskbar button to come back from: "minimize" hides to the tray.
            else if (was == Button.Minimize) { if (window.Docked) window.Hide(); else window.WindowState = FormWindowState.Minimized; }
            else if (was == Button.Maximize) window.ToggleMaximize();
            else if (was == Button.Dock) window.ToggleDock();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(Look.Bar);
            using (var line = new Pen(Look.Seam)) g.DrawLine(line, 0, Height - 1, Width, Height - 1);
            // Left: a small red mark and the window title (the track that plays, from the page's title).
            using (var mark = new SolidBrush(Look.Accent)) g.FillRectangle(mark, 10, Height / 2 - 4, 3, 9);
            var pill = Pill();
            int titleEnd = pill.IsEmpty ? Width - 4 * ButtonWidth - 8 : pill.Left - 8;
            var room = new Rectangle(20, 0, Math.Max(0, titleEnd - 20), Height - 1);
            TextRenderer.DrawText(g, title, Font, room, Look.Text,
                                  TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            if (!pill.IsEmpty)
            {
                bool loud = PillLoud();
                using (var fill = new SolidBrush(loud ? Look.Accent : pillHover ? Look.Hover : Look.Bar))
                    g.FillRectangle(fill, pill);
                if (!loud) using (var line = new Pen(Look.Edge)) g.DrawRectangle(line, pill.X, pill.Y, pill.Width - 1, pill.Height - 1);
                TextRenderer.DrawText(g, PillText(), Font, pill, loud ? Color.White : pillHover ? Look.Text : Look.Dim,
                                      TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter | TextFormatFlags.NoPrefix);
            }
            g.SmoothingMode = SmoothingMode.AntiAlias;
            foreach (Button b in new[] { Button.Dock, Button.Minimize, Button.Maximize, Button.Close }) DrawButton(g, b);
        }

        void DrawButton(Graphics g, Button b)
        {
            var slot = Slot(b);
            slot.Height -= 1;
            if (b == hover || b == pressed)
                using (var fill = new SolidBrush(b == Button.Close ? Look.CloseHover : Look.Hover)) g.FillRectangle(fill, slot);
            Color ink = b == hover ? Color.White : Look.Text;
            if (b == Button.Dock && window.Docked && b != hover) ink = Look.Accent;
            int cx = slot.X + slot.Width / 2, cy = slot.Y + slot.Height / 2;
            using (var pen = new Pen(ink, 1.2f))
            {
                if (b == Button.Close)
                {
                    g.DrawLine(pen, cx - 5, cy - 5, cx + 5, cy + 5);
                    g.DrawLine(pen, cx + 5, cy - 5, cx - 5, cy + 5);
                }
                else if (b == Button.Minimize) g.DrawLine(pen, cx - 5, cy + 0.5f, cx + 5, cy + 0.5f);
                else if (b == Button.Maximize)
                {
                    if (window.WindowState == FormWindowState.Maximized)
                    {
                        g.DrawRectangle(pen, cx - 5, cy - 3, 8, 8);
                        g.DrawLines(pen, new[] { new PointF(cx - 3, cy - 3), new PointF(cx - 3, cy - 5), new PointF(cx + 5, cy - 5),
                                                 new PointF(cx + 5, cy + 3), new PointF(cx + 3, cy + 3) });
                    }
                    else g.DrawRectangle(pen, cx - 5, cy - 5, 10, 10);
                }
                else
                {
                    // Dock right: a screen with its right column filled.
                    g.DrawRectangle(pen, cx - 6, cy - 5, 12, 10);
                    using (var fill = new SolidBrush(ink)) g.FillRectangle(fill, cx + 1, cy - 5, 5, 10);
                }
            }
        }
    }
}
