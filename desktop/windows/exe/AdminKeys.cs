// The player keys over administrator windows (docs/adr/0008): turning admin_keys_helper.c on and off.
//
// On: Windows asks for consent once; then ADHDPlayer.exe, started as administrator with --admin-keys on, puts the
// helper into Program Files, where no ordinary program can change it, and registers a scheduled task that may run it
// with administrator rights. From then on keys.py starts that task without a question. The task has no trigger, so
// nothing runs as administrator while the player is off. Off removes both.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Principal;
using System.Text;
using System.Threading;

namespace AdhdPlayer
{
    static class AdminKeys
    {
        public const string TaskName = "ADHD Player keys";    // keys.py starts it by this name
        const string Version = "1";                           // raise it with every change of admin_keys_helper.c
        const string Resource = "AdhdPlayer.AdminKeysHelper.exe";

        static string Folder
        {
            get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "ADHD Player keys"); }
        }
        static string Helper { get { return Path.Combine(Folder, "ADHDPlayerKeys.exe"); } }

        static string Installed { get { return Path.Combine(Folder, "version.txt"); } }
        static string Definition { get { return Path.Combine(Folder, "task.xml"); } }

        // False in an exe built without a C compiler (build.py).
        public static bool Available { get { return Assembly.GetExecutingAssembly().GetManifestResourceInfo(Resource) != null; } }
        public static bool On { get { return File.Exists(Helper); } }

        // On, but put there by an exe with another helper.
        public static bool Outdated
        {
            get
            {
                try { return On && Available && File.ReadAllText(Installed) != Version; }
                catch (Exception) { return false; }
            }
        }

        // From the tray menu: the same exe again, as administrator. False when the listener said no to Windows.
        public static bool Ask(bool on)
        {
            var start = new ProcessStartInfo(Program.Exe, "--admin-keys " + (on ? "on " : "off ") + WindowsIdentity.GetCurrent().User.Value);
            start.UseShellExecute = true;
            start.Verb = "runas";
            try
            {
                using (var process = Process.Start(start))
                {
                    process.WaitForExit();
                    Program.Log("keys over administrator windows: " + (on ? "on" : "off") + ", exit code " + process.ExitCode);
                    return process.ExitCode == 0;
                }
            }
            catch (System.ComponentModel.Win32Exception ex)
            {
                Program.Log("keys over administrator windows: " + ex.Message);
                return false;
            }
        }

        // As administrator (Main, --admin-keys on|off <the listener's SID>). The SID is an argument because on a PC
        // where somebody else's password was typed into the consent window this process is not the listener.
        public static int Apply(string action, string user)
        {
            try
            {
                var sid = new SecurityIdentifier(user);       // also keeps anything else out of the task's text
                Schtasks("/End /TN \"" + TaskName + "\"");
                Schtasks("/Delete /F /TN \"" + TaskName + "\"");
                foreach (var old in Process.GetProcessesByName("ADHDPlayerKeys"))
                    using (old) { try { old.Kill(); old.WaitForExit(5000); } catch (Exception) { } }
                if (action != "on") { Remove(); return 0; }
                Directory.CreateDirectory(Folder);
                Retry(delegate
                {
                    using (var source = Assembly.GetExecutingAssembly().GetManifestResourceStream(Resource))
                    using (var target = File.Create(Helper)) source.CopyTo(target);
                });
                File.WriteAllText(Installed, Version);
                File.WriteAllText(Definition, TaskXml(sid.Value), Encoding.Unicode);
                int code = Schtasks("/Create /F /TN \"" + TaskName + "\" /XML \"" + Definition + "\"");
                File.Delete(Definition);
                if (code != 0) Remove();                      // On means that the task is there
                else code = Schtasks("/Run /TN \"" + TaskName + "\"");
                return code;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine(ex);
                try { Remove(); } catch (Exception) { }       // no tick in the menu without a task
                return 6;
            }
        }

        static void Remove()
        {
            if (!Directory.Exists(Folder)) return;
            foreach (string file in new[] { Helper, Installed, Definition }) Retry(delegate { File.Delete(file); });
            Directory.Delete(Folder);
        }

        // The listener may read and start the task; only administrators may change it.
        static string TaskXml(string sid)
        {
            return "<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n" +
                "<Task version=\"1.2\" xmlns=\"http://schemas.microsoft.com/windows/2004/02/mit/task\">" +
                "<RegistrationInfo><Description>Hands the two ADHD Player keys to the player while a window of a program started as administrator is active.</Description>" +
                "<SecurityDescriptor>O:BAG:BAD:P(A;;FA;;;BA)(A;;FA;;;SY)(A;;FRFX;;;" + sid + ")</SecurityDescriptor></RegistrationInfo>" +
                "<Principals><Principal id=\"Listener\"><UserId>" + sid + "</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>" +
                "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>" +
                "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>5</Priority></Settings>" +
                "<Actions Context=\"Listener\"><Exec><Command>" + System.Security.SecurityElement.Escape(Helper) + "</Command></Exec></Actions></Task>";
        }

        static int Schtasks(string arguments)
        {
            var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "schtasks.exe"), arguments);
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            using (var process = Process.Start(start)) { process.WaitForExit(); return process.ExitCode; }
        }

        static void Retry(Action action)                      // the ended helper lets go of its file a moment later
        {
            for (int i = 0; ; i++)
                try { action(); return; }
                catch (Exception) { if (i >= 20) throw; Thread.Sleep(200); }
        }
    }
}
