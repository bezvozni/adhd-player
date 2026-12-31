// The checks the prototype must pass on a real Windows desktop (a CI runner): the display shows over another window
// and never takes the focus or a click, it follows a DPI change, a XAML edit applies while it runs, how smooth and
// cheap its motion is, and what it looked like (screenshots). C# 5 only.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Threading;
using Drawing = System.Drawing;

namespace AdhdPlayer.Native
{
    static class SelfTest
    {
        static readonly List<string> lines = new List<string>();
        static int failed;

        static void Check(string what, bool ok, string detail)
        {
            lines.Add((ok ? "PASS " : "FAIL ") + what + (string.IsNullOrEmpty(detail) ? "" : " (" + detail + ")"));
            if (!ok) failed++;
        }

        static void Note(string text) { lines.Add("NOTE " + text); }

        static string F(double v) { return v.ToString("0.##", CultureInfo.InvariantCulture); }

        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder text, int max);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);

        // Which window has the focus, by handle, title and whether it is this process's.
        static string Who(IntPtr h)
        {
            var text = new StringBuilder(256);
            GetWindowText(h, text, text.Capacity);
            uint pid;
            GetWindowThreadProcessId(h, out pid);
            return h + " \"" + text + "\"" + (pid == (uint)Process.GetCurrentProcess().Id ? " (this process)" : " (process " + pid + ")");
        }

        public static int Run(string dir)
        {
            Directory.CreateDirectory(dir);
            var edit = Path.Combine(dir, "edit");
            Directory.CreateDirectory(edit);
            string here = AppDomain.CurrentDomain.BaseDirectory;
            File.Copy(Path.Combine(here, "osd.xaml"), Path.Combine(edit, "osd.xaml"), true);

            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            Note(".NET " + Environment.Version + ", Windows " + Environment.OSVersion.Version + ", render tier " + (RenderCapability.Tier >> 16));
            bool follows;
            bool set = AppContext.TryGetSwitch("Switch.System.Windows.DoNotScaleForDpiChanges", out follows);
            Check("WPF is told to follow DPI changes, with no .config file", set && !follows,
                  set ? "DoNotScaleForDpiChanges=" + follows : "the switch is not set");

            // An unknown state (no worker yet, or it went away) draws nothing; the next known one draws at once.
            var probe = new Glide();
            probe.Step(new VolumeState(), 16);
            bool hidden = double.IsNaN(probe.Windows);
            probe.Step(new VolumeState { WindowsPct = 50, WindowsDb = VolumeState.Taper * Math.Log10(0.5), GainDb = -3 }, 16);
            Check("an unknown state draws nothing and the next known one draws at once", hidden && Math.Abs(probe.Windows - 0.5) < 1e-9 && !double.IsNaN(probe.Heard),
                  "windows " + F(probe.Windows) + ", heard " + F(probe.Heard));

            // --live says «Громче» once per new raise: also for the first tap after a state with no raises, and not when the
            // worker republishes the same raise a millisecond later (it turns times to wall-clock ms on every publish).
            var words = new List<string>();
            var live = new LiveSource((st, w) => words.Add(w ?? "-"));
            Func<double[], Dictionary<string, object>> published = times =>
            {
                var list = new ArrayList();
                foreach (var t in times) list.Add(t);
                return new Dictionary<string, object> { { "windowsPct", 50 }, { "windowsDb", -10.3 }, { "gainDb", -3 }, { "raiseTimes", list } };
            };
            live.Deliver(published(new double[0]));
            live.Deliver(published(new double[] { 1000000 }));
            live.Deliver(published(new double[] { 1000001 }));
            live.Deliver(published(new double[] { 1000001, 1004000 }));
            Check("--live says louder once for each new raise, also the first", string.Join(",", words) == "-,Громче,-,Громче", string.Join(",", words));

            // The window under the display: a normal window that has the focus, as a browser or an editor would.
            var below = new Window
            {
                Title = "Under the display", WindowStartupLocation = WindowStartupLocation.Manual,
                Left = SystemParameters.WorkArea.Left, Top = SystemParameters.WorkArea.Top,
                Width = SystemParameters.WorkArea.Width, Height = SystemParameters.WorkArea.Height,
                Background = new SolidColorBrush(Color.FromRgb(0xf3, 0xf3, 0xf3)),
                Content = new TextBlock
                {
                    Text = "Окно под шкалой: у него фокус, и клик по шкале попадает в него", FontSize = 22, Margin = new Thickness(40),
                    Foreground = new SolidColorBrush(Color.FromRgb(0x30, 0x30, 0x30)), FontFamily = new FontFamily("Segoe UI"),
                },
            };
            below.Show();
            below.Activate();

            var look = new Look(Path.Combine(edit, "osd.xaml"));
            if (look.Error != null) throw look.Error;
            var osd = new OsdWindow(look);
            var state = Demo.Start();
            var glide = new Glide { Motion = false };
            glide.Step(state, 0);
            var watcher = Program.Watch(look, delegate { osd.Swap(); look.Root.UpdateLayout(); look.Show(glide, "Громче"); });
            GC.KeepAlive(watcher);
            Func<IntPtr> belowHandle = () => new WindowInteropHelper(below).Handle;
            Func<IntPtr> osdHandle = () => new WindowInteropHelper(osd).Handle;
            Func<Matrix> device = () => PresentationSource.FromVisual(osd).CompositionTarget.TransformToDevice;

            // Each step runs after the delay before it, in order.
            var steps = new Queue<KeyValuePair<int, Action>>();
            Action<int, Action> then = (ms, step) => steps.Enqueue(new KeyValuePair<int, Action>(ms, step));
            // After every step: the display never has the focus. (Something else may take it on a runner; that is noted.)
            Action<string> focus = what =>
            {
                IntPtr fg = Win.GetForegroundWindow();
                Check("the window below keeps the focus " + what, fg == belowHandle(), "foreground " + Who(fg));
                Note("moves kept inactive so far: " + osd.PositionsKeptInactive + ", activations given back: " + osd.ActivationsGivenBack);
            };

            then(900, delegate
            {
                Check("the window below has the focus before the display shows", Win.GetForegroundWindow() == belowHandle(), "");
                osd.Opacity = 1;
                osd.Show();
                look.Show(glide, "Громче");
                Win.ToTop(osd);
            });
            then(900, delegate
            {
                Check("the display did not take the focus", Win.GetForegroundWindow() == belowHandle(),
                      "foreground " + Win.GetForegroundWindow() + ", below " + belowHandle() + ", display " + osdHandle());
                int ex = Win.GetWindowLong(osdHandle(), Win.GWL_EXSTYLE);
                Check("the display passes clicks through", (ex & Win.WS_EX_TRANSPARENT) != 0, "exstyle 0x" + ex.ToString("x"));
                Check("the display has the no-activate style", (ex & Win.WS_EX_NOACTIVATE) != 0, "");
                Check("the display has no taskbar button or Alt+Tab entry", (ex & Win.WS_EX_TOOLWINDOW) != 0, "");
                Check("the display is topmost", (ex & Win.WS_EX_TOPMOST) != 0, "");
                Check("the display is per-pixel transparent", (ex & Win.WS_EX_LAYERED) != 0, "");
                Check("the display is per-monitor DPI aware (v2) with no manifest",
                      Win.AreDpiAwarenessContextsEqual(Win.GetWindowDpiAwarenessContext(osdHandle()), Win.PER_MONITOR_AWARE_V2), "");

                var m = device();
                var centre = new Win.POINT
                {
                    X = (int)Math.Round((osd.Left + osd.ActualWidth / 2) * m.M11),
                    Y = (int)Math.Round((osd.Top + osd.ActualHeight / 2) * m.M22),
                };
                IntPtr hit = Win.GetAncestor(Win.WindowFromPoint(centre), 2 /* GA_ROOT */);
                Check("a click on the display lands in the window below", hit == belowHandle(),
                      "at " + centre.X + "," + centre.Y + " the window is " + hit);
                Note("display at " + F(osd.Left) + "," + F(osd.Top) + " size " + F(osd.ActualWidth) + "x" + F(osd.ActualHeight) + " DIP, scale " + F(m.M11));
                Shot(osd, m, 40, Path.Combine(dir, "osd-on-desktop.png"));
                Screen(Path.Combine(dir, "desktop-full.png"));
                Program.Save(look.Root, 2, Path.Combine(dir, "osd-2x.png"));

                // A move to a 150 % monitor, as Windows announces it: WM_DPICHANGED with the new DPI and a suggested rectangle.
                Win.RECT r;
                Win.GetWindowRect(osdHandle(), out r);
                var suggested = new Win.RECT { Left = r.Left, Top = r.Top, Right = r.Left + (r.Right - r.Left) * 3 / 2, Bottom = r.Top + (r.Bottom - r.Top) * 3 / 2 };
                Win.SendMessage(osdHandle(), 0x02E0 /* WM_DPICHANGED */, new IntPtr((144 << 16) | 144), ref suggested);
            });
            then(900, delegate
            {
                var dpi = VisualTreeHelper.GetDpi(osd);
                Win.RECT r;
                Win.GetWindowRect(osdHandle(), out r);
                double width = r.Right - r.Left;
                Check("on a 150 % monitor the display draws at 150 %", Math.Abs(dpi.DpiScaleX - 1.5) < 0.01, "scale " + F(dpi.DpiScaleX));
                Check("on a 150 % monitor the display is 1.5 times as many pixels wide", Math.Abs(width - osd.ActualWidth * 1.5) <= 2,
                      F(width) + " px for " + F(osd.ActualWidth) + " DIP");
                Win.RECT work;
                Win.WorkArea(osdHandle(), out work);
                Check("on a 150 % monitor the display stays on the screen, bottom centre",
                      r.Left >= work.Left && r.Right <= work.Right && r.Top >= work.Top && r.Bottom <= work.Bottom
                      && Math.Abs((r.Left - work.Left) - (work.Right - r.Right)) <= 2 && Math.Abs((work.Bottom - r.Bottom) - 72) <= 2,
                      "display " + r.Left + "," + r.Top + "-" + r.Right + "," + r.Bottom + " px, work area " + work.Left + "," + work.Top + "-" + work.Right + "," + work.Bottom);
                Shot(osd, device(), 40, Path.Combine(dir, "osd-at-150.png"));
                focus("after a DPI change");
                Win.GetWindowRect(osdHandle(), out r);
                var back = new Win.RECT { Left = r.Left, Top = r.Top, Right = r.Left + (r.Right - r.Left) * 2 / 3, Bottom = r.Top + (r.Bottom - r.Top) * 2 / 3 };
                Win.SendMessage(osdHandle(), 0x02E0, new IntPtr((96 << 16) | 96), ref back);
                osd.Place();

                // Live edit: the heard colour changes in the file; the running display takes it without a restart.
                var text = File.ReadAllText(Path.Combine(edit, "osd.xaml"), Encoding.UTF8);
                Check("the look names its heard colour", text.Contains("#FFAD74"), "");
                File.WriteAllText(Path.Combine(edit, "osd.xaml"), text.Replace("#FFAD74", "#7CD992"), new UTF8Encoding(false));
            });
            then(1200, delegate
            {
                var heard = look.Root.FindName("Heard") as Border;
                var brush = heard == null ? null : heard.Background as SolidColorBrush;
                Check("a saved XAML edit applies while it runs", brush != null && brush.Color == Color.FromRgb(0x7c, 0xd9, 0x92),
                      brush == null ? "no Heard border" : "Heard is " + brush.Color);
                Check("the display still shows the edited look", osd.Content == look.Root, "");
                Check("back on a 100 % monitor", Math.Abs(VisualTreeHelper.GetDpi(osd).DpiScaleX - 1) < 0.01, "");
                Shot(osd, device(), 40, Path.Combine(dir, "osd-after-edit.png"));
                focus("after a move and a live edit");
                // A broken edit keeps the look that was there.
                File.WriteAllText(Path.Combine(edit, "osd.xaml"), "<Border xmlns=\"http://schemas.microsoft.com/winfx/2006/xaml/presentation\"><Broken", new UTF8Encoding(false));
            });
            Perf perf = null;
            FrameworkElement kept = null;
            then(1200, delegate
            {
                Check("a broken XAML edit keeps the look that was there", osd.Content == look.Root && look.Error != null,
                      look.Error == null ? "no error recorded" : look.Error.GetType().Name);
                focus("after a broken edit");
                // A file that parses but lacks the named parts keeps the look that was there too.
                kept = look.Root;
                File.WriteAllText(Path.Combine(edit, "osd.xaml"),
                    "<Border xmlns=\"http://schemas.microsoft.com/winfx/2006/xaml/presentation\"><TextBlock Text=\"no parts\"/></Border>", new UTF8Encoding(false));
            });
            then(1200, delegate
            {
                Check("a XAML edit without the named parts keeps the look that was there",
                      look.Root == kept && osd.Content == kept && look.Error is InvalidDataException,
                      look.Error == null ? "no error recorded" : look.Error.GetType().Name);
                look.Show(glide, "Громче");   // the kept look still draws
                perf = new Perf(look, state);   // five seconds of the scale moving all the time
            });
            then(5200, delegate
            {
                perf.Stop();
                Note(perf.Report());
                Check("the moving display keeps at least 30 frames a second", perf.MedianMs < 34, "median " + F(perf.MedianMs) + " ms");
                Check("the moving display costs under half a core", perf.CpuShare < 0.5, F(perf.CpuShare * 100) + " %");
                focus("after five seconds of motion");
                app.Shutdown();
            });

            var timer = new DispatcherTimer();
            Action next = null;
            next = delegate
            {
                if (steps.Count == 0) return;
                var step = steps.Dequeue();
                timer.Interval = TimeSpan.FromMilliseconds(step.Key);
                EventHandler tick = null;
                tick = delegate
                {
                    timer.Stop();
                    timer.Tick -= tick;
                    try { step.Value(); next(); }
                    catch (Exception e) { Check("step ran", false, e.ToString()); app.Shutdown(); }
                };
                timer.Tick += tick;
                timer.Start();
            };
            next();
            app.Run();

            Check("all steps ran", steps.Count == 0, steps.Count + " left");
            File.WriteAllLines(Path.Combine(dir, "selftest.txt"), lines.ToArray(), Encoding.UTF8);
            foreach (var line in lines) Console.WriteLine(line);
            return failed == 0 ? 0 : 2;
        }

        // The scale moving on every frame (the gain swinging), with the frame times WPF reports and the CPU it costs.
        sealed class Perf
        {
            readonly List<double> gaps = new List<double>();
            readonly Look look;
            readonly VolumeState state;
            readonly Glide glide = new Glide();
            readonly Stopwatch clock = Stopwatch.StartNew();
            readonly TimeSpan cpu0 = Process.GetCurrentProcess().TotalProcessorTime;
            double last = -1;
            public double MedianMs, P95Ms, CpuShare;

            public Perf(Look look, VolumeState state)
            {
                this.look = look;
                this.state = state.Copy();
                CompositionTarget.Rendering += Frame;
            }

            void Frame(object sender, EventArgs e)
            {
                double t = ((RenderingEventArgs)e).RenderingTime.TotalMilliseconds;
                if (last >= 0 && t > last) gaps.Add(t - last);
                last = t;
                state.GainDb = -12 + 9 * Math.Sin(clock.Elapsed.TotalMilliseconds / 400.0);
                glide.Step(state, 16);
                look.Show(glide, "Громче");
            }

            public void Stop()
            {
                CompositionTarget.Rendering -= Frame;
                double seconds = clock.Elapsed.TotalSeconds;
                CpuShare = (Process.GetCurrentProcess().TotalProcessorTime - cpu0).TotalSeconds / seconds;
                var sorted = gaps.OrderBy(g => g).ToList();
                MedianMs = sorted.Count == 0 ? double.NaN : sorted[sorted.Count / 2];
                P95Ms = sorted.Count == 0 ? double.NaN : sorted[(int)(sorted.Count * 0.95)];
            }

            public string Report()
            {
                return string.Format(CultureInfo.InvariantCulture, "motion for 5 s: {0} frames, median {1:0.0} ms, p95 {2:0.0} ms, CPU {3:0.0} % of one core ({4} cores)",
                                     gaps.Count + 1, MedianMs, P95Ms, CpuShare * 100, Environment.ProcessorCount);
            }
        }

        // What is really on the screen around the display: Windows composes the layered window over the one below.
        static void Shot(Window w, Matrix unused, int margin, string path)
        {
            Win.RECT r;
            Win.GetWindowRect(new WindowInteropHelper(w).Handle, out r);
            Capture(r.Left - margin, r.Top - margin, r.Right - r.Left + 2 * margin, r.Bottom - r.Top + 2 * margin, path);
        }

        static void Screen(string path)
        {
            Capture(0, 0, GetSystemMetrics(0), GetSystemMetrics(1), path);
        }

        static void Capture(int x, int y, int width, int height, string path)
        {
            using (var bitmap = new Drawing.Bitmap(width, height))
            {
                using (var g = Drawing.Graphics.FromImage(bitmap))
                {
                    // BitBlt with CAPTUREBLT, so layered (per-pixel transparent) windows are in the picture.
                    IntPtr screen = GetDC(IntPtr.Zero), into = g.GetHdc();
                    try { BitBlt(into, 0, 0, width, height, screen, x, y, 0x00CC0020 /* SRCCOPY */ | 0x40000000 /* CAPTUREBLT */); }
                    finally { g.ReleaseHdc(into); ReleaseDC(IntPtr.Zero, screen); }
                }
                bitmap.Save(path, Drawing.Imaging.ImageFormat.Png);
            }
        }

        [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr h);
        [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr h, IntPtr dc);
        [DllImport("user32.dll")] static extern int GetSystemMetrics(int i);
        [DllImport("gdi32.dll")] static extern bool BitBlt(IntPtr dest, int x, int y, int w, int h, IntPtr src, int sx, int sy, int op);
    }
}
