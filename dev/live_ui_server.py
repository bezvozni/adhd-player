# Mock player server for dev/vite/check.mjs, which starts it: serves a copy of player.html, three generated tones and stub APIs.
import json, math, os, struct, sys, time, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
PAGE = sys.argv[1]
UI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ui")   # the blocks the page loads
def make_wav(path, seconds=60, freq=440):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(8000*math.sin(2*math.pi*freq*i/8000))) for i in range(8000*seconds)))
for n, f in (("a", 440), ("b", 550), ("c", 660)):
    if not os.path.exists(f"/tmp/live/{n}.wav"): make_wav(f"/tmp/live/{n}.wav", freq=f)
TRACKS = [{"videoId": n, "queue_id": i+1, "title": "Track " + n.upper(), "artists": "Tester", "audio_url": f"/{n}.wav",
           "platform": "youtube", "duration": 60} for i, n in enumerate("abc")]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        p = urlparse(self.path).path
        if p == "/": return self.send(200, open(PAGE, "rb").read(), "text/html; charset=utf-8")
        if p.startswith("/ui/") and p.endswith(".js") and "/" not in p[4:] and os.path.exists(os.path.join(UI, p[4:])):
            return self.send(200, open(os.path.join(UI, p[4:]), "rb").read(), "text/javascript; charset=utf-8")
        if p == "/api/ui-blocks":
            return self.send(200, json.dumps({n[:-3]: str(os.stat(os.path.join(UI, n)).st_mtime_ns) for n in os.listdir(UI) if n.endswith(".js")}))
        if p.endswith(".wav"): return self.send(200, open("/tmp/live" + p, "rb").read(), "audio/wav")
        if p == "/api/ui-version":
            st = os.stat(PAGE); return self.send(200, json.dumps({"v": f"{st.st_mtime_ns}-{st.st_size}"}))
        if p == "/api/cmd":
            for _ in range(40):
                if os.path.exists("/tmp/live/cmd"):
                    c = open("/tmp/live/cmd").read().strip(); os.remove("/tmp/live/cmd")
                    return self.send(200, json.dumps({"cmd": c}))
                time.sleep(0.25)
            return self.send(200, "{}")
        if p == "/api/next": return self.send(200, json.dumps({"tracks": TRACKS}))
        return self.send(200, "{}")
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0)); return self.send(200, "{}")
ThreadingHTTPServer(("127.0.0.1", 8799), H).serve_forever()
