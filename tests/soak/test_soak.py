"""The live self-test's watcher offline (#565): log lines to events without listening history, the rules, the
meter's silences, the issue plan and the workflow that labels the findings. No player, network or Windows needed."""
import datetime
import re
import unittest

from tests.paths import CACHE, ROOT
from tests.soak import events as ev
from tests.soak import issues, meter, rules
from tests.soak.watch import Tail

ID = "QbOSkQVz9yI"
TITLE = "Some Artist — Some Song"


def at(hms, day="2027-01-02"):
    return f"{day} {hms}"


def t_of(hms, day="2027-01-02"):
    return ev.stamp(at(hms, day))


class Parsing(unittest.TestCase):
    def test_a_structured_line_keeps_its_numbers_and_drops_the_video_id(self):
        e = ev.parse_worker(at("12:01:04") + " player: start silence_ms=812 cause=alt_x ended=playing named_ms=0 "
                            f"worker_ms=- pending=- served=drive:120 up_s=24756 v={ID}\n")
        self.assertEqual((e["kind"], e["silence_ms"], e["cause"], e["ended"], e["served"]),
                         ("start", 812, "alt_x", "playing", "drive:120"))
        self.assertNotIn("v", e)
        self.assertNotIn(ID, e["text"])
        self.assertIn("silence_ms=812", e["text"])

    def test_the_longest_script_is_left_out_because_it_can_name_a_video(self):
        e = ev.parse_worker(at("12:04:53") + " player: frames cause=skip span_ms=2001 frames=276 late=3 worst_ms=156 "
                            f"top=IMG_src_https:_i.ytimg.com_vi_{ID}_hqdefault.jpg_.onl long=92+156r1s0b106 "
                            f"loads=i11+848 size=1552x872 dpr=100 shown=true up_s=24985 v={ID} newtoken={ID}")
        self.assertEqual((e["worst_ms"], e["long"], e["size"]), (156, "92+156r1s0b106", "1552x872"))
        self.assertNotIn(ID, e["text"])
        self.assertNotIn("top", e)
        self.assertNotIn("newtoken", e, "a token this module does not know stays out")

    def test_a_key_line(self):
        e = ev.parse_worker(at("12:01:04") + " player: key cmd=altx did=twin via=worker press_ms=4740 "
                            f"to_worker_ms=4645 to_page_ms=95 gap_ms=0 up_s=24756 v={ID}")
        self.assertEqual((e["kind"], e["did"], e["to_worker_ms"]), ("key", "twin", 4645))

    def test_slow_and_failed_answers_lose_their_query(self):
        e = ev.parse_worker(at("12:00:44") + " server: slow GET /api/next 9266 ms (+1 more): selection lock 0 ms, "
                            "music lock 0 ms, policy 16 ms, selection 9250 ms, 4 options, Drive ok")
        self.assertEqual((e["kind"], e["route"], e["ms"]), ("slow", "/api/next", 9266))
        self.assertIn("selection 9250 ms", e["text"])
        e = ev.parse_worker(at("12:00:44") + f" server: failed GET /api/audio?v={ID} 46 ms, ConnectionAbortedError")
        self.assertEqual((e["kind"], e["route"], e["error"]), ("failed", "/api/audio", "ConnectionAbortedError"))
        self.assertNotIn(ID, e["text"])

    def test_lines_with_titles_never_carry_them(self):
        lines = [at("12:01:08") + f" player: stalled, its audio did not start  {TITLE}",
                 at("12:01:08") + f" player: first sound 668 ms after the page opened, worker up 3 s ({ID})",
                 at("12:01:08") + f" player: early heard 26 of 125 s, reward -0.01  {TITLE}",
                 at("12:01:08") + f" feedback: {ID} youtube sent_unconfirmed ",
                 at("12:01:08") + f" history: YT Music ok {ID}"]
        parsed = [ev.parse_worker(line) for line in lines]
        self.assertEqual([p and p["kind"] for p in parsed], ["no_start", "first_sound", None, None, None])
        for p in filter(None, parsed):
            self.assertNotIn("Song", p["text"])
            self.assertNotIn(ID, p["text"])

    def test_keys_log(self):
        e = ev.parse_keys(at("12:01:03") + " tap skip: no answer, 4016 ms, also handed to the exe window")
        self.assertEqual((e["outcome"], e["ms"], e["key"]), ("no_answer", 4016, "skip"))
        self.assertEqual(ev.parse_keys(at("12:01:03") + " tap volume: said raised, 12 ms")["outcome"], "ok")
        e = ev.parse_keys(at("12:01:03") + " tap volume: error no player page open, 31 ms")
        self.assertEqual((e["outcome"], e["answer"]), ("error", "error no player page open"))
        self.assertIsNone(ev.parse_keys(at("12:01:03") + " keys started: volume 0xa2, skip 0xa3"))
        e = ev.parse_keys(at("12:01:03") + " hold skip: let go: ok, 5 ms")
        self.assertEqual((e["press"], e["outcome"]), ("release", "ok"))
        self.assertEqual(ev.parse_keys(at("12:01:03") + " hold skip: let go: no answer, 4000 ms")["outcome"],
                         "no_answer")
        self.assertEqual(ev.parse_keys(at("12:01:03") + " tap volume: ok, no volume module, 9 ms")["outcome"], "ok")
        self.assertEqual(ev.parse_keys(at("12:01:03") + " tap skip: no worker, 2 ms")["outcome"], "no_answer")

    def test_tracebacks_keep_type_and_place_not_the_message(self):
        lines = ["Traceback (most recent call last):",
                 '  File "socketserver.py", line 691, in process_request_thread',
                 '  File "D:\\someone\\player\\server.py", line 752, in _send',
                 "ConnectionAbortedError: [WinError 10053] aborted",
                 "Traceback (most recent call last):",
                 '  File "D:\\someone\\player\\player.py", line 1033, in on_event',
                 f"KeyError: '{TITLE}'"]
        found = ev.parse_tracebacks(lines, t_of("12:00:00"))
        self.assertEqual(len(found), 1, "a client that hung up is a symptom of a slow answer, not a finding")
        self.assertEqual((found[0]["error"], found[0]["site"]), ("KeyError", "player.py:on_event"))
        self.assertNotIn("Song", found[0]["text"])
        self.assertNotIn("someone", found[0]["text"])

    def test_volume_log(self):
        e = ev.parse_volume('{"t": 1798884120866, "kind": "in", "state": {"gainDb": -3.2, "levelDb": -7.0, '
                            '"windowsDb": -7.0, "sounding": true, "audible": true}}')
        self.assertEqual((e["kind"], e["gainDb"], e["sounding"]), ("volume", -3.2, True))
        self.assertIsNone(ev.parse_volume('{"t": 1, "kind": "flow", "event": "drain"}'))
        self.assertIsNone(ev.parse_volume("not json"))


def skip(hms, silence):
    return ev.parse_worker(at(hms) + f" player: start silence_ms={silence} cause=alt_x ended=playing v={ID}")


class Rules(unittest.TestCase):
    def test_a_repeated_slow_skip_is_a_finding_and_one_is_not(self):
        now = t_of("13:00:00")
        once = [skip("12:00:00", 900), skip("12:01:00", 0)]
        self.assertEqual(rules.findings(once, now), [])
        thrice = once + [skip("12:02:00", 700), skip("12:03:00", 1200)]
        found = rules.findings(thrice, now)
        self.assertEqual([f["key"] for f in found], ["skip-silence"])
        self.assertEqual((found[0]["count"], found[0]["worst"]), (3, 1200))

    def test_events_older_than_the_window_do_not_count(self):
        old = [skip("12:00:00", 900), skip("12:01:00", 900), skip("12:02:00", 900)]
        self.assertEqual(rules.findings(old, t_of("13:00:00", "2027-01-03")), [])

    def test_a_stall_is_a_finding_the_first_time(self):
        stall = ev.parse_worker(at("12:00:00") + f" player: stall stall_ms=900 ended=playing at_ms=5000 v={ID}")
        self.assertEqual([f["key"] for f in rules.findings([stall], t_of("12:10:00"))], ["stall"])

    def test_a_louder_gain_is_a_finding_the_first_time(self):
        e = {"t": t_of("12:00:00"), "kind": "volume", "gainDb": 0.5, "text": "x"}
        self.assertEqual([f["key"] for f in rules.findings([e], t_of("12:10:00"))], ["louder"])

    def test_findings_come_in_priority_order_with_at_most_eight_lines(self):
        key = lambda hms, ms: ev.parse_worker(at(hms) + f" player: key cmd=altx did=skip via=window press_ms={ms}")
        events = [skip(f"12:{m:02}:00", 600 + m) for m in range(20)] + [key(f"12:{m:02}:30", 400) for m in range(3)]
        stall = ev.parse_worker(at("12:30:00") + " player: stall stall_ms=400 ended=left")
        found = rules.findings(events + [stall], t_of("13:00:00"))
        self.assertEqual([f["key"] for f in found], ["stall", "skip-silence", "slow-key"])
        self.assertLessEqual(len(found[1]["excerpts"]), rules.EXCERPTS)
        self.assertIn("silence_ms=619", "\n".join(found[1]["excerpts"]), "the worst one is quoted")

    def test_every_rule_has_a_priority(self):
        self.assertEqual(set(rules.PRIORITY), set(rules.RULES))

    def test_the_summary(self):
        events = [skip("12:00:00", 0), skip("12:01:00", 10), skip("12:02:00", 900)]
        m = rules.summary(events, t_of("13:00:00"))["skip_silence_ms"]
        self.assertEqual((m["n"], m["median"], m["worst"]), (3, 10, 900))


class Meter(unittest.TestCase):
    def test_a_silence_while_the_page_sounds(self):
        s, out = meter.Silences(), []
        t = t_of("12:00:00")
        for i in range(100):
            out += s.feed(t + i * 0.1, 0.0 if 10 <= i < 70 else 0.3, True)
        silent = [e for e in out if e["kind"] == "heard_silence"]
        self.assertEqual(len(silent), 1)
        self.assertEqual(silent[0]["ms"], 6000)

    def test_a_silence_the_page_ends_is_a_tracks_end_or_a_pause(self):
        s, out = meter.Silences(), []
        t = t_of("12:00:00")
        for i in range(100):
            out += s.feed(t + i * 0.1, 0.0, i < 80)
        self.assertEqual([e for e in out if e["kind"] == "heard_silence"], [])

    def test_no_silence_while_the_page_says_it_is_quiet_or_a_short_one(self):
        s, out = meter.Silences(), []
        t = t_of("12:00:00")
        for i in range(60):
            out += s.feed(t + i * 0.1, 0.0, False)
        for i in range(60, 110):
            out += s.feed(t + i * 0.1, 0.0 if i < 100 else 0.3, True)
        self.assertEqual([e for e in out if e["kind"] == "heard_silence"], [])

    def test_one_loudness_a_minute(self):
        s, out = meter.Silences(), []
        t = t_of("12:00:00")
        out += s.feed(t, 0.5, True)
        out += s.feed(t + 30, 0.1, True)
        out += s.feed(t + 61, 0.2, True)
        loud = [e for e in out if e["kind"] == "loudness"]
        self.assertEqual(len(loud), 1)
        self.assertAlmostEqual(loud[0]["peak_db"], -6.0, places=1)


def finding(key="skip-silence", last="12:30:00"):
    return {"key": key, "title": "A skip was silent", "why": "why", "unit": "ms", "count": 3, "worst": 900,
            "median": 700, "first": t_of("12:00:00"), "last": t_of(last), "excerpts": ["12:00:00 player: start x"],
            "times": [t_of("12:00:00"), t_of(last) - 60, t_of(last)]}


def iso(hms):
    return datetime.datetime.fromtimestamp(t_of(hms), datetime.timezone.utc).isoformat()


class Plan(unittest.TestCase):
    def test_a_new_finding_opens_an_issue_with_its_mark(self):
        actions = issues.plan([finding()], [], {}, t_of("13:00:00"), commit="99572fdb15a4", known={})
        self.assertEqual(actions[0]["do"], "open")
        self.assertIn(issues.mark("skip-silence"), actions[0]["body"])
        self.assertIn("99572fdb15a4", actions[0]["body"])
        self.assertTrue(actions[0]["title"].startswith("Live self-test: "))

    def test_an_open_issue_is_told_again_only_after_a_quiet_day_and_a_new_occurrence(self):
        issue = {"number": 7, "state": "open", "body": issues.mark("skip-silence"), "created_at": iso("10:00:00")}
        self.assertEqual(issues.plan([finding()], [issue], {}, t_of("13:00:00"))[0]["do"], "quiet")
        later = finding(last="12:00:00")
        later["last"] = t_of("12:00:00") + 86400 * 2
        action = issues.plan([later], [issue], {}, t_of("12:00:00") + 86400 * 2)[0]
        self.assertEqual((action["do"], action["number"]), ("comment", 7))
        told = {"skip-silence": later["last"]}
        self.assertEqual(issues.plan([later], [issue], told, later["last"] + 86400 * 2)[0]["do"], "quiet")

    def test_closed_issues(self):
        not_planned = {"number": 8, "state": "closed", "state_reason": "not_planned", "closed_at": iso("11:00:00"),
                       "body": issues.mark("skip-silence")}
        self.assertEqual(issues.plan([finding()], [not_planned], {}, t_of("13:00:00"))[0]["do"], "quiet")
        fixed = dict(not_planned, state_reason="completed")
        action = issues.plan([finding()], [fixed], {}, t_of("13:00:00"))[0]
        self.assertEqual(action["do"], "open")
        self.assertIn("#8 was closed as fixed", action["body"])
        before = dict(fixed, closed_at=iso("12:45:00"))
        self.assertEqual(issues.plan([finding()], [before], {}, t_of("13:00:00"))[0]["do"], "quiet",
                         "what happened before the fix closed its issue is no new finding")
        mixed = dict(finding(last="12:50:00"), times=[t_of("12:00:00"), t_of("12:10:00"), t_of("12:50:00")])
        self.assertEqual(issues.plan([mixed], [before], {}, t_of("13:00:00"))[0]["do"], "quiet",
                         "one occurrence after the fix is not yet a repeated finding")

    def test_a_finding_that_a_persons_issue_covers_is_told_there(self):
        theirs = {"number": 370, "state": "open", "body": "written by a person", "created_at": iso("10:00:00")}
        late = finding("slow-next")
        late["last"] = t_of("12:00:00") + 86400 * 2
        action = issues.plan([late], [theirs], {}, late["last"], known={"slow-next": 370})[0]
        self.assertEqual((action["do"], action["number"]), ("comment", 370))
        self.assertEqual(issues.plan([finding("slow-next")], [], {}, t_of("13:00:00"), known={})[0]["do"], "open")
        other = dict(late, key="keys-slow", title="Keys slow")
        both = issues.plan([late, other], [theirs], {}, late["last"], known={"slow-next": 370, "keys-slow": 370})
        self.assertEqual(len(both), 1, "one comment a pass on one issue")
        self.assertEqual(both[0]["keys"], ["slow-next", "keys-slow"])
        self.assertIn("`keys-slow`", both[0]["body"])

    def test_every_known_finding_is_a_rule(self):
        self.assertLessEqual(set(rules.KNOWN), set(rules.RULES))

    def test_at_most_a_few_new_issues_a_pass(self):
        many = [finding(f"rule-{i}") for i in range(issues.NEW_ISSUES_PER_RUN + 2)]
        done = [a["do"] for a in issues.plan(many, [], {}, t_of("13:00:00"))]
        self.assertEqual(done.count("open"), issues.NEW_ISSUES_PER_RUN)
        self.assertEqual(done.count("wait"), 2)


class Privacy(unittest.TestCase):
    def test_an_issue_body_from_real_shaped_lines_has_no_ids_titles_or_paths(self):
        lines = [at(f"12:0{i}:00") + f" player: start silence_ms=900 cause=alt_x ended=playing up_s=1 v={ID}"
                 for i in range(3)]
        found = rules.findings([ev.parse_worker(line) for line in lines], t_of("13:00:00"))
        text = issues.body(found[0])
        self.assertNotIn(ID, text)
        self.assertIsNone(re.search(r"C:[\\/]Users[\\/](?!<user>)", text))


class Tailing(unittest.TestCase):
    def test_new_lines_and_a_replaced_file(self):
        path = CACHE / "soak-tail-test.log"
        path.write_text("old\n", encoding="utf-8")
        tail = Tail(path, from_start=False)
        self.assertEqual(tail.lines(), [])
        with open(path, "a", encoding="utf-8") as f:
            f.write("one\ntw")
        self.assertEqual(tail.lines(), ["one"])
        with open(path, "a", encoding="utf-8") as f:
            f.write("o\n")
        self.assertEqual(tail.lines(), ["two"])
        path.write_text("new\n", encoding="utf-8")
        self.assertEqual(tail.lines(), ["new"])
        path.unlink()


class Workflow(unittest.TestCase):
    def test_only_the_bots_marked_issues_get_agent_ready(self):
        text = (ROOT / ".github" / "workflows" / "soak-findings.yml").read_text(encoding="utf-8")
        self.assertIn("github.event.issue.user.login == 'my-disintegration[bot]'", text)
        self.assertIn(f"<!-- {issues.LABEL}:", text)
        self.assertIn("--add-label agent-ready", text)


if __name__ == "__main__":
    unittest.main()
