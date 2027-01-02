"""What the live player sounds like on Windows, measured from outside it (#565).

Windows keeps a peak meter for every audio session. The player's sound is the session of the `msedgewebview2.exe`
whose parent chain reaches `ADHDPlayer.exe`; reading its meter changes nothing in the player and is not heard. The
watcher samples it every SAMPLE_S and asks the worker's volume owner (GET /api/volume/state, read only) whether the
page says it sounds. Silence is a peak under SILENT_PEAK; Silences.feed() turns the samples into `heard_silence`
events (a silence of at least SILENT_S while the page said it sounded, ended by its sound coming back while the
page still said so: a silence that the page's own pause or a track's end closed is not counted, since a track may end
in silence) and one `loudness` event a minute (the
loudest peak of that minute in dBFS). Silences is pure and tested offline; sessions() and peak() need Windows and
pycaw, which the tools Python on the PC has.
"""
import math

SAMPLE_S = 0.1
SILENT_PEAK = 0.001      # -60 dBFS
SILENT_S = 5.0          # recordings have quiet passages; a gap this long in the middle of play is no passage
PLAYER_EXE = "adhdplayer.exe"


class Silences:
    """Samples (time, peak, sounding) in, events out."""

    def __init__(self, silent_s=SILENT_S):
        self.silent_s = silent_s
        self.since = None          # when the current silence began, while the page said it sounded
        self.minute = None
        self.loudest = 0.0

    def feed(self, t, peak, sounding):
        out = []
        minute = int(t // 60)
        if self.minute is None:
            self.minute = minute
        if minute != self.minute:
            if self.loudest > 0:
                db = round(20 * math.log10(self.loudest), 1)
                out.append({"t": self.minute * 60 + 59, "kind": "loudness", "peak_db": db,
                            "text": f"loudness: loudest peak {db} dBFS in the minute"})
            self.minute, self.loudest = minute, 0.0
        if sounding and peak is not None:
            self.loudest = max(self.loudest, peak)
        if peak is None:          # the meter could not be read: the silence is not known to have ended
            self.since = None
            return out
        quiet = sounding and peak < SILENT_PEAK
        if quiet and self.since is None:
            self.since = t
        elif not quiet and self.since is not None:
            took = t - self.since
            if took >= self.silent_s and sounding:
                from tests.soak.events import clock
                ms = int(took * 1000)
                out.append({"t": self.since, "kind": "heard_silence", "ms": ms,
                            "text": f"{clock(self.since)} meter: silent for {ms} ms while the page said it sounded, "
                                    "until it sounded again"})
            self.since = None
        return out


def sessions():
    """The meters of the player's audio sessions: none while the player is closed or has not sounded yet."""
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    found = []
    for candidate in AudioUtilities.GetAllSessions():
        process = candidate.Process
        if process is None or process.name().lower() != "msedgewebview2.exe":
            continue
        try:
            parents = [p.name().lower() for p in process.parents()]
        except Exception:
            continue
        if PLAYER_EXE in parents:
            found.append(candidate._ctl.QueryInterface(IAudioMeterInformation))
    return found


def peak(meters):
    """The loudest peak of the player's sessions now, or None when none could be read."""
    values = []
    for meter in meters:
        try:
            values.append(float(meter.GetPeakValue()))
        except Exception:
            pass
    return max(values) if values else None
