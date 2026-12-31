// The checks the prototype must pass on a real Windows desktop (a CI runner): the display shows over another window
// and never takes the focus or a click, a XAML edit applies while it runs, and what it looked like (screenshots).
// C# 5 only.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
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

        public static int Run(string dir)
        {
            Directory.CreateDirectory(dir);
            var edit = Path.Combine(dir, "edit");
            Directory.CreateDirectory(edit);
            string here = AppDomain.CurrentDomain.BaseDirectory;
            File.Copy(Path.Combine(here, "osd.xaml"), Path.Combine(edit, "osd.xaml"), true);

            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            Note(".NET " + Environment.Version + ", Windows " + Environment.OSVersion.Version + ", render tier " + (RenderCapability.Tier >> 16));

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

            var steps = new Queue<Action>();
            steps.Enqueue(delegate
            {
                IntPtr belowHandle = new WindowInteropHelper(below).Handle;
                Check("the window below has the focus before the display shows", Win.GetForegroundWindow() == belowHandle, "");
                osd.Opacity = 1;
                osd.Show();
                look.Show(glide, "Громче");
                Win.ToTop(osd);
            });
            steps.Enqueue(delegate
            {
                IntPtr belowHandle = new WindowInteropHelper(below).Handle, osdHandle = new WindowInteropHelper(osd).Handle;
                Check("the display did not take the focus", Win.GetForegroundWindow() == belowHandle,
                      "foreground " + Win.GetForegroundWindow() + ", below " + belowHandle + ", display " + osdHandle);
                int ex = Win.GetWindowLong(osdHandle, Win.GWL_EXSTYLE);
                Check("the display passes clicks through", (ex & Win.WS_EX_TRANSPARENT) != 0, "exstyle 0x" + ex.ToString("x"));
                Check("the display never activates", (ex & Win.WS_EX_NOACTIVATE) != 0, "");
                Check("the display has no taskbar button or Alt+Tab entry", (ex & Win.WS_EX_TOOLWINDOW) != 0, "");
                Check("the display is topmost", (ex & Win.WS_EX_TOPMOST) != 0, "");
                Check("the display is per-pixel transparent", (ex & Win.WS_EX_LAYERED) != 0, "");

                var device = PresentationSource.FromVisual(osd).CompositionTarget.TransformToDevice;
                var centre = new Win.POINT
                {
                    X = (int)Math.Round((osd.Left + osd.ActualWidth / 2) * device.M11),
                    Y = (int)Math.Round((osd.Top + osd.ActualHeight / 2) * device.M22),
                };
                IntPtr hit = Win.GetAncestor(Win.WindowFromPoint(centre), 2 /* GA_ROOT */);
                Check("a click on the display lands in the window below", hit == belowHandle,
                      "at " + centre.X + "," + centre.Y + " the window is " + hit);
                Note("display at " + osd.Left + "," + osd.Top + " size " + osd.ActualWidth + "x" + osd.ActualHeight + " DIP, scale " + device.M11);
                Shot(osd, device, 40, Path.Combine(dir, "osd-on-desktop.png"));
                Program.Save(look.Root, 2, Path.Combine(dir, "osd-2x.png"));

                // Live edit: the heard colour changes in the file; the running display takes it without a restart.
                var text = File.ReadAllText(Path.Combine(edit, "osd.xaml"), Encoding.UTF8);
                Check("the look names its heard colour", text.Contains("#FFAD74"), "");
                File.WriteAllText(Path.Combine(edit, "osd.xaml"), text.Replace("#FFAD74", "#7CD992"), new UTF8Encoding(false));
            });
            steps.Enqueue(delegate { });   // the watcher's reload comes on this dispatcher
            steps.Enqueue(delegate
            {
                var heard = look.Root.FindName("Heard") as Border;
                var brush = heard == null ? null : heard.Background as SolidColorBrush;
                Check("a saved XAML edit applies while it runs", brush != null && brush.Color == Color.FromRgb(0x7c, 0xd9, 0x92),
                      brush == null ? "no Heard border" : "Heard is " + brush.Color);
                Check("the display still shows the edited look", osd.Content == look.Root, "");
                var device = PresentationSource.FromVisual(osd).CompositionTarget.TransformToDevice;
                Shot(osd, device, 40, Path.Combine(dir, "osd-after-edit.png"));
                // A broken edit keeps the look that was there.
                File.WriteAllText(Path.Combine(edit, "osd.xaml"), "<Border xmlns=\"http://schemas.microsoft.com/winfx/2006/xaml/presentation\"><Broken", new UTF8Encoding(false));
            });
            steps.Enqueue(delegate { });
            steps.Enqueue(delegate
            {
                Check("a broken XAML edit keeps the look that was there", osd.Content == look.Root && look.Error != null,
                      look.Error == null ? "no error recorded" : look.Error.GetType().Name);
                Check("the display still did not take the focus", Win.GetForegroundWindow() == new WindowInteropHelper(below).Handle, "");
                app.Shutdown();
            });

            var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(900) };
            timer.Tick += delegate
            {
                if (steps.Count == 0) { timer.Stop(); return; }
                try { steps.Dequeue()(); }
                catch (Exception e) { Check("step ran", false, e.ToString()); app.Shutdown(); }
            };
            timer.Start();
            app.Run();

            Check("all steps ran", steps.Count == 0, steps.Count + " left");
            File.WriteAllLines(Path.Combine(dir, "selftest.txt"), lines.ToArray(), Encoding.UTF8);
            foreach (var line in lines) Console.WriteLine(line);
            return failed == 0 ? 0 : 2;
        }

        // What is really on the screen around the display: Windows composes the layered window over the one below.
        static void Shot(Window w, Matrix device, int margin, string path)
        {
            int x = (int)Math.Round(w.Left * device.M11) - margin, y = (int)Math.Round(w.Top * device.M22) - margin;
            int width = (int)Math.Round(w.ActualWidth * device.M11) + 2 * margin, height = (int)Math.Round(w.ActualHeight * device.M22) + 2 * margin;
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

        [System.Runtime.InteropServices.DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr h);
        [System.Runtime.InteropServices.DllImport("user32.dll")] static extern int ReleaseDC(IntPtr h, IntPtr dc);
        [System.Runtime.InteropServices.DllImport("gdi32.dll")]
        static extern bool BitBlt(IntPtr dest, int x, int y, int w, int h, IntPtr src, int sx, int sy, int op);
    }
}
