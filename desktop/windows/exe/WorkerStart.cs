// How the exe waits for its worker (issue #294).
//
// The shell starts "music.py ensure-worker" and waits until the worker answers /api/ping. Two things used to end the
// window's one wait with "The local player did not start" for good, although the worker answered seconds later, and
// nothing tried again until the listener quit the exe:
//   - ensure-worker leaves at once, with exit code 0, when another worker already holds cache\worker.lock: one that
//     autostart (--background) began and that is still before its server, or one that answers a ping slower than the
//     ping's 1.5 s. The shell took that exit for a failure.
//   - a start longer than the wait (the imports, then the work the worker does before its server: issue #89).
// So an exit with code 0 now means that a worker is already there, and the wait goes on until its deadline; and the
// window, while Python is there, keeps waiting after the deadline and opens the player as soon as the worker answers.
//
// No dependency on the rest of the shell: tests/desktop/test_exe_worker_start.py compiles this file with a small
// harness and runs it on a made-up clock. C# 5 only.
using System;

namespace AdhdPlayer
{
    static class WorkerStart
    {
        public const int PingEveryMs = 300;          // right after the shell started the worker
        public const int WindowPingEveryMs = 2000;   // while the window keeps waiting after that

        // After the shell started "music.py ensure-worker": true as soon as the worker answers a ping. False when the
        // child failed (an exit code other than 0) and nothing answers, or when nothing answered within wait.
        public static bool Wait(Func<bool> ping, Func<bool> exited, Func<int> exitCode, TimeSpan wait,
                                Func<DateTime> now, Action<int> sleep, Action<string> log)
        {
            DateTime until = now() + wait;
            bool another = false;
            while (now() < until)
            {
                if (ping()) { log("worker ready"); return true; }
                if (!another && exited())
                {
                    int code = exitCode();
                    if (code != 0)
                    {
                        if (ping()) { log("worker ready"); return true; }
                        log("worker exited with code " + code);
                        return false;
                    }
                    // Another worker holds the lock: the one that answers soon. Keep waiting for it.
                    log("ensure-worker exited with code 0: another worker holds the lock; waiting for it to answer");
                    another = true;
                }
                sleep(PingEveryMs);
            }
            log("worker did not answer within " + wait.TotalSeconds + " s");
            return false;
        }

        // The window's wait once Wait gave up while Python is there: a ping every WindowPingEveryMs until the worker
        // answers. True when it answered; false only when stop() says to give up (the player is quitting).
        public static bool KeepWaiting(Func<bool> ping, Func<bool> stop, Action<int> sleep)
        {
            while (!stop())
            {
                if (ping()) return true;
                sleep(WindowPingEveryMs);
            }
            return false;
        }
    }
}
