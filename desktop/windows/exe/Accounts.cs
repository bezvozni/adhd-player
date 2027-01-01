// Sign-ins in the tray menu (2026-12-08: Google Drive and YouTube Music sign-ins are easy to find).
//
// Accounts polls the worker's /api/accounts (Google Drive: login ok / expired / none; YouTube Music: signed in
// or not; which ffmpeg the player uses; what the player costs the computer) and posts the requests: /api/drive-login
// renews or makes the Drive login in the browser, /api/ffmpeg installs or updates ffmpeg (ffmpeg_tool.py; the exe does
// not carry it).
//
// YouTubeLoginForm signs in to YouTube Music inside the exe itself, so a PC needs no Firefox: music.youtube.com opens
// in a WebView2 window with its own profile (player\webview-signin); once the site has its signed-in cookie (SAPISID),
// the youtube.com and google.com cookies go to <root>\state\accounts\cookies.json, which accounts.py prefers over the
// music Firefox profile. Nothing is printed or logged; the file stays in the player's data folder.
//
// C# 5 only (the csc.exe that ships with Windows).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace AdhdPlayer
{
    static class Accounts
    {
        static Dictionary<string, object> state;
        static Control ui;
        static System.Threading.Timer timer;
        public static event EventHandler Changed;

        public static void Start(Control owner)
        {
            ui = owner;
            timer = new System.Threading.Timer(delegate { Fetch(); }, null, 5000, 30000);
        }

        public static void Refresh() { ThreadPool.QueueUserWorkItem(delegate { Fetch(); }); }

        // The exe names itself on every poll (#253): its pid and the folder of its WebView2 profiles (player\webview,
        // webview-signin), so the load the worker reports counts this process and its window, also when the worker runs
        // from another folder (--root, ADHD_PLAYER_ROOT). An older worker ignores the query.
        static string Whoami
        {
            get
            {
                using (var me = System.Diagnostics.Process.GetCurrentProcess())
                    return "?exe=" + me.Id + "&webview=" + Uri.EscapeDataString(Path.Combine(Program.Home, "player"));
            }
        }

        static void Fetch()
        {
            Dictionary<string, object> data = null;
            try
            {
                using (var web = new WebClient())
                {
                    web.Encoding = Encoding.UTF8;
                    data = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                        web.DownloadString(Program.PlayerUrl + "api/accounts" + Whoami));
                }
            }
            catch (Exception) { data = null; }
            try
            {
                if (ui != null && ui.IsHandleCreated)
                    ui.BeginInvoke((MethodInvoker)delegate { state = data; if (Changed != null) Changed(null, EventArgs.Empty); });
            }
            catch (InvalidOperationException) { }
        }

        public static string Text(string key)
        {
            object v;
            return state != null && state.TryGetValue(key, out v) && v != null ? Convert.ToString(v) : "";
        }

        public static void Post(string path) { Post(path, "{}"); }

        public static void Post(string path, string body)
        {
            ThreadPool.QueueUserWorkItem(delegate
            {
                try
                {
                    using (var web = new WebClient())
                    {
                        web.Headers[HttpRequestHeader.ContentType] = "application/json";
                        web.UploadString(Program.PlayerUrl + path, body);
                    }
                }
                catch (Exception ex) { Program.Log(path + " " + ex.Message); }
                Thread.Sleep(1500);
                Fetch();
            });
        }

        public static string CookieFile
        {
            get { return Path.Combine(Path.Combine(Path.Combine(Program.Root, "state"), "accounts"), "cookies.json"); }
        }

        // Replace the saved cookies of these sites, keep the others.
        public static void SaveCookies(List<CoreWebView2Cookie> cookies, string[] sites)
        {
            var rows = new List<Dictionary<string, object>>();
            var json = new JavaScriptSerializer();
            try
            {
                if (File.Exists(CookieFile))
                    foreach (var row in json.Deserialize<List<Dictionary<string, object>>>(File.ReadAllText(CookieFile)))
                        if (!Matches(Convert.ToString(row["domain"]), sites)) rows.Add(row);
            }
            catch (Exception) { rows.Clear(); }
            foreach (var c in cookies)
            {
                if (!Matches(c.Domain, sites)) continue;
                var row = new Dictionary<string, object>();
                row["domain"] = c.Domain;
                row["name"] = c.Name;
                row["value"] = c.Value;
                row["path"] = c.Path;
                row["secure"] = c.IsSecure;
                rows.Add(row);
            }
            Directory.CreateDirectory(Path.GetDirectoryName(CookieFile));
            string temp = CookieFile + ".tmp";
            File.WriteAllText(temp, json.Serialize(rows), new UTF8Encoding(false));
            if (File.Exists(CookieFile)) File.Delete(CookieFile);
            File.Move(temp, CookieFile);
        }

        static bool Matches(string domain, string[] sites)
        {
            string d = (domain ?? "").TrimStart('.');
            foreach (var site in sites) if (d == site || d.EndsWith("." + site, StringComparison.Ordinal)) return true;
            return false;
        }
    }

    sealed class YouTubeLoginForm : Form
    {
        const string Start = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fmusic.youtube.com%2F";
        readonly WebView2 page = new WebView2();
        readonly Label status = new Label();
        bool saved;

        public YouTubeLoginForm()
        {
            Text = "Вход в YouTube Music";
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(520, 700);
            BackColor = Look.Bar;
            status.Dock = DockStyle.Bottom;
            status.Height = 26;
            status.ForeColor = Look.Text;
            status.Font = new Font("Segoe UI", 9f);
            status.TextAlign = ContentAlignment.MiddleLeft;
            status.Padding = new Padding(8, 0, 0, 0);
            status.Text = "Войди в аккаунт Google, которым пользуешься в YouTube Music.";
            page.Dock = DockStyle.Fill;
            Controls.Add(page);
            Controls.Add(status);
            Shown += delegate { Open(); };
        }

        async void Open()
        {
            try
            {
                try { CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(Program.Runtime, "webview2")); }
                catch (Exception) { }   // already set: the player window opened first
                string profile = Path.Combine(Path.Combine(Program.Home, "player"), "webview-signin");
                var env = await CoreWebView2Environment.CreateAsync(null, profile, null);
                await page.EnsureCoreWebView2Async(env);
                page.CoreWebView2.NavigationCompleted += delegate { Check(); };
                page.CoreWebView2.Navigate(Start);
            }
            catch (Exception ex)
            {
                status.Text = "Окно входа не открылось: " + ex.Message;
                status.ForeColor = Look.Accent;
                Program.Log("youtube sign-in " + ex.Message);
            }
        }

        async void Check()
        {
            if (saved || page.CoreWebView2 == null) return;
            string at = page.CoreWebView2.Source ?? "";
            if (!at.StartsWith("https://music.youtube.com", StringComparison.Ordinal)) return;
            try
            {
                var all = new List<CoreWebView2Cookie>();
                all.AddRange(await page.CoreWebView2.CookieManager.GetCookiesAsync("https://music.youtube.com"));
                all.AddRange(await page.CoreWebView2.CookieManager.GetCookiesAsync("https://www.youtube.com"));
                all.AddRange(await page.CoreWebView2.CookieManager.GetCookiesAsync("https://accounts.google.com"));
                bool signedIn = false;
                foreach (var c in all) if (c.Name == "SAPISID" && c.Value != "") signedIn = true;
                if (!signedIn) return;   // still on the sign-in pages, or music.youtube.com without an account
                var unique = new Dictionary<string, CoreWebView2Cookie>();
                foreach (var c in all) unique[c.Domain + "|" + c.Path + "|" + c.Name] = c;
                Accounts.SaveCookies(new List<CoreWebView2Cookie>(unique.Values), new[] { "youtube.com", "google.com" });
                saved = true;
                Program.Log("youtube sign-in saved");
                status.Text = "Готово: вход в YouTube Music сохранён.";
                status.ForeColor = Color.FromArgb(90, 190, 110);
                Accounts.Refresh();
                var timer = new System.Windows.Forms.Timer { Interval = 1500 };
                timer.Tick += delegate { timer.Dispose(); Close(); };
                timer.Start();
            }
            catch (Exception ex)
            {
                status.Text = "Не смог сохранить вход: " + ex.Message;
                status.ForeColor = Look.Accent;
            }
        }
    }
}
