// "Войти через GitHub" (The owner 2026-12-08: "лучше авторизацию" instead of a hand-made token file).
//
// GitHub's device flow for a GitHub App: the exe asks github.com for a short code, shows it (and copies it), opens
// github.com/login/device, and polls until the owner has typed the code and pressed Authorize. The token it gets can only do
// what the app may do (Contents: read) on the repositories the app is installed on, so it reads the private repo and
// nothing else. No client secret is involved: the device flow needs only the app's public Client ID.
//
// The token goes to player\state\github-token.txt, the file updates.py (web/core updates) and SelfUpdate.cs (exe
// updates) already read. "Выйти" deletes that file. A github-token.txt beside the exe still works and wins.
//
// The Client ID: ClientIdBuiltIn below, or github-client-id.txt beside the exe (to try another app without a build).
//
// C# 5 only (the csc.exe that ships with Windows).
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace AdhdPlayer
{
    static class GitHubLogin
    {
        // The "ADHD Player updates" GitHub App (Contents: read-only, device flow on, user tokens do not expire).
        const string ClientIdBuiltIn = "Iv23licRnQcGpTa98DZx";

        public static string TokenFile
        {
            get { return Path.Combine(Path.Combine(Program.Root, "state"), "github-token.txt"); }
        }

        public static string ClientId()
        {
            try
            {
                string file = Path.Combine(Program.Home, "github-client-id.txt");
                if (File.Exists(file))
                {
                    string id = File.ReadAllText(file).Trim().TrimStart('﻿');
                    if (id != "") return id;
                }
            }
            catch (IOException) { }
            return ClientIdBuiltIn;
        }

        public static bool SignedIn()
        {
            try { return File.Exists(TokenFile) && File.ReadAllText(TokenFile).Trim() != ""; }
            catch (IOException) { return false; }
        }

        public static void SignOut()
        {
            try { if (File.Exists(TokenFile)) File.Delete(TokenFile); }
            catch (IOException ex) { Program.Log("github sign-out " + ex.Message); }
        }

        // POST a form to github.com and read the JSON answer. GitHub answers 200 with {"error": ...} while waiting.
        internal static Dictionary<string, object> Post(string url, string form)
        {
            ServicePointManager.SecurityProtocol |= (SecurityProtocolType)3072;   // TLS 1.2
            var request = (HttpWebRequest)WebRequest.Create(url);
            request.Method = "POST";
            request.UserAgent = "adhd-player-exe";
            request.Accept = "application/json";
            request.ContentType = "application/x-www-form-urlencoded";
            request.Timeout = 30000;
            byte[] body = Encoding.ASCII.GetBytes(form);
            using (var stream = request.GetRequestStream()) stream.Write(body, 0, body.Length);
            string text;
            try
            {
                using (var response = request.GetResponse())
                using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                    text = reader.ReadToEnd();
            }
            catch (WebException ex)
            {
                if (ex.Response == null) throw;
                using (var reader = new StreamReader(ex.Response.GetResponseStream(), Encoding.UTF8))
                    text = reader.ReadToEnd();
            }
            return new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(text);
        }

        internal static string Field(Dictionary<string, object> map, string key)
        {
            object v;
            return map != null && map.TryGetValue(key, out v) && v != null ? Convert.ToString(v) : "";
        }

        internal static void Save(string token)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(TokenFile));
            File.WriteAllText(TokenFile, token + "\n", new UTF8Encoding(false));
        }
    }

    // The small dark window with the code. Closing it stops the waiting.
    sealed class GitHubLoginForm : Form
    {
        readonly Label code, status;
        readonly Button open;
        readonly Action done;
        string verifyUrl = "https://github.com/login/device";
        volatile bool closed;

        public GitHubLoginForm(Action done)
        {
            this.done = done;
            Text = "Вход в GitHub";
            FormBorderStyle = FormBorderStyle.FixedToolWindow;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(340, 190);
            BackColor = Look.Bar;
            ForeColor = Look.Text;
            Font = new Font("Segoe UI", 9.5f);
            TopMost = true;

            var hint = new Label { Text = "Введи этот код на github.com и нажми Authorize:", AutoSize = false,
                                   Bounds = new Rectangle(16, 14, 308, 20) };
            code = new Label { Text = "…", AutoSize = false, Bounds = new Rectangle(16, 38, 308, 44),
                               Font = new Font("Consolas", 22f, FontStyle.Bold), ForeColor = Color.White,
                               TextAlign = ContentAlignment.MiddleCenter, Cursor = Cursors.Hand };
            code.Click += delegate { Copy(); };
            open = new Button { Text = "Открыть GitHub", Bounds = new Rectangle(16, 92, 308, 32), FlatStyle = FlatStyle.Flat,
                                BackColor = Look.Accent, ForeColor = Color.White, Enabled = false };
            open.FlatAppearance.BorderSize = 0;
            open.Click += delegate { Browse(); };
            status = new Label { Text = "Спрашиваю код у GitHub…", AutoSize = false, Bounds = new Rectangle(16, 134, 308, 44),
                                 ForeColor = Look.Dim };
            Controls.Add(hint);
            Controls.Add(code);
            Controls.Add(open);
            Controls.Add(status);
            FormClosed += delegate { closed = true; };
            Shown += delegate { ThreadPool.QueueUserWorkItem(delegate { Run(); }); };
        }

        void Copy()
        {
            try { if (code.Text.Length > 2) Clipboard.SetText(code.Text); } catch (Exception) { }
        }

        void Browse()
        {
            try { Process.Start(verifyUrl); } catch (Exception ex) { Program.Log("github login browser " + ex.Message); }
        }

        void Ui(Action action)
        {
            if (closed || !IsHandleCreated) return;
            try { BeginInvoke((MethodInvoker)delegate { if (!closed) action(); }); }
            catch (InvalidOperationException) { }
        }

        void Fail(string text)
        {
            Ui(delegate { status.Text = text; status.ForeColor = Look.Accent; open.Enabled = false; });
        }

        void Run()
        {
            string clientId = GitHubLogin.ClientId();
            if (clientId == "") { Fail("Не задан Client ID приложения GitHub (github-client-id.txt рядом с exe)."); return; }
            Dictionary<string, object> start;
            try { start = GitHubLogin.Post("https://github.com/login/device/code", "client_id=" + Uri.EscapeDataString(clientId)); }
            catch (Exception ex) { Fail("GitHub не ответил: " + ex.Message); return; }
            string device = GitHubLogin.Field(start, "device_code"), user = GitHubLogin.Field(start, "user_code");
            if (device == "" || user == "")
            {
                string err = GitHubLogin.Field(start, "error");
                Fail(err == "device_flow_disabled" ? "В настройках приложения GitHub не включён Device Flow."
                                                   : "GitHub не дал код: " + (err == "" ? "?" : err));
                return;
            }
            if (GitHubLogin.Field(start, "verification_uri") != "") verifyUrl = GitHubLogin.Field(start, "verification_uri");
            int interval, expires;
            if (!int.TryParse(GitHubLogin.Field(start, "interval"), out interval) || interval < 1) interval = 5;
            if (!int.TryParse(GitHubLogin.Field(start, "expires_in"), out expires) || expires < 60) expires = 900;
            Ui(delegate
            {
                code.Text = user;
                Copy();
                open.Enabled = true;
                status.Text = "Код скопирован. Жду подтверждения на github.com…";
                Browse();
            });

            DateTime until = DateTime.UtcNow.AddSeconds(expires);
            string form = "client_id=" + Uri.EscapeDataString(clientId) + "&device_code=" + Uri.EscapeDataString(device) +
                          "&grant_type=" + Uri.EscapeDataString("urn:ietf:params:oauth:grant-type:device_code");
            while (!closed && DateTime.UtcNow < until)
            {
                Thread.Sleep(interval * 1000);
                if (closed) return;
                Dictionary<string, object> answer;
                try { answer = GitHubLogin.Post("https://github.com/login/oauth/access_token", form); }
                catch (Exception ex) { Program.Log("github login poll " + ex.Message); continue; }
                string token = GitHubLogin.Field(answer, "access_token");
                if (token != "")
                {
                    try { GitHubLogin.Save(token); }
                    catch (Exception ex) { Fail("Не смог сохранить токен: " + ex.Message); return; }
                    Program.Log("github sign-in ok");
                    Ui(delegate
                    {
                        status.Text = "Готово, обновления подключены.";
                        status.ForeColor = Color.FromArgb(90, 190, 110);
                        open.Enabled = false;
                        if (done != null) done();
                        var timer = new System.Windows.Forms.Timer { Interval = 1500 };
                        timer.Tick += delegate { timer.Dispose(); Close(); };
                        timer.Start();
                    });
                    return;
                }
                string error = GitHubLogin.Field(answer, "error");
                if (error == "authorization_pending") continue;
                if (error == "slow_down")
                {
                    int next;
                    interval = int.TryParse(GitHubLogin.Field(answer, "interval"), out next) && next > interval ? next : interval + 5;
                    continue;
                }
                if (error == "access_denied") { Fail("Вход отменён на github.com."); return; }
                if (error == "expired_token") break;
                Fail("GitHub: " + (error == "" ? "неизвестный ответ" : error));
                return;
            }
            if (!closed) Fail("Код устарел. Закрой окно и нажми «Войти через GitHub» ещё раз.");
        }
    }
}
