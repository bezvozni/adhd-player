// A prototype of the player's volume scale drawn by a native Windows window instead of the web page (issue #352).
//
// What Windows already ships draws it: WPF on the .NET Framework 4.8 that is part of Windows 10/11, compiled by the
// same in-box csc.exe (C# 5) that builds ADHDPlayer.exe. Nothing is downloaded or bundled for it.
//
// Two looks of one scale, each a loose XAML file next to this program (the look is code, kept in git; the program
// only moves the named parts):
//   osd.xaml    the on-screen display: shows over every window, near the bottom of the screen, when the volume key is
//               tapped or held, with the key's answer («Громче», «Тише», ...), then goes away by itself
//   strip.xaml  the same scale as a 16 px strip, for the bottom edge of the player window's native frame
// Both never take a click or the focus (the window is an indicator): WS_EX_TRANSPARENT | WS_EX_NOACTIVATE |
// WS_EX_TOOLWINDOW on a per-pixel transparent window. Edit a .xaml file while it runs and the look changes at once,
// without a restart (FileSystemWatcher + XamlReader.Load); the values it shows stay.
//
// What it draws (dev/volume-flow.md), every mark on one axis, the Windows slider's (VolumeState.Marks):
//   Windows part   windowsPct
//   heard part     windowsPct * 10^(gainDb/34.32)                (what is heard = Windows + the player's gain, in dB)
//   level mark     windowsPct * 10^((levelDb - windowsDb)/34.32) (the listener's own level), capped at 100
//   home mark      50 %                                          (where Windows returns to, volume/flow.py WINDOWS_HOME)
// 34.32 dB per tenfold is the generic Windows slider taper (about -10.3 dB at 50 %; tests/volume use it too).
// player.html renderVolume() uses 20 there (the gain as amplitude against the slider's percent), so its heard part
// shrinks while Windows returns to 50 % with the gain making up for it, though nothing sounds different;
// --page-formula shows that formula for comparison.
// Values move to their new place with a short exponential glide (about 0.1 s); the display fades in and out. Both
// are animations, which need the owner's agreement before they reach the player (AGENTS.md section 7): --no-motion
// shows every change at once.
//
// Modes:
//   VolumeScale.exe                  the demo: a synthetic scenario on a loop (taps, a hold, the return to 50 %)
//   VolumeScale.exe --live           reads the running worker's GET /api/volume/state (read-only long poll)
//   VolumeScale.exe --render DIR     renders the demo offscreen, frame by frame, to DIR\frame-00000.png (no window)
//   VolumeScale.exe --selftest DIR   on a real desktop: shows the display over a test window and checks that it never
//                                    takes the focus or a click and that a XAML edit applies live; writes screenshots
// Options: --no-motion, --page-formula, --compare (render: today's formula and one axis, one above the other),
//          --fps N, --seconds N, --scale N (render pixel density).
//
// C# 5 only (the csc.exe that ships with Windows). Synthetic data only; nothing here touches the player.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8", FrameworkDisplayName = ".NET Framework 4.8")]

namespace AdhdPlayer.Native
{
    // What the volume owner publishes (volume/owner.py _publish), the fields the scale needs.
    sealed class VolumeState
    {
        public double WindowsPct = double.NaN;
        public double WindowsDb = double.NaN;
        public double GainDb = double.NaN;     // null while the owner follows (no lead): then only the Windows part shows
        public double LevelDb = double.NaN;
        public bool Muted;
        public bool Sounding;
        public bool Holding;          // the owner's 'gesture' while the volume key is held

        public VolumeState Copy() { return (VolumeState)MemberwiseClone(); }

        public bool Known { get { return !double.IsNaN(WindowsPct) && !double.IsNaN(WindowsDb); } }

        // The marks as fractions of the scale's width, on ONE axis: the Windows volume slider's. Windows' slider is an
        // audio taper (about -10.3 dB at 50 %, so one dB moves it by the same share everywhere: Taper dB per tenfold),
        // so every mark is placed by its loudness in dB on that taper, measured from where Windows stands now:
        //   x(dB) = windowsPct * 10^((dB - windowsDb) / Taper)
        // The Windows part sits exactly at windowsPct; heard, the level and 50 % keep their place when Windows moves
        // and the gain makes up for it (the return to 50 %), which is what the scale has to show (#24).
        // pageFormula: today's web scale instead (player.html renderVolume: the gain and the level as amplitude,
        // 10^(dB/20), against the slider's percent), where heard and the level drift while Windows returns.
        public const double Taper = 34.32;   // the generic log taper the volume tests use (tests/volume/test_flow_invariants.py log_db)

        public void Marks(bool pageFormula, out double windows, out double heard, out double level)
        {
            windows = Clamp(WindowsPct / 100.0);
            double per = pageFormula ? 20.0 : Taper;
            heard = double.IsNaN(GainDb) ? double.NaN : Clamp(WindowsPct / 100.0 * Math.Pow(10, Math.Min(0, GainDb) / per));
            level = double.IsNaN(LevelDb) || !Known ? double.NaN : Clamp(WindowsPct / 100.0 * Math.Pow(10, (LevelDb - WindowsDb) / per));
        }

        public static double Clamp(double v) { return v < 0 ? 0 : v > 1 ? 1 : v; }
    }

    // The values on screen glide to the state's: an exponential approach, the same for every frame rate.
    sealed class Glide
    {
        public double Windows = double.NaN, Heard = double.NaN, Level = double.NaN;
        public bool Motion = true, PageFormula;
        const double TauMs = 90;

        public bool Step(VolumeState s, double dtMs)
        {
            double k = Motion ? 1 - Math.Exp(-dtMs / TauMs) : 1;
            bool moving = false;
            double windows, heard, level;
            s.Marks(PageFormula, out windows, out heard, out level);
            // An unknown value is not drawn; the first known one after it is shown at once, not glided from nothing.
            if (double.IsNaN(windows)) Windows = double.NaN;
            else Windows = double.IsNaN(Windows) ? windows : Toward(Windows, windows, k, ref moving);
            if (double.IsNaN(heard)) Heard = double.NaN;
            else Heard = double.IsNaN(Heard) ? heard : Toward(Heard, heard, k, ref moving);
            if (double.IsNaN(level)) Level = double.NaN;
            else Level = double.IsNaN(Level) ? level : Toward(Level, level, k, ref moving);
            return moving;
        }

        static double Toward(double now, double target, double k, ref bool moving)
        {
            double next = now + (target - now) * k;
            if (Math.Abs(target - next) < 0.0005) return target;
            moving = true;
            return next;
        }
    }

    // When the on-screen display shows: a key answer brings it, a hold keeps it, it leaves HoldMs after the last one.
    sealed class Presence
    {
        public double Opacity;
        public string Said = "";
        public bool Motion = true;
        public const double HoldMs = 1400, InMs = 120, OutMs = 320;
        double until = double.NegativeInfinity;
        bool holding;

        public void Poke(string said, double nowMs) { Said = said; until = nowMs + HoldMs; }
        public void Hold(bool on, double nowMs)
        {
            if (holding && !on) until = nowMs + HoldMs;
            holding = on;
        }

        public bool Step(double nowMs, double dtMs)
        {
            double target = holding || nowMs < until ? 1 : 0;
            double was = Opacity;
            if (!Motion) Opacity = target;
            else if (target > Opacity) Opacity = Math.Min(1, Opacity + dtMs / InMs);
            else Opacity = Math.Max(0, Opacity - dtMs / OutMs);
            return Opacity != was || target != Opacity || holding || nowMs < until;
        }
    }

    // A synthetic scenario: what the volume owner would publish, and what the keys would answer, second by second.
    // Windows' own curve is stood in for by dB = 34.32 * log10(percent / 100), about -10.3 dB at 50 %. An endpoint with
    // another curve (some are linear in dB) makes the marks drift a little while Windows moves; see the card's plan.
    static class Demo
    {
        public sealed class Beat
        {
            public double AtMs; public string Caption; public string Said; public bool? Holding; public Action<VolumeState> Change;
        }

        public const double LengthMs = 15000;

        public static double Db(double pct) { return 34.32 * Math.Log10(Math.Max(pct, 0.01) / 100.0); }

        public static VolumeState Start()
        {
            var s = new VolumeState();
            s.WindowsPct = 50; s.WindowsDb = Db(50); s.GainDb = -9; s.LevelDb = Db(50) - 3; s.Sounding = true;
            return s;
        }

        static void Tap(VolumeState s)
        {
            // R5: a third of what is left up to the level, the gain first, Windows for the rest.
            double heard = s.WindowsDb + s.GainDb, step = (s.LevelDb - heard) / 3;
            double gain = Math.Min(0, s.GainDb + step);
            double rest = step - (gain - s.GainDb);
            s.GainDb = gain;
            if (rest > 0) { s.WindowsDb += rest; s.WindowsPct = 100 * Math.Pow(10, s.WindowsDb / 34.32); }
        }

        static void Windows(VolumeState s, double pct, bool makeUp)
        {
            double was = s.WindowsDb;
            s.WindowsPct = pct; s.WindowsDb = Db(pct);
            if (makeUp) s.GainDb = Math.Min(0, s.GainDb - (s.WindowsDb - was));   // R4: the gain makes up the move
        }

        public static List<Beat> Script()
        {
            var b = new List<Beat>();
            Action<double, string, string, bool?, Action<VolumeState>> add = (at, caption, said, holding, change) =>
                b.Add(new Beat { AtMs = at, Caption = caption, Said = said, Holding = holding, Change = change });
            add(0, "Музыка играет. Шкалы на экране нет", null, null, null);
            add(900, "Тап левым Ctrl: громче, на треть до твоего уровня (белая черта)", "Громче", null, Tap);
            add(2000, "Ещё тап", "Громче", null, Tap);
            add(3100, "Ещё тап", "Громче", null, Tap);
            add(4600, "Левый Ctrl зажат: Windows тише, пока держишь", "Тише", true, null);
            for (int i = 1; i <= 8; i++)
            {
                int n = i;
                add(4600 + 90 * n, null, null, null, s => Windows(s, 50 - 2 * n, false));
            }
            add(5500, "Отпустил: шкала сама уходит", null, false, null);
            add(6300, null, null, null, s => { s.LevelDb = s.WindowsDb + s.GainDb; });   // R3: the lowering sets the level
            for (int i = 1; i <= 8; i++)
            {
                int n = i;
                add(8000 + 600 * n, i == 1 ? "Сама по себе Windows возвращается к 50 %, слышно столько же (в окне видно, на экране нет)" : null,
                    null, null, s => Windows(s, 34 + 2 * n, true));
            }
            add(13300, "Тап, когда музыка не играет", "Музыка не играет", null, s => { s.Sounding = false; });
            return b;
        }
    }

    // One look loaded from a XAML file: finds the named parts and moves them.
    sealed class Look
    {
        public readonly string Path;
        public FrameworkElement Root;
        FrameworkElement track, windows, heard, level, home;
        TextBlock said;
        public Exception Error;

        public Look(string path) { Path = path; Load(); }

        public bool Load()
        {
            try
            {
                FrameworkElement root;
                using (var file = File.Open(Path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                    root = (FrameworkElement)XamlReader.Load(file);
                // Look the parts up first and take the new look only when it has them: a file that parses but lacks a
                // part keeps the look that was there, as a file that does not parse does.
                var newTrack = root.FindName("Track") as FrameworkElement;
                var newWindows = root.FindName("Windows") as FrameworkElement;
                var newHeard = root.FindName("Heard") as FrameworkElement;
                if (newTrack == null || newWindows == null || newHeard == null)
                    throw new InvalidDataException(Path + ": the parts Track, Windows and Heard are required");
                Root = root;
                track = newTrack;
                windows = newWindows;
                heard = newHeard;
                level = root.FindName("Level") as FrameworkElement;
                home = root.FindName("Home") as FrameworkElement;
                said = root.FindName("Said") as TextBlock;
                Error = null;
                return true;
            }
            catch (Exception e)
            {
                Error = e;   // keep the look that was there; a half-saved file is read again on its next change
                return false;
            }
        }

        public void Show(Glide g, string text)
        {
            double width = track.ActualWidth;
            if (width <= 0) { track.UpdateLayout(); width = track.ActualWidth; }
            windows.Visibility = double.IsNaN(g.Windows) ? Visibility.Collapsed : Visibility.Visible;
            if (!double.IsNaN(g.Windows)) windows.Width = Math.Round(g.Windows * width, 2);
            heard.Visibility = double.IsNaN(g.Heard) ? Visibility.Collapsed : Visibility.Visible;
            if (!double.IsNaN(g.Heard)) heard.Width = Math.Round(g.Heard * width, 2);
            if (home != null) Canvas.SetLeft(home, 0.5 * width - home.Width / 2);
            if (level != null)
            {
                level.Visibility = double.IsNaN(g.Level) ? Visibility.Collapsed : Visibility.Visible;
                if (!double.IsNaN(g.Level)) Canvas.SetLeft(level, Math.Round(g.Level * width - level.Width / 2, 2));
            }
            if (said != null && text != null) said.Text = text;
        }
    }

    static class Win
    {
        public const int GWL_EXSTYLE = -20;
        public const int WS_EX_TRANSPARENT = 0x20, WS_EX_TOOLWINDOW = 0x80, WS_EX_TOPMOST = 0x8, WS_EX_LAYERED = 0x80000,
                         WS_EX_NOACTIVATE = 0x08000000;
        public static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
        public const uint SWP_NOSIZE = 0x1, SWP_NOMOVE = 0x2, SWP_NOACTIVATE = 0x10, SWP_SHOWWINDOW = 0x40;

        [DllImport("user32.dll", EntryPoint = "GetWindowLongW")] public static extern int GetWindowLong(IntPtr h, int i);
        [DllImport("user32.dll", EntryPoint = "SetWindowLongW")] public static extern int SetWindowLong(IntPtr h, int i, int v);
        [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint f);
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
        [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint flags);
        public static readonly IntPtr PER_MONITOR_AWARE_V2 = new IntPtr(-4);
        [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr context);
        [DllImport("user32.dll")] public static extern IntPtr GetWindowDpiAwarenessContext(IntPtr h);
        [DllImport("user32.dll")] public static extern bool AreDpiAwarenessContextsEqual(IntPtr a, IntPtr b);
        [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
        [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, int msg, IntPtr w, ref RECT l);
        [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
        [StructLayout(LayoutKind.Sequential)] public struct WINDOWPOS { public IntPtr hwnd, hwndInsertAfter; public int x, y, cx, cy; public uint flags; }
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
        [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
        [StructLayout(LayoutKind.Sequential)] struct MONITORINFO { public int cbSize; public RECT rcMonitor, rcWork; public int dwFlags; }
        [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr h, int flags);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(POINT p, int flags);
        [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr monitor, ref MONITORINFO info);

        // The work area, in physical pixels, of the monitor the window is on (the primary one before it has a handle).
        public static bool WorkArea(IntPtr window, out RECT work)
        {
            const int MONITOR_DEFAULTTOPRIMARY = 1;
            IntPtr monitor = window != IntPtr.Zero ? MonitorFromWindow(window, MONITOR_DEFAULTTOPRIMARY)
                                                   : MonitorFromPoint(new POINT(), MONITOR_DEFAULTTOPRIMARY);
            var info = new MONITORINFO { cbSize = Marshal.SizeOf(typeof(MONITORINFO)) };
            bool ok = monitor != IntPtr.Zero && GetMonitorInfo(monitor, ref info);
            work = info.rcWork;
            return ok && work.Right > work.Left;
        }

        // The display is an indicator: it takes no click (WS_EX_TRANSPARENT passes the mouse to the window below), no
        // focus (WS_EX_NOACTIVATE) and no taskbar button or Alt+Tab entry (WS_EX_TOOLWINDOW).
        public static void MakeIndicator(Window w)
        {
            var h = new WindowInteropHelper(w).Handle;
            SetWindowLong(h, GWL_EXSTYLE, GetWindowLong(h, GWL_EXSTYLE) | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_LAYERED);
        }

        // Full-screen apps and other topmost windows can cover it; showing it puts it on top again, without activating.
        public static void ToTop(Window w)
        {
            var h = new WindowInteropHelper(w).Handle;
            SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW);
        }
    }

    // The on-screen display window: at the bottom centre of the primary screen's work area, 48 DIP above its bottom,
    // about where Windows 11 shows its own volume flyout.
    sealed class OsdWindow : Window
    {
        public readonly Look Look;

        public OsdWindow(Look look)
        {
            Look = look;
            WindowStyle = WindowStyle.None;
            AllowsTransparency = true;
            Background = Brushes.Transparent;
            Topmost = true;
            ShowInTaskbar = false;
            ShowActivated = false;
            Focusable = false;
            ResizeMode = ResizeMode.NoResize;
            SizeToContent = SizeToContent.WidthAndHeight;
            Content = look.Root;
            Opacity = 0;
            SourceInitialized += delegate
            {
                Win.MakeIndicator(this);
                HwndSource.FromHwnd(new WindowInteropHelper(this).Handle).AddHook(Keep);
            };
            SizeChanged += delegate { Place(); };
            // The size in DIP stays the same on another monitor, so a DPI change places it again once WPF has moved it.
            DpiChanged += delegate { Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(Place)); };
        }

        // How often Windows or WPF tried to activate the display, and gave it back (the self-test reads these).
        public int PositionsKeptInactive, ActivationsGivenBack;

        // An indicator never has the focus, whoever moves or resizes it: WPF's own handling of a DPI change moved the
        // display without SWP_NOACTIVATE and made it the foreground window (the self-test caught it on a CI runner).
        // So every move keeps SWP_NOACTIVATE, a click never activates it, and if it is activated anyway it hands the
        // focus straight back to the window that had it.
        IntPtr Keep(IntPtr hwnd, int msg, IntPtr wParam, IntPtr lParam, ref bool handled)
        {
            const int WM_ACTIVATE = 0x0006, WM_WINDOWPOSCHANGING = 0x0046, WM_MOUSEACTIVATE = 0x0021, MA_NOACTIVATE = 3;
            if (msg == WM_WINDOWPOSCHANGING)
            {
                var pos = (Win.WINDOWPOS)Marshal.PtrToStructure(lParam, typeof(Win.WINDOWPOS));
                if ((pos.flags & Win.SWP_NOACTIVATE) == 0)
                {
                    pos.flags |= Win.SWP_NOACTIVATE;
                    Marshal.StructureToPtr(pos, lParam, false);
                    PositionsKeptInactive++;
                }
            }
            else if (msg == WM_MOUSEACTIVATE)
            {
                handled = true;
                return new IntPtr(MA_NOACTIVATE);
            }
            else if (msg == WM_ACTIVATE && ((long)wParam & 0xFFFF) != 0 && lParam != IntPtr.Zero)
            {
                ActivationsGivenBack++;
                Win.SetForegroundWindow(lParam);
            }
            return IntPtr.Zero;
        }

        // Bottom centre of the work area of the monitor the display is on, 48 DIP above its bottom. The work area comes in
        // physical pixels and becomes DIP at the display's own DPI: SystemParameters.WorkArea is the primary monitor at the
        // system DPI, and on a 150 % monitor it put the display below the screen (the self-test caught it on a CI runner).
        public void Place()
        {
            Win.RECT work;
            if (!Win.WorkArea(new WindowInteropHelper(this).Handle, out work))
            {
                var area = SystemParameters.WorkArea;
                Left = area.Left + (area.Width - ActualWidth) / 2;
                Top = area.Bottom - ActualHeight - 48;
                return;
            }
            var dpi = VisualTreeHelper.GetDpi(this);
            Left = (work.Left + (work.Right - work.Left - ActualWidth * dpi.DpiScaleX) / 2) / dpi.DpiScaleX;
            Top = work.Bottom / dpi.DpiScaleY - ActualHeight - 48;
        }

        public void Swap()
        {
            Content = Look.Root;
        }
    }

    // Reads GET /api/volume/state as the page does: the token makes the worker hold the request until the state changes.
    sealed class LiveSource
    {
        public const string Url = "http://127.0.0.1:8791/api/volume/state";
        readonly Action<VolumeState, string> changed;   // the state, and a word for the display when a key did something
        Thread thread;
        // The newest raise time seen; -infinity once a state came with none. raiseTimes is pruned and replaced, so its
        // length says little, and the worker turns each time to wall-clock ms again on every publish, so the same raise
        // can come back a millisecond later: only a time clearly newer than the last one is a new tap.
        double lastRaise = double.NaN;
        public const double RaiseJitterMs = 50;
        double lastPct = double.NaN;

        public LiveSource(Action<VolumeState, string> changed) { this.changed = changed; }

        public void Start()
        {
            thread = new Thread(Run) { IsBackground = true, Name = "volume state" };
            thread.Start();
        }

        void Run()
        {
            string token = "";
            var json = new JavaScriptSerializer();
            while (true)
            {
                try
                {
                    var request = (HttpWebRequest)WebRequest.Create(Url + "?token=" + Uri.EscapeDataString(token));
                    request.Timeout = 15000;
                    request.Proxy = null;
                    string body;
                    using (var response = (HttpWebResponse)request.GetResponse())
                    using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                        body = reader.ReadToEnd();
                    var d = json.Deserialize<Dictionary<string, object>>(body);
                    token = Str(d, "token");
                    Deliver(d);
                }
                catch (WebException e)
                {
                    var r = e.Response as HttpWebResponse;
                    // 404: an older worker with no volume owner; nothing listening: no worker. Either way nothing to show.
                    changed(null, r != null && (int)r.StatusCode == 404 ? "older worker" : null);
                    token = "";
                    Thread.Sleep(2000);
                }
                catch (Exception)
                {
                    token = "";
                    Thread.Sleep(2000);
                }
            }
        }

        internal void Deliver(Dictionary<string, object> d)
        {
            var s = new VolumeState();
            s.WindowsPct = Num(d, "windowsPct");
            s.WindowsDb = Num(d, "windowsDb");
            s.GainDb = Num(d, "gainDb");
            s.LevelDb = Num(d, "levelDb");
            s.Muted = Bool(d, "muted");
            s.Sounding = Bool(d, "sounding");
            s.Holding = Bool(d, "gesture");
            double newest = Newest(d, "raiseTimes");
            // The state tells only part of what the keys did (the plan's first worker step publishes the keys' answer):
            // a raise adds to raiseTimes; a hold or a hand change shows as Windows moving while a gesture is open.
            // «Громче некуда», «Музыка не играет» and a tap that changed nothing come back only to keys.py today.
            string word = null;
            if (!double.IsNaN(lastRaise) && !double.IsNaN(newest) && newest > lastRaise + RaiseJitterMs) word = "Громче";
            else if (s.Holding && !double.IsNaN(lastPct) && !double.IsNaN(s.WindowsPct) && Math.Abs(s.WindowsPct - lastPct) > 0.01)
                word = s.WindowsPct < lastPct ? "Тише" : "";
            if (!double.IsNaN(newest)) lastRaise = newest;
            else if (double.IsNaN(lastRaise)) lastRaise = double.NegativeInfinity;
            lastPct = s.WindowsPct;
            changed(s, word);
        }

        static string Str(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v != null ? v.ToString() : ""; }
        static bool Bool(Dictionary<string, object> d, string k) { object v; return d.TryGetValue(k, out v) && v is bool && (bool)v; }
        static double Newest(Dictionary<string, object> d, string k)
        {
            object v;
            double newest = double.NaN;
            if (!d.TryGetValue(k, out v) || !(v is ArrayList)) return newest;
            foreach (var item in (ArrayList)v)
            {
                double t;
                if (item != null && double.TryParse(Convert.ToString(item, CultureInfo.InvariantCulture), NumberStyles.Float, CultureInfo.InvariantCulture, out t)
                    && (double.IsNaN(newest) || t > newest)) newest = t;
            }
            return newest;
        }
        static double Num(Dictionary<string, object> d, string k)
        {
            object v;
            if (!d.TryGetValue(k, out v) || v == null) return double.NaN;
            try { return Convert.ToDouble(v, CultureInfo.InvariantCulture); } catch (Exception) { return double.NaN; }
        }
    }

    static class Program
    {
        static string Here { get { return AppDomain.CurrentDomain.BaseDirectory; } }

        static string Arg(string[] args, string name, string fallback)
        {
            int i = Array.IndexOf(args, name);
            return i >= 0 && i + 1 < args.Length ? args[i + 1] : fallback;
        }

        [STAThread]
        static int Main(string[] args)
        {
            // Crisp on every monitor without a manifest or a .config beside the exe, as a second process of
            // ADHDPlayer.exe would need (the shell itself stays DPI-unaware): per-monitor v2 for this process, and WPF
            // told to follow DPI changes, both before any WPF window exists.
            try { Win.SetProcessDpiAwarenessContext(Win.PER_MONITOR_AWARE_V2); } catch (EntryPointNotFoundException) { }
            AppContext.SetSwitch("Switch.System.Windows.DoNotScaleForDpiChanges", false);
            bool motion = Array.IndexOf(args, "--no-motion") < 0, pageFormula = Array.IndexOf(args, "--page-formula") >= 0;
            bool compare = Array.IndexOf(args, "--compare") >= 0;
            try
            {
                if (Array.IndexOf(args, "--render") >= 0)
                    return Render(Arg(args, "--render", "frames"), double.Parse(Arg(args, "--fps", "25"), CultureInfo.InvariantCulture),
                                  double.Parse(Arg(args, "--seconds", "15"), CultureInfo.InvariantCulture),
                                  double.Parse(Arg(args, "--scale", "1"), CultureInfo.InvariantCulture), motion, pageFormula, compare);
                if (Array.IndexOf(args, "--selftest") >= 0)
                    return SelfTest.Run(Arg(args, "--selftest", "selftest"));
                return Run(Array.IndexOf(args, "--live") >= 0, motion, pageFormula);
            }
            catch (Exception e)
            {
                Console.Error.WriteLine(e);
                return 1;
            }
        }

        // The demo or the live scale: the display over the screen and, for comparison, the strip in a small window.
        static int Run(bool live, bool motion, bool pageFormula)
        {
            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            var osdLook = new Look(System.IO.Path.Combine(Here, "osd.xaml"));
            var stripLook = new Look(System.IO.Path.Combine(Here, "strip.xaml"));
            if (osdLook.Error != null) throw osdLook.Error;   // a broken look at start: say why, not a null on the first frame
            if (stripLook.Error != null) throw stripLook.Error;
            var osd = new OsdWindow(osdLook);
            var strip = new Window
            {
                Title = "Шкала громкости (прототип, полоса окна)", Width = 520, Height = 120, Content = stripLook.Root,
                Background = new SolidColorBrush(Color.FromRgb(0x09, 0x09, 0x09)), ShowActivated = false,
            };
            strip.Closed += delegate { app.Shutdown(); };

            var state = Demo.Start();
            var glide = new Glide { Motion = motion, PageFormula = pageFormula };
            var stripGlide = new Glide { Motion = motion, PageFormula = pageFormula };
            var presence = new Presence { Motion = motion };
            var clock = Stopwatch.StartNew();
            double last = 0;
            var script = Demo.Script();
            int next = 0;
            double loopStart = 0;

            Watch(osd.Look, delegate { osd.Swap(); });
            Watch(stripLook, delegate { strip.Content = stripLook.Root; });

            if (live)
            {
                state = new VolumeState();
                new LiveSource((s, word) => osd.Dispatcher.BeginInvoke((Action)delegate
                {
                    double now = clock.Elapsed.TotalMilliseconds;
                    if (s == null) { state = new VolumeState(); return; }
                    state = s;
                    if (word != null) { presence.Poke(word, now); Win.ToTop(osd); }
                })).Start();
            }

            EventHandler frame = delegate
            {
                double now = clock.Elapsed.TotalMilliseconds, dt = Math.Min(100, now - last);
                last = now;
                if (!live)
                {
                    if (now - loopStart >= Demo.LengthMs) { loopStart = now; next = 0; state = Demo.Start(); }
                    while (next < script.Count && script[next].AtMs <= now - loopStart)
                    {
                        var beat = script[next++];
                        if (beat.Change != null) beat.Change(state);
                        if (beat.Holding.HasValue) presence.Hold(beat.Holding.Value, now);
                        if (beat.Said != null) { presence.Poke(beat.Said, now); Win.ToTop(osd); }
                    }
                }
                glide.Step(state, dt);
                stripGlide.Step(state, dt);
                presence.Step(now, dt);
                osd.Opacity = state.Known ? presence.Opacity : 0;
                osd.Look.Show(glide, presence.Said);
                stripLook.Show(stripGlide, null);
            };
            CompositionTarget.Rendering += frame;   // once per screen refresh, in step with the compositor
            strip.Show();
            osd.Show();
            app.Run();
            return 0;
        }

        // Live editing of a look: a saved .xaml applies at once; one that does not parse keeps the look that was there.
        public static FileSystemWatcher Watch(Look look, Action swapped)
        {
            var w = new FileSystemWatcher(System.IO.Path.GetDirectoryName(look.Path), System.IO.Path.GetFileName(look.Path));
            var ui = Dispatcher.CurrentDispatcher;
            FileSystemEventHandler reload = delegate
            {
                ui.BeginInvoke((Action)delegate
                {
                    Thread.Sleep(30);   // an editor may still be writing
                    if (look.Load()) swapped();
                    else Console.Error.WriteLine(look.Path + ": " + look.Error.Message);
                });
            };
            w.Changed += reload;
            w.Created += reload;
            w.Renamed += delegate { reload(null, null); };
            w.EnableRaisingEvents = true;
            return w;
        }

        // Frame by frame, offscreen: the display and the strip on a plain background with a caption of what happens.
        static int Render(string dir, double fps, double seconds, double scale, bool motion, bool pageFormula, bool compare)
        {
            Directory.CreateDirectory(dir);
            var osd = new Look(System.IO.Path.Combine(Here, "osd.xaml"));
            var strip = new Look(System.IO.Path.Combine(Here, "strip.xaml"));
            var oldStrip = compare ? new Look(System.IO.Path.Combine(Here, "strip.xaml")) : null;
            if (osd.Error != null) throw osd.Error;
            if (strip.Error != null) throw strip.Error;
            var parts = Stage(osd, strip, oldStrip);
            var stage = parts.Root;
            var caption = parts.Caption;
            var osdHost = parts.OsdHost;

            var state = Demo.Start();
            var glide = new Glide { Motion = motion, PageFormula = pageFormula };
            var stripGlide = new Glide { Motion = motion, PageFormula = pageFormula };
            var oldGlide = new Glide { Motion = motion, PageFormula = true };
            var presence = new Presence { Motion = motion };
            var script = Demo.Script();
            int next = 0, frames = (int)Math.Round(seconds * fps);
            double dt = 1000.0 / fps;
            string text = "";
            var size = new Size(stage.Width, stage.Height);
            for (int f = 0; f < frames; f++)
            {
                double now = f * dt;
                while (next < script.Count && script[next].AtMs <= now)
                {
                    var beat = script[next++];
                    if (beat.Change != null) beat.Change(state);
                    if (beat.Holding.HasValue) presence.Hold(beat.Holding.Value, now);
                    if (beat.Said != null) presence.Poke(beat.Said, now);
                    if (beat.Caption != null) text = beat.Caption;
                }
                glide.Step(state, dt);
                stripGlide.Step(state, dt);
                oldGlide.Step(state, dt);
                presence.Step(now, dt);
                caption.Text = text;
                osdHost.Opacity = presence.Opacity;
                stage.Measure(size);
                stage.Arrange(new Rect(size));
                stage.UpdateLayout();
                osd.Show(glide, presence.Said);
                strip.Show(stripGlide, null);
                if (oldStrip != null) oldStrip.Show(oldGlide, null);
                stage.UpdateLayout();
                Save(stage, scale, System.IO.Path.Combine(dir, string.Format(CultureInfo.InvariantCulture, "frame-{0:00000}.png", f)));
            }
            Console.WriteLine("rendered {0} frames at {1} fps, {2}x, to {3}", frames, fps, scale, dir);
            return 0;
        }

        // The picture the render mode draws: a desktop-coloured stage, the player window's bottom with the strip on the
        // right, the display at the bottom centre, a caption at the top. Only for the frames; the real display is a window.
        sealed class StageParts { public Grid Root; public TextBlock Caption; public Border OsdHost; }

        static StageParts Stage(Look osd, Look strip, Look oldStrip)
        {
            var parts = new StageParts();
            var stage = parts.Root = new Grid { Width = 960, Height = 300, Background = new SolidColorBrush(Color.FromRgb(0x1d, 0x23, 0x2b)) };
            parts.Caption = new TextBlock
            {
                Margin = new Thickness(24, 18, 24, 0), FontFamily = new FontFamily("Segoe UI"), FontSize = 15,
                Foreground = new SolidColorBrush(Color.FromRgb(0xd8, 0xdc, 0xe2)), TextWrapping = TextWrapping.Wrap,
                VerticalAlignment = VerticalAlignment.Top,
            };
            stage.Children.Add(parts.Caption);

            var window = new Border
            {
                Width = oldStrip == null ? 300 : 440, Height = oldStrip == null ? 150 : 190, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Bottom,
                Margin = new Thickness(0, 0, 24, 24), Background = new SolidColorBrush(Color.FromRgb(0x09, 0x09, 0x09)),
                BorderBrush = new SolidColorBrush(Color.FromRgb(0x2a, 0x2a, 0x2a)), BorderThickness = new Thickness(1),
            };
            var inside = new DockPanel { LastChildFill = true };
            var title = new TextBlock
            {
                Text = "окно плеера, низ рамки", FontFamily = new FontFamily("Segoe UI"), FontSize = 12, Margin = new Thickness(10, 8, 10, 0),
                Foreground = new SolidColorBrush(Color.FromRgb(0x80, 0x80, 0x80)),
            };
            DockPanel.SetDock(title, Dock.Top);
            DockPanel.SetDock(strip.Root, Dock.Bottom);
            inside.Children.Add(title);
            inside.Children.Add(strip.Root);
            if (oldStrip != null)
            {
                // The same state drawn twice: today's web formula above, one axis below (in the frame's own strip).
                title.Text = "одно и то же состояние, две формулы";
                Func<string, TextBlock> label = t => new TextBlock
                {
                    Text = t, FontFamily = new FontFamily("Segoe UI"), FontSize = 11, Margin = new Thickness(12, 6, 12, 2),
                    Foreground = new SolidColorBrush(Color.FromRgb(0x9a, 0x9a, 0x9a)),
                };
                var newLabel = label("одна ось: слышно и твой уровень стоят");
                DockPanel.SetDock(newLabel, Dock.Bottom);
                inside.Children.Add(newLabel);
                DockPanel.SetDock(oldStrip.Root, Dock.Bottom);
                inside.Children.Add(oldStrip.Root);
                var oldLabel = label("как в вебе сейчас: плывут, хотя звук тот же");
                DockPanel.SetDock(oldLabel, Dock.Bottom);
                inside.Children.Add(oldLabel);
            }
            inside.Children.Add(new Border());
            window.Child = inside;
            stage.Children.Add(window);

            parts.OsdHost = new Border
            {
                Child = osd.Root, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Bottom,
                Margin = new Thickness(0, 0, 300, 48),
            };
            stage.Children.Add(parts.OsdHost);
            return parts;
        }

        public static void Save(FrameworkElement what, double scale, string path)
        {
            var bitmap = new RenderTargetBitmap((int)Math.Round(what.ActualWidth * scale), (int)Math.Round(what.ActualHeight * scale),
                                                96 * scale, 96 * scale, PixelFormats.Pbgra32);
            bitmap.Render(what);
            var png = new PngBitmapEncoder();
            png.Frames.Add(BitmapFrame.Create(bitmap));
            using (var file = File.Create(path)) png.Save(file);
        }
    }
}
