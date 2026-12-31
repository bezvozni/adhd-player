"""The exe draws the volume strip itself, and the page leaves it alone inside the exe (issue #425).

The owner (2026-12-31): the volume is not drawn by the web, the window shows where the web part ends, and the scale
shows clearly what the player sees as the system volume and what is really heard. So the shell docks a strip of its
own at the bottom of the window (desktop/windows/exe/VolumeStrip.cs), on its own background with a seam line on top,
and tells the page before its scripts run that it draws the volume (ADHD_NATIVE_VOLUME); player.html then keeps its
strip hidden (tests/page/test_player.cjs, testVolumeStripLeftToTheExe).

VolumeStrip.cs needs nothing else of the shell, so on Windows it is compiled here with the .NET Framework csc.exe and a
small harness that reads states as the worker publishes them and draws them into bitmaps; the pixels are checked where
each mark must be. Mono has no System.Web.Extensions and no GDI+ here, so on Linux only the source checks run.
With ADHD_STRIP_PICTURES=1 the pictures are printed into the log as base64 lines, since a cloud session cannot
download artifacts.
"""
import base64
import struct
import zlib
import json
import math
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.paths import ROOT

EXE = ROOT / "desktop" / "windows" / "exe"
CSC = Path(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
TAPER = 34.32

#   check.exe marks <state json>             prints "marks <known> <windows> <heard> <level>" (NaN when not drawn)
#   check.exe sequence <json> <json> ...     Take() each state in turn and print the marks after each
#   check.exe draw <state json> <width> <png>
#       draws the strip into a <width> x StripHeight bitmap, saves it, and prints "layout <left> <width> <system row>
#       <heard row> <height>" so the test knows where the track lies
#   check.exe window <state json> <png>      a 400 x 160 preview: the title bar's background and seam, the page's
#                                            background, and the strip under it
HARNESS = r"""
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.Web.Script.Serialization;
using System.Windows.Forms;
namespace AdhdPlayer
{
    static class Harness
    {
        static readonly Color Bar = Color.FromArgb(22, 22, 24), Seam = Color.FromArgb(70, 70, 78), Page = Color.FromArgb(10, 10, 10);
        static string F(double x) { return double.IsNaN(x) ? "NaN" : x.ToString("R", CultureInfo.InvariantCulture); }
        static Dictionary<string, object> Read(string json)
        {
            return json == "null" ? null : new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json);
        }
        static void Print(StripMarks m) { Console.WriteLine("marks " + m.Known + " " + F(m.Windows) + " " + F(m.Heard) + " " + F(m.Level)); }

        static int Main(string[] args)
        {
            var font = new Font("Segoe UI", 7.5f);
            if (args[0] == "marks") { Print(StripMarks.From(Read(args[1]), double.NaN)); return 0; }
            if (args[0] == "sequence")
            {
                var strip = new VolumeStrip(Bar, Seam);
                for (int i = 1; i < args.Length; i++) { strip.Take(Read(args[i])); Print(strip.Marks); }
                return 0;
            }
            if (args[0] == "draw")
            {
                int width = int.Parse(args[2], CultureInfo.InvariantCulture);
                using (var bitmap = new Bitmap(width, VolumeStrip.StripHeight))
                using (var g = Graphics.FromImage(bitmap))
                {
                    VolumeStrip.Draw(g, bitmap.Size, Bar, Seam, StripMarks.From(Read(args[1]), double.NaN), font);
                    bitmap.Save(args[3], ImageFormat.Png);
                }
                int left = 10 + VolumeStrip.LabelWidth;
                Console.WriteLine("layout " + left + " " + (width - left - 12) + " " + VolumeStrip.SystemRow + " " + VolumeStrip.HeardRow + " " + VolumeStrip.StripHeight);
                return 0;
            }
            if (args[0] == "window")
            {
                using (var bitmap = new Bitmap(400, 160))
                using (var g = Graphics.FromImage(bitmap))
                {
                    g.Clear(Page);
                    using (var bar = new SolidBrush(Bar)) g.FillRectangle(bar, 0, 0, 400, 28);
                    using (var line = new Pen(Seam)) g.DrawLine(line, 0, 27, 400, 27);
                    TextRenderer.DrawText(g, "ADHD Player", new Font("Segoe UI", 9f), new Rectangle(20, 0, 300, 27), Color.FromArgb(178, 178, 184),
                                          TextFormatFlags.VerticalCenter | TextFormatFlags.Left);
                    TextRenderer.DrawText(g, "веб-страница", new Font("Segoe UI", 9f), new Rectangle(0, 28, 400, 160 - 28 - VolumeStrip.StripHeight),
                                          Color.FromArgb(90, 90, 96), TextFormatFlags.VerticalCenter | TextFormatFlags.HorizontalCenter);
                    using (var strip = new Bitmap(400, VolumeStrip.StripHeight))
                    {
                        using (var sg = Graphics.FromImage(strip))
                            VolumeStrip.Draw(sg, strip.Size, Bar, Seam, StripMarks.From(Read(args[1]), double.NaN), font);
                        g.DrawImageUnscaled(strip, 0, 160 - VolumeStrip.StripHeight);
                    }
                    bitmap.Save(args[2], ImageFormat.Png);
                }
                return 0;
            }
            return 2;
        }
    }
}
"""

def read_png(path):
    """Rows of (r, g, b, a) of an 8-bit RGB or RGBA PNG without interlace, as GDI+ saves a Bitmap."""
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, header = 8, b"", None
    while pos < len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    width, height, depth, colour, _, _, interlace = header
    assert depth == 8 and colour in (2, 6) and interlace == 0, header
    bpp = 4 if colour == 6 else 3
    raw, stride, rows, prev = zlib.decompress(idat), width * bpp, [], bytearray(width * bpp)
    for y in range(height):
        kind, line = raw[y * (stride + 1)], bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b, c = prev[i], prev[i - bpp] if i >= bpp else 0
            if kind == 1: line[i] = (line[i] + a) & 255
            elif kind == 2: line[i] = (line[i] + b) & 255
            elif kind == 3: line[i] = (line[i] + (a + b) // 2) & 255
            elif kind == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        rows.append([tuple(line[x * bpp:x * bpp + bpp]) + ((255,) if bpp == 3 else ()) for x in range(width)])
        prev = line
    return rows


# A state as the worker's volume owner publishes it (volume/owner.py _publish), with the fields the strip reads.
def state(**over):
    s = {"volume": "owner", "token": "b00t0001-1", "lead": True, "gainDb": -6.0, "levelDb": -12.0, "windowsDb": -10.3,
         "windowsPct": 50, "muted": False, "system": True, "raiseTimes": []}
    s.update(over)
    return s


def axis(pct, db_from_windows):
    """Where a loudness db_from_windows dB away from the Windows volume sits, as a fraction (34.32 dB a decade)."""
    return max(0.0, min(1.0, pct / 100 * 10 ** (db_from_windows / TAPER)))


class Source(unittest.TestCase):
    """What the shell, the build and the page agree on. These run on every OS."""

    def test_the_build_compiles_the_strip(self):
        self.assertIn('HERE / "VolumeStrip.cs"', (EXE / "build.py").read_text(encoding="utf-8"))

    def test_the_windows_build_runs_the_compiled_checks(self):
        workflow = (ROOT / ".github" / "workflows" / "windows-exe.yml").read_text(encoding="utf-8")
        self.assertIn("python -B -m unittest tests.desktop.test_exe_volume_strip", workflow)

    def test_the_shell_docks_the_strip_and_tells_the_page_before_it_loads(self):
        shell = (EXE / "Shell.cs").read_text(encoding="utf-8")
        self.assertIn("new VolumeStrip(Look.Bar, Look.Seam)", shell)
        self.assertIn("volume.Dock = DockStyle.Bottom;", shell)
        self.assertIn("volume.Start();", shell)
        told = shell.index("AddScriptToExecuteOnDocumentCreatedAsync(NativeVolumeScript)")
        self.assertLess(told, shell.index("core.Navigate(Program.PlayerUrl)"), "the page is told before it loads")
        script = re.search(r'NativeVolumeScript = "(.*?)";', shell).group(1)
        self.assertEqual(script, "window.ADHD_NATIVE_VOLUME = true;")

    def test_the_page_reads_the_word_the_shell_sets(self):
        page = (ROOT / "player.html").read_text(encoding="utf-8")
        self.assertIn("if(globalThis.ADHD_NATIVE_VOLUME===true){ box.hidden=true; return }", page)

    def test_the_title_bar_and_the_strip_share_the_seam(self):
        frame = (EXE / "Frame.cs").read_text(encoding="utf-8")
        self.assertIn("new Pen(Look.Seam)) g.DrawLine(line, 0, Height - 1, Width, Height - 1)", frame)
        self.assertIn("Seam = Color.FromArgb(70, 70, 78)", frame)   # the harness's preview uses the same colours

    def test_the_strip_only_reads_the_volume_state(self):
        strip = (EXE / "VolumeStrip.cs").read_text(encoding="utf-8")
        self.assertIn('"http://127.0.0.1:8791/api/volume/state"', strip)
        self.assertEqual(re.findall(r"/api/[a-z/-]+", strip), ["/api/volume/state", "/api/volume/state"])
        self.assertNotIn("POST", strip)
        self.assertNotIn("UploadString", strip)
        self.assertNotRegex(strip, r"\bMethod\s*=")

    def test_the_strip_uses_the_axis_of_the_windows_slider(self):
        strip = (EXE / "VolumeStrip.cs").read_text(encoding="utf-8")
        self.assertIn("Taper = 34.32", strip)
        flow = (ROOT / "volume" / "flow.py").read_text(encoding="utf-8")
        self.assertRegex(flow, r"WINDOWS_HOME\s*=\s*50\b", "the dot at 50 % is the Windows home of the volume flow")


@unittest.skipUnless(CSC.exists(), "needs csc.exe of the .NET Framework (Windows)")
class Compiled(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name)
        harness = cls.folder / "Harness.cs"
        harness.write_text(HARNESS, encoding="utf-8")
        cls.exe = cls.folder / "check.exe"
        command = [str(CSC), "/nologo", "/langversion:5", "/target:exe", f"/out:{cls.exe}", "/reference:System.Drawing.dll",
                   "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll",
                   str(EXE / "VolumeStrip.cs"), str(harness)]
        built = subprocess.run(command, capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError("VolumeStrip.cs does not compile:\n" + built.stdout + built.stderr)

    def run_exe(self, *args):
        done = subprocess.run([str(self.exe), *args], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.splitlines()

    @staticmethod
    def parse(line):
        parts = line.split()
        assert parts[0] == "marks", line
        return parts[1] == "True", *(float(x) for x in parts[2:])

    def marks(self, s):
        return self.parse(self.run_exe("marks", json.dumps(s))[-1])

    def test_marks_sit_on_the_axis_of_the_windows_slider(self):
        known, windows, heard, level = self.marks(state(windowsPct=50, windowsDb=-10.3, gainDb=-6, levelDb=-12))
        self.assertTrue(known)
        self.assertAlmostEqual(windows, 0.5)
        self.assertAlmostEqual(heard, axis(50, -6))
        self.assertAlmostEqual(level, axis(50, -12 + 10.3))

    def test_equal_loudness_stays_at_the_same_place_while_windows_returns_to_50(self):
        # The return to 50 %: Windows goes up by a step and the gain comes down by the same dB, so nothing sounds
        # different, and on the strip neither the heard end nor the level tick moves (#357).
        before = self.marks(state(windowsPct=40, windowsDb=-10.3 - TAPER * math.log10(50 / 40), gainDb=-3, levelDb=-14))
        db_up = TAPER * math.log10(50 / 40)
        after = self.marks(state(windowsPct=50, windowsDb=-10.3, gainDb=-3 - db_up, levelDb=-14))
        self.assertAlmostEqual(before[2], after[2], places=9)
        self.assertAlmostEqual(before[3], after[3], places=9)
        self.assertNotAlmostEqual(before[1], after[1])

    def test_unknown_or_partial_states_draw_nothing_they_do_not_know(self):
        self.assertFalse(self.marks(state(windowsPct=None, windowsDb=None, system=False))[0], "no Windows volume")
        self.assertFalse(self.run_exe("marks", "null")[-1].startswith("marks True"), "no worker")
        known, _, _, level = self.marks(state(levelDb=None))
        self.assertTrue(known)
        self.assertTrue(math.isnan(level), "no level: no tick")
        self.assertEqual(self.marks(state(muted=True))[2], 0, "muted: nothing heard")
        self.assertLessEqual(self.marks(state(levelDb=0, windowsDb=-30, windowsPct=20))[3], 1, "a level past the end sits at the end")
        self.assertEqual(self.marks(state(windowsPct="50"))[0], False, "a value of the wrong kind is not a number")

    def test_a_state_that_does_not_lead_keeps_the_last_gain(self):
        lines = self.run_exe("sequence", json.dumps(state(gainDb=-6)), json.dumps(state(lead=False, gainDb=None, windowsPct=40,
                             windowsDb=-10.3 - TAPER * math.log10(50 / 40))), "null")
        first, second, gone = (self.parse(line) for line in lines)
        self.assertAlmostEqual(second[2], axis(40, -6), msg="the page keeps playing the last gain the owner led with")
        self.assertFalse(gone[0], "the worker went away: nothing shown")

    def pixels(self, s, width=400):
        png = self.folder / f"strip-{abs(hash(json.dumps(s, sort_keys=True)))}-{width}.png"
        layout = self.run_exe("draw", json.dumps(s), str(width), str(png))[-1].split()
        self.assertEqual(layout[0], "layout")
        return read_png(png), [int(x) for x in layout[1:]], png

    def test_the_drawing_puts_each_mark_where_it_belongs(self):
        s = state(windowsPct=60, windowsDb=-7.6, gainDb=-9, levelDb=-14)
        image, (left, width, system_row, heard_row, height), png = self.pixels(s)
        pixel = lambda x, y: image[y][x][:3]
        self.assertEqual(len(image), height)
        self.assertEqual(pixel(200, 0), (70, 70, 78), "the seam line on top")
        x_windows = left + width * 0.6
        x_heard = left + width * axis(60, -9)
        x_level = left + width * axis(60, -14 + 7.6)
        blue, amber, track, light = (0x2f, 0x6a, 0x8a), (0xff, 0xad, 0x74), (0x26, 0x26, 0x26), (0xec, 0xec, 0xec)
        self.assertEqual(pixel(int(x_windows) - 4, system_row), blue, "the system line is blue up to the Windows volume")
        self.assertEqual(pixel(int(x_windows) + 4, system_row), track, "and the faint track after it")
        self.assertEqual(pixel(int(x_heard) - 4, heard_row), amber, "the heard line is amber up to what is heard")
        self.assertEqual(pixel(int(x_heard) + 4, heard_row), track)
        self.assertLess(x_heard, x_windows - 8, "the gain holds the heard line back from the system line")
        for row in (system_row - 4, (system_row + heard_row) // 2, heard_row + 4):
            self.assertEqual(pixel(math.ceil(x_level - 1), row), light, f"the level tick crosses both lines (row {row})")
        self.assertNotEqual(pixel(left + width // 2, system_row + 5), (22, 22, 24), "the 50 % dot under the system line")
        if os.environ.get("ADHD_STRIP_PICTURES") == "1":
            self.print_picture("strip.png", png)
            window = self.folder / "window.png"
            self.run_exe("window", json.dumps(s), str(window))
            self.print_picture("window.png", window)

    def test_an_unknown_volume_draws_only_the_seam(self):
        image, (left, width, system_row, heard_row, height), _ = self.pixels(state(windowsPct=None, windowsDb=None))
        colours = {tuple(px[:3]) for row in image[1:] for px in row}
        self.assertEqual(colours, {(22, 22, 24)}, "nothing but the background under the seam")

    @staticmethod
    def print_picture(name, path):
        data = base64.b64encode(Path(path).read_bytes()).decode()
        chunks = [data[i:i + 3000] for i in range(0, len(data), 3000)]
        for i, chunk in enumerate(chunks, 1):
            print(f"FILE {name} {i}/{len(chunks)} {chunk}")


if __name__ == "__main__":
    unittest.main()
