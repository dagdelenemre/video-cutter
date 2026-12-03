"""smoke_test_app.sh yardımcısı: çalışan programı arayüzün kullandığı API ile sürer."""

import json
import os
import sys
import time
import urllib.request

port, video, out = sys.argv[1], sys.argv[2], sys.argv[3]
BASE = f"http://127.0.0.1:{port}"


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def wait(kind):
    t0 = time.time()
    while True:
        job = call("/api/state")["job"]
        if not job.get("running"):
            if job.get("error"):
                sys.exit(f"HATA ({kind}): {job['error']}")
            return job
        if time.time() - t0 > 900:
            sys.exit(f"HATA: {kind} zaman aşımı")
        time.sleep(0.5)


call("/api/ping", {})
call("/api/analyze", {"path": video})
wait("analiz")
an = call("/api/analysis")
print(f"    video: {an['info']['duration']:.1f} sn, kodlayıcı: {an['encoder']}")
seg = call("/api/segments", {"settings": {}})
st = seg["stats"]
print(f"    kalan: {st['kept']:.1f} sn, kesilen: %{st['removed_pct']:.0f}, parça: {st['segments']}")
assert st["segments"] == 3, f"3 konuşma parçası bekleniyordu, {st['segments']} bulundu"
assert 8 < st["removed_pct"] < 60, st

call("/api/render", {"settings": {}, "output": out})
job = wait("render")
print(f"    render: {job['result']['seconds']:.1f} sn, {job['result']['encoder']}")
assert os.path.getsize(out) > 10_000, "çıktı videosu boş"

# önizleme (Range) desteği
req = urllib.request.Request(BASE + "/media", headers={"Range": "bytes=0-99"})
with urllib.request.urlopen(req) as r:
    assert r.status == 206 and len(r.read()) == 100

call("/api/quit", {})
print("    API testi tamam")
