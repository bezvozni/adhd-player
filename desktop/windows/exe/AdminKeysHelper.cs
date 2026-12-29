// ADHDPlayerKeys.exe: hands the two player keys to keys.py while a program started as administrator is active
// (docs/adr/0008). Windows keeps the keyboard away from ordinary programs then, and the keys are an ordinary program.
//
// A separate small program, not a mode of ADHDPlayer.exe, because it is the only part of the player that runs as
// administrator: what it can do has to be readable in one sitting. It has no network, no files and no arguments.
// It sends keys.py only
//   - the presses and releases of the two player keys, and only when those keys type nothing (Ctrl, F-keys, ...), so
//     another program that names itself "ADHDPlayerKeys" cannot use this one to read what is typed;
//   - "some other key went down", without saying which, and only while a player key is held: that makes Ctrl+C a
//     shortcut and not a tap.
// It says nothing while an ordinary window is active, because keys.py hears the keys itself then. It ends by itself
// when keys.py has been gone for a while; keys.py starts it again through the scheduled task (AdminKeys.cs).
//
// C# 5, compiled by build.py into the exe's resources.
using System;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("ADHD Player: keys over administrator windows")]
[assembly: AssemblyProduct("ADHD Player")]
[assembly: AssemblyFileVersion("1.0.0.0")]   // AdminKeys.Version: raise both, so the menu offers the new one

namespace AdhdPlayer
{
    sealed class AdminKeysHelper : NativeWindow
    {
        const string KeysClass = "ADHDPlayerKeys";            // the window of keys.py
        const string Title = "ADHD Player keys helper";       // keys.py looks for it to see whether this runs
        const int WM_INPUT = 0x00FF, WM_TIMER = 0x0113, GoneAfterMs = 30000;

        readonly uint message = RegisterWindowMessage("ADHDPlayerKeyEvent");
        readonly bool[] held = new bool[2];                   // the volume key, the next-track key
        DateTime seen = DateTime.UtcNow;

        [STAThread]
        static void Main()
        {
            Application.Run(new ApplicationContextOf(new AdminKeysHelper()));
        }

        sealed class ApplicationContextOf : ApplicationContext
        {
            readonly AdminKeysHelper helper;                  // kept alive with the message loop
            public ApplicationContextOf(AdminKeysHelper helper) { this.helper = helper; }
        }

        AdminKeysHelper()
        {
            CreateHandle(new CreateParams { Caption = Title });
            var keyboard = new RAWINPUTDEVICE { page = 1, usage = 6, flags = 0x100, target = Handle };   // RIDEV_INPUTSINK
            if (!RegisterRawInputDevices(ref keyboard, 1, Marshal.SizeOf(typeof(RAWINPUTDEVICE)))) Environment.Exit(2);
            SetTimer(Handle, (IntPtr)1, 5000, IntPtr.Zero);
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == WM_INPUT) Input(m.LParam);
            else if (m.Msg == WM_TIMER)
            {
                if (FindWindow(KeysClass, null) != IntPtr.Zero) seen = DateTime.UtcNow;
                else if ((DateTime.UtcNow - seen).TotalMilliseconds > GoneAfterMs) Environment.Exit(0);
            }
            base.WndProc(ref m);
        }

        void Input(IntPtr handle)
        {
            RAWINPUT raw;
            int size = Marshal.SizeOf(typeof(RAWINPUT));
            if (GetRawInputData(handle, 0x10000003, out raw, ref size, Marshal.SizeOf(typeof(RAWINPUTHEADER))) <= 0) return;
            if (raw.header.type != 1 || raw.key.vk >= 0xFF) return;
            bool up = (raw.key.flags & 1) != 0;
            int vk = Sided(raw.key.vk, raw.key.scan, raw.key.flags);
            IntPtr keys = FindWindow(KeysClass, null);
            if (keys == IntPtr.Zero) return;
            int which = vk == PlayerKey(keys, "ADHDPlayerVolumeKey") ? 0 : vk == PlayerKey(keys, "ADHDPlayerSkipKey") ? 1 : -1;
            if (which >= 0) held[which] = !up;
            if (which < 0 && (up || !(held[0] || held[1]))) return;
            if (!KeysAreDeaf(keys)) return;
            PostMessage(keys, message, (IntPtr)(which < 0 ? 0 : vk), (IntPtr)(up ? 1 : 0));
        }

        // The key keys.py listens to, as it wrote it on its own window; 0 for a key that types something.
        static int PlayerKey(IntPtr keys, string name)
        {
            int vk = (int)GetProp(keys, name);
            return TypesNothing(vk) ? vk : 0;
        }

        static bool TypesNothing(int vk)
        {
            return vk >= 0x10 && vk <= 0x14        // Shift, Ctrl, Alt, Pause, Caps Lock
                || vk >= 0x21 && vk <= 0x2D        // Page Up ... Insert
                || vk >= 0x5B && vk <= 0x5F        // Windows, Menu, Sleep
                || vk >= 0x70 && vk <= 0x87        // F1 ... F24
                || vk == 0x90 || vk == 0x91        // Num Lock, Scroll Lock
                || vk >= 0xA0 && vk <= 0xB7;       // left and right Shift, Ctrl, Alt; browser, volume and media keys
        }

        // As keys.py `sided`: Raw Input reports Ctrl, Alt and Shift without their side.
        static int Sided(int vk, int scan, int flags)
        {
            if (vk == 0x11) return (flags & 2) != 0 ? 0xA3 : 0xA2;
            if (vk == 0x12) return (flags & 2) != 0 ? 0xA5 : 0xA4;
            if (vk == 0x10) return scan == 0x36 ? 0xA1 : 0xA0;
            return vk;
        }

        // Windows gives a program no keys while a window of a higher integrity level is active.
        static bool KeysAreDeaf(IntPtr keys)
        {
            IntPtr active = GetForegroundWindow();
            return active != IntPtr.Zero && Integrity(active) > Integrity(keys);
        }

        // The integrity level of the program that owns a window; the highest when Windows does not tell.
        static int Integrity(IntPtr window)
        {
            int pid;
            GetWindowThreadProcessId(window, out pid);
            IntPtr process = OpenProcess(0x1000, false, pid), token = IntPtr.Zero, label = IntPtr.Zero;
            try
            {
                if (process == IntPtr.Zero || !OpenProcessToken(process, 8, out token)) return int.MaxValue;
                int size;
                GetTokenInformation(token, 25, IntPtr.Zero, 0, out size);
                label = Marshal.AllocHGlobal(size);
                if (!GetTokenInformation(token, 25, label, size, out size)) return int.MaxValue;
                IntPtr sid = Marshal.ReadIntPtr(label);
                return Marshal.ReadInt32(GetSidSubAuthority(sid, Marshal.ReadByte(GetSidSubAuthorityCount(sid)) - 1));
            }
            finally
            {
                if (label != IntPtr.Zero) Marshal.FreeHGlobal(label);
                if (token != IntPtr.Zero) CloseHandle(token);
                if (process != IntPtr.Zero) CloseHandle(process);
            }
        }

        [StructLayout(LayoutKind.Sequential)]
        struct RAWINPUTDEVICE { public ushort page, usage; public uint flags; public IntPtr target; }
        [StructLayout(LayoutKind.Sequential)]
        struct RAWINPUTHEADER { public int type, size; public IntPtr device, wparam; }
        [StructLayout(LayoutKind.Sequential)]
        struct RAWKEYBOARD { public ushort scan, flags, reserved, vk; public uint message, extra; public ulong padding; }
        [StructLayout(LayoutKind.Sequential)]
        struct RAWINPUT { public RAWINPUTHEADER header; public RAWKEYBOARD key; }

        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern uint RegisterWindowMessage(string name);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindow(string type, string title);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr GetProp(IntPtr window, string name);
        [DllImport("user32.dll")] static extern bool PostMessage(IntPtr window, uint message, IntPtr w, IntPtr l);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int pid);
        [DllImport("user32.dll")] static extern IntPtr SetTimer(IntPtr window, IntPtr id, uint ms, IntPtr callback);
        [DllImport("user32.dll")] static extern bool RegisterRawInputDevices(ref RAWINPUTDEVICE device, int count, int size);
        [DllImport("user32.dll")] static extern int GetRawInputData(IntPtr handle, uint command, out RAWINPUT data, ref int size, int header);
        [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
        [DllImport("advapi32.dll")] static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
        [DllImport("advapi32.dll")] static extern bool GetTokenInformation(IntPtr token, int kind, IntPtr data, int size, out int needed);
        [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthorityCount(IntPtr sid);
        [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthority(IntPtr sid, int index);
    }
}
