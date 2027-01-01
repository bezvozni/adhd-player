"""#545: the held skip key's skimstart and skimstop in the worker (server.post_cmd, server.get_cmd, page_bus.send_held).
A page that can skim says so in its poll (skim=shown or skim=hidden) and gets both as they are; any other page gets
pausetoggle for skimstart, as every hold was before #544, and nothing for skimstop. The answer tells the keys what
went to the page, so their corner label can say when the hold paused."""
import queue
import time
import unittest
from unittest.mock import MagicMock, patch

import page_bus
import server


class HeldSkipKey(unittest.TestCase):

    def setUp(self):
        self.saved = [dict(page_bus._queues), dict(page_bus._seen), dict(page_bus._skims), page_bus._active[0]]
        for table in (page_bus._queues, page_bus._seen, page_bus._skims):
            table.clear()
        page_bus._queues["p1"], page_bus._seen["p1"], page_bus._active[0] = queue.Queue(), time.time(), "p1"

    def tearDown(self):
        for table, old in zip((page_bus._queues, page_bus._seen, page_bus._skims), self.saved):
            table.clear()
            table.update(old)
        page_bus._active[0] = self.saved[3]

    def poll(self, skim=None):
        """The page's long poll; what it got, as the page reads it."""
        handler, qs = MagicMock(), {"pid": ["p1"]}
        if skim is not None:
            qs["skim"] = [skim]
        with patch.object(page_bus, "poll_command", side_effect=lambda pid, **_: self.take(pid)):
            server.get_cmd(handler, qs)
        return handler._json.call_args.args[0]

    def take(self, pid):
        try:
            return page_bus.commands_for(pid).get_nowait()
        except queue.Empty:
            return None

    def post(self, body):
        handler = MagicMock()
        with patch.object(server.volume_owner, "running", return_value=None):
            server.post_cmd(handler, body)
        return handler

    def answer(self, handler):
        return handler._json.call_args.args[0] if handler._json.called else None

    def test_a_page_that_can_skim_gets_skimstart_and_skimstop_with_their_moments(self):
        self.poll("shown")
        handler = self.post({"cmd": "skimstart", "at": 1_800_000_000_000})
        self.assertEqual(self.answer(handler), {"ok": True, "to": "skimstart", "shown": True})
        got = self.poll("shown")
        self.assertEqual((got["cmd"], got["at"]), ("skimstart", 1_800_000_000_000))
        handler = self.post({"cmd": "skimstop", "at": 1_800_000_002_500})
        self.assertEqual(self.answer(handler), {"ok": True, "to": "skimstop", "shown": True})
        got = self.poll("shown")
        self.assertEqual((got["cmd"], got["at"]), ("skimstop", 1_800_000_002_500))

    def test_a_hidden_page_that_can_skim_still_gets_skimstart_and_the_answer_says_hidden(self):
        self.poll("hidden")             # the page decides: hidden, it pauses or resumes itself
        self.assertEqual(self.answer(self.post({"cmd": "skimstart", "at": 1})),
                         {"ok": True, "to": "skimstart", "shown": False})
        self.assertEqual(self.poll("hidden")["cmd"], "skimstart")

    def test_a_page_that_cannot_skim_gets_a_pause_and_no_skimstop(self):
        self.poll()                     # no skim= in its poll: a page older than #544
        self.assertEqual(self.answer(self.post({"cmd": "skimstart", "at": 1})),
                         {"ok": True, "to": "pausetoggle", "shown": None})
        self.assertEqual(self.poll()["cmd"], "pausetoggle")
        self.assertEqual(self.answer(self.post({"cmd": "skimstop", "at": 2})),
                         {"ok": True, "to": None, "shown": None})
        self.assertIsNone(self.poll()["cmd"])

    def test_the_latest_poll_says_whether_the_window_shows(self):
        self.poll("shown")
        self.poll("hidden")
        self.assertEqual(self.answer(self.post({"cmd": "skimstart"}))["shown"], False)
        self.poll("shown")
        self.assertEqual(self.answer(self.post({"cmd": "skimstop"}))["shown"], True)

    def test_a_poll_without_skim_withdraws_the_claim(self):
        """Review of #545: a page swapped in place keeps its id; a build that cannot skim must get a pause again."""
        self.poll("shown")
        self.poll()
        self.assertEqual(self.answer(self.post({"cmd": "skimstart"}))["to"], "pausetoggle")

    def test_the_claims_of_pages_gone_for_good_go(self):
        page_bus._skims["gone"] = True                 # a page that timed out instead of saying goodbye
        self.poll("shown")
        self.assertEqual(set(page_bus._skims), {"p1"})

    def test_another_skim_value_is_no_claim_to_skim(self):
        for value in ("", "yes", "1"):
            page_bus._skims.clear()
            self.poll(value)
            self.assertEqual(self.answer(self.post({"cmd": "skimstart"}))["to"], "pausetoggle", value)
            self.poll()

    def test_the_skim_claim_goes_with_the_page_and_a_new_active_page_decides_for_itself(self):
        self.poll("shown")
        page_bus._queues["p2"], page_bus._seen["p2"] = queue.Queue(), time.time()
        page_bus.forget("p1")           # the skimming window closed: the keys move to p2, which never said skim=
        self.assertNotIn("p1", page_bus._skims)
        self.assertEqual(self.answer(self.post({"cmd": "skimstart"}))["to"], "pausetoggle")
        self.assertEqual(page_bus.commands_for("p2").get_nowait()["cmd"], "pausetoggle")

    def test_no_page_open_answers_409(self):
        page_bus._active[0] = None
        page_bus._seen.clear()
        handler = self.post({"cmd": "skimstart"})
        self.assertEqual(handler._send.call_args.args[0], 409)
        self.assertFalse(handler._json.called)

    def test_other_commands_keep_the_plain_answer(self):
        self.poll("shown")
        handler = self.post({"cmd": "altx", "at": 5})
        self.assertFalse(handler._json.called)   # None: the server answers {"ok": true}, as before #545
        self.assertEqual(self.poll("shown")["cmd"], "altx")


if __name__ == "__main__":
    unittest.main()
