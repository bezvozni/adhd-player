// The volume strip at the bottom of the player window, drawn by the exe itself (#425; the owner, 2026-12-31: the volume
// is not drawn by the web, and the player shows where the web part ends).
//
// It reads only GET /api/volume/state?token= on the worker, the long poll the page uses: the worker holds the request
// until the volume owner publishes a change (10 s at most), so every change shows at once (dev/SPEC.md H5). It never
// writes: the worker's volume owner stays the one writer of the Windows volume (docs/adr/0009).
//
// It sits on the exe's own background with a seam line on top, like the title bar with its seam under it, so the
// listener sees which part of the window is the exe's and which is the page's. Two lines in the colours of the page's
// strip (#329): «система», muted blue = the Windows volume, the most the player can play; «слышно», bright amber =
// what is heard, Windows and the player's own gain; the faint track = up to 100 %. A light tick across both = the
// listener's own level; a light-blue dot under the system line = the 50 % the Windows volume returns to. Every mark sits on the axis of the Windows slider, 34.32 dB per decade
// (experiments/2026-12-native-desktop-ui), so the heard end and the level tick stay still while Windows returns to
// 50 % and the gain makes up for it (#357).
//
// The marks and the reading of the state are pure (StripMarks), so a test compiles this file alone with csc.exe
// (tests/desktop/test_exe_volume_strip.py). C# 5 only (the csc.exe that ships with Windows).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.IO;
using System.Net;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace AdhdPlayer
{
    // Where the marks go, as fractions of the track (0..1). NaN: not drawn.
    sealed class StripMarks
    {
        public const double Taper = 34.32;    // dB per decade of the Windows slider (the native UI experiment)
        public const double Home = 0.5;       // the Windows volume returns to 50 % (volume/flow.py WINDOWS_HOME)

        public bool Known;                    // a Windows volume to show
        public double Windows = double.NaN;   // the Windows volume
        public double Heard = double.NaN;     // what is heard: Windows and the player's gain
        public double Level = double.NaN;     // the listener's own level

        // The published state of the volume owner, as JavaScriptSerializer reads it, and the last gain the owner led
        // with (a state that does not lead carries no gain; the page keeps playing the last one).
        public static StripMarks From(IDictionary<string, object> state, double lastGainDb)
        {
            var m = new StripMarks();
            if (state == null) return m;
            double pct = Num(state, "windowsPct"), db = Num(state, "windowsDb");
            if (double.IsNaN(pct) || double.IsNaN(db)) return m;
            m.Known = true;
            m.Windows = Clamp(pct / 100);
            double gain = Num(state, "gainDb");
            if (double.IsNaN(gain)) gain = lastGainDb;
            if (Flag(state, "muted")) m.Heard = 0;
            else if (!double.IsNaN(gain)) m.Heard = Clamp(pct / 100 * Math.Pow(10, Math.Min(0, gain) / Taper));
            double level = Num(state, "levelDb");
            if (!double.IsNaN(level)) m.Level = Clamp(pct / 100 * Math.Pow(10, (level - db) / Taper));
            return m;
        }

        public static double Num(IDictionary<string, object> d, string key)
        {
            object v;
            if (d == null || !d.TryGetValue(key, out v) || v == null || v is bool || v is string) return double.NaN;
            try
            {
                double x = Convert.ToDouble(v, CultureInfo.InvariantCulture);
                return double.IsInfinity(x) ? double.NaN : x;
            }
            catch (Exception) { return double.NaN; }
        }

        static bool Flag(IDictionary<string, object> d, string key)
        {
            object v;
            return d.TryGetValue(key, out v) && v is bool && (bool)v;
        }

        static double Clamp(double x) { return double.IsNaN(x) ? x : Math.Max(0, Math.Min(1, x)); }
    }

    sealed class VolumeStrip : Control
    {
        public const string Url = "http://127.0.0.1:8791/api/volume/state";
        public const int StripHeight = 28;   // the seam line and two labelled lines

        static readonly Color TrackColor = Color.FromArgb(0x26, 0x26, 0x26);
        static readonly Color WindowsColor = Color.FromArgb(0x2f, 0x6a, 0x8a);
        static readonly Color HeardColor = Color.FromArgb(0xff, 0xad, 0x74);
        static readonly Color LevelColor = Color.FromArgb(0xec, 0xec, 0xec);
        static readonly Color HomeColor = Color.FromArgb(0x8c, 0xbe, 0xd2);

        readonly Color seam;
        StripMarks marks = new StripMarks();
        double lastGainDb = double.NaN;
        volatile bool stopping;
        Thread poll;

        public VolumeStrip(Color background, Color seam)
        {
            this.seam = seam;
            Height = StripHeight;
            BackColor = background;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint |
                     ControlStyles.ResizeRedraw, true);
            Font = new Font("Segoe UI", 7.5f);
            AccessibleName = "Громкость";
            AccessibleRole = AccessibleRole.ProgressBar;
        }

        public StripMarks Marks { get { return marks; } }

        // Takes one published state (null: the worker is gone) and redraws.
        public void Take(IDictionary<string, object> state)
        {
            double gain = StripMarks.Num(state, "gainDb");
            if (!double.IsNaN(gain)) lastGainDb = gain;
            marks = StripMarks.From(state, lastGainDb);
            if (IsHandleCreated) Invalidate();
        }

        // The long poll, on its own thread: an empty token answers at once, the current one when the state changes.
        public void Start()
        {
            if (poll != null) return;
            poll = new Thread(Poll) { IsBackground = true, Name = "volume strip" };
            poll.Start();
        }

        protected override void Dispose(bool disposing)
        {
            stopping = true;
            base.Dispose(disposing);
        }

        void Poll()
        {
            string token = "";
            int failures = 0;
            var json = new JavaScriptSerializer();
            while (!stopping)
            {
                try
                {
                    var request = (HttpWebRequest)WebRequest.Create(Url + "?token=" + Uri.EscapeDataString(token));
                    request.Timeout = request.ReadWriteTimeout = 20000;   // the worker answers within 10 s
                    request.Proxy = null;
                    string text;
                    using (var response = request.GetResponse())
                    using (var reader = new StreamReader(response.GetResponseStream())) text = reader.ReadToEnd();
                    var state = json.Deserialize<Dictionary<string, object>>(text);
                    object t;
                    failures = 0;
                    // The token moves on only with a state that reached the strip, so none is skipped; one that did not
                    // waits a moment, so an empty token that the worker answers at once never makes a tight loop.
                    if (Show(state)) token = state != null && state.TryGetValue("token", out t) && t is string ? (string)t : "";
                    else Thread.Sleep(500);
                }
                catch (WebException e)
                {
                    if (e.Response != null) e.Response.Close();   // a 404 from an older worker carries a body
                    Failed(ref token, ref failures);
                }
                catch (Exception)
                {
                    Failed(ref token, ref failures);
                }
            }
        }

        // Not up yet, restarting, or an older worker without the volume owner: nothing to show after a second failure
        // in a row, so a stale volume never stays on screen.
        void Failed(ref string token, ref int failures)
        {
            token = "";
            if (++failures >= 2) Show(null);
            Thread.Sleep(2000);
        }

        bool Show(IDictionary<string, object> state)
        {
            if (stopping || !IsHandleCreated) return false;
            try { BeginInvoke((MethodInvoker)delegate { Take(state); }); return true; }
            catch (InvalidOperationException) { return false; }   // the window closed meanwhile
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Draw(e.Graphics, ClientSize, BackColor, seam, marks, Font);
        }

        public const int LabelWidth = 92;   // "система 100 %" in the window's small font, and a gap
        public const int SystemRow = 8, HeardRow = 19;   // the centres of the two lines, under the 1 px seam

        // Also used by the test, which draws into a bitmap. Two lines, one above the other (the owner, 2026-12-31: the
        // scale shows clearly what the player sees as the system volume, the most it can play, and what it really
        // sounds like): «система» with the Windows volume on top, «слышно» with what is heard under it, each with its
        // value on the Windows slider's axis, so equal loudness sits at equal x. The level tick crosses both lines.
        public static void Draw(Graphics g, Size size, Color background, Color seam, StripMarks m, Font font)
        {
            g.Clear(background);
            g.PixelOffsetMode = PixelOffsetMode.Half;   // pixel x covers x..x+1, so a mark lands where its number says
            using (var line = new SolidBrush(seam)) g.FillRectangle(line, 0, 0, size.Width, 1);
            if (!m.Known) return;
            int left = 10 + LabelWidth, width = Math.Max(0, size.Width - left - 12);
            Label(g, font, "система", m.Windows, HomeColor, SystemRow);
            Label(g, font, "слышно", m.Heard, HeardColor, HeardRow);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Bar(g, TrackColor, left, SystemRow - 2, width);
            if (!double.IsNaN(m.Windows)) Bar(g, WindowsColor, left, SystemRow - 2, (float)(width * m.Windows));
            Bar(g, TrackColor, left, HeardRow - 2, width);
            if (!double.IsNaN(m.Heard)) Bar(g, HeardColor, left, HeardRow - 2, (float)(width * m.Heard));
            using (var dot = new SolidBrush(HomeColor))
                g.FillEllipse(dot, (float)(left + width * StripMarks.Home - 1.5), SystemRow + 4, 3, 3);
            if (!double.IsNaN(m.Level))
                using (var tick = new SolidBrush(LevelColor))
                    g.FillRectangle(tick, (float)(left + width * m.Level - 1), SystemRow - 5, 2, HeardRow - SystemRow + 10);
        }

        static readonly Color LabelColor = Color.FromArgb(120, 120, 128);

        static void Label(Graphics g, Font font, string name, double value, Color valueColor, int row)
        {
            var box = new Rectangle(10, row - 7, LabelWidth - 8, 14);
            TextRenderer.DrawText(g, name, font, box, LabelColor, TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
            string text = double.IsNaN(value) ? "—" : Math.Round(value * 100).ToString(CultureInfo.InvariantCulture) + " %";
            TextRenderer.DrawText(g, text, font, box, valueColor, TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
        }

        // A 4 px line with round ends, as the page's border-radius 2 px.
        static void Bar(Graphics g, Color color, float x, float y, float w)
        {
            if (w < 1) return;
            using (var path = new GraphicsPath())
            using (var fill = new SolidBrush(color))
            {
                float r = Math.Min(4, w);
                path.AddArc(x, y, r, 4, 90, 180);
                path.AddArc(x + w - r, y, r, 4, 270, 180);
                path.CloseFigure();
                g.FillPath(fill, path);
            }
        }
    }
}
