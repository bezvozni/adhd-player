// The skip key's straight way to the player page (issue #540).
//
// The keys (desktop\windows\hotkeys\keys.py) post every command to the worker, and the worker hands it to the page's
// long poll. The worker shares one Python interpreter with the selection and the archive's threads, so on a busy
// afternoon a skip waited 1-2.4 s before the worker even took it, and the listener heard the old track go on. So the
// keys first hand a skip to this message-only window with WM_COPYDATA, and the shell gives it to its page as a web
// message, which takes no Python at all. The worker still gets the same command: it reaches a browser page and the
// worker's log, and the page drops whichever copy comes second by its press time (player.html keyCommandTwin).
//
// The held skip key's skimstart and skimstop (#545) come this way too (#551): a skim starts as fast as a tap skips.
// So does altxundo (#575), which takes back the skip of a press that turned out to be part of a shortcut.
//
// Only what the window is meant for passes: a JSON object whose cmd is in Commands, with its press time (at). The
// answer to WM_COPYDATA is 1 when the page was handed it, 0 otherwise (no page yet, the page not the player's).
//
// C# 5 only (the csc.exe that ships with Windows).
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace AdhdPlayer
{
    sealed class KeyCommands : NativeWindow
    {
        public const string Title = "ADHD Player key commands";   // keys.py KEY_WINDOW
        public const long Tag = 0x41445850;                        // keys.py KEY_WINDOW_TAG: "ADXP"
        public static readonly string[] Commands = { "altx", "skimstart", "skimstop", "altxundo" };   // keys.py THROUGH_WINDOW
        const int WM_COPYDATA = 0x004A;
        const int MaxBytes = 4096;

        [StructLayout(LayoutKind.Sequential)]
        struct CopyData
        {
            public IntPtr Data;
            public int Bytes;
            public IntPtr Start;
        }

        readonly Func<string, bool> deliver;

        // deliver gets the command as the JSON the page reads, on the thread that made this window (the UI thread),
        // and says whether the page was handed it.
        public KeyCommands(Func<string, bool> deliver)
        {
            this.deliver = deliver;
            var window = new CreateParams();
            window.Caption = Title;
            window.Parent = new IntPtr(-3);   // HWND_MESSAGE: no window on screen, found by its title alone
            CreateHandle(window);
            // The first press would otherwise pay for loading and compiling the JSON reader and writer (about 20 ms on
            // a Windows runner, #573): done here, at the shell's start, instead.
            Clean("{\"cmd\":\"altx\",\"at\":0}");
        }

        // The command as the page gets it, or null when it is none of ours: only cmd and at are kept.
        public static string Clean(string json)
        {
            Dictionary<string, object> body;
            try { body = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(json); }
            catch (Exception) { return null; }
            if (body == null) return null;
            object cmd, at;
            if (!body.TryGetValue("cmd", out cmd) || Array.IndexOf(Commands, cmd as string) < 0) return null;
            var clean = new Dictionary<string, object>();
            clean["cmd"] = cmd;
            if (body.TryGetValue("at", out at) && (at is int || at is long || at is double || at is decimal))
            {
                double value = Convert.ToDouble(at);
                if (!double.IsNaN(value) && !double.IsInfinity(value)) clean["at"] = Math.Round(value);
            }
            clean["via"] = "window";
            return new JavaScriptSerializer().Serialize(clean);
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_COPYDATA && m.LParam != IntPtr.Zero)
            {
                bool taken = false;
                try
                {
                    var copy = (CopyData)Marshal.PtrToStructure(m.LParam, typeof(CopyData));
                    if (copy.Data.ToInt64() == Tag && copy.Bytes > 0 && copy.Bytes <= MaxBytes && copy.Start != IntPtr.Zero)
                    {
                        string command = Clean(Marshal.PtrToStringUni(copy.Start, copy.Bytes / 2));
                        if (command != null) taken = deliver(command);
                    }
                }
                catch (Exception ex) { Program.Log("key window: " + ex.Message); }
                m.Result = new IntPtr(taken ? 1 : 0);
                return;
            }
            base.WndProc(ref m);
        }
    }
}
