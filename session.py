"""جلسة دافئة 30 دقيقة على GitHub Actions.

الموديل يتحمّل مرة واحدة، وبعدين الجلسة تلفّ تسأل GitHub عن طلبات
توليد مفتوحة (Issues فيها علامة see-tts-request) كل ثانيتين، تولّد
فورًا من غير إعادة تنزيل مكتبات ولا أوزان، وترفع النتيجة في outputs/
وتقفل الطلب. بعد 30 دقيقة من بداية اللفّة الجلسة تقف (تخلّص الطلب
اللي في إيدها الأول)، ولو فيه طلبات مستنية تصحّي جلسة جديدة بعدها.
الطلب اللي ييجي بعد ما الجلسة وقفت: الوسيط (Worker) يصحّي جلسة جديدة
تحمّل من الأول، زي ما محمود طلب بالظبط.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave

REPO = os.environ.get("GITHUB_REPOSITORY", "seeauxyz/one")
TOKEN = os.environ.get("GH_TOKEN", "")
SESSION_MINUTES = float(os.environ.get("SESSION_MINUTES", "30"))
POLL_SECONDS = 2
# جلسة مكررة (اتصحّت بالغلط وجلسة تانية خلّصت الطلبات): لو ما جالهاش
# ولا طلب في أول 90 ثانية تقف بدري بدل ما تحجز الجهاز نص ساعة على الفاضي.
EMPTY_GRACE_SECONDS = 90
MARKER = "see-tts-request"

PRESETS = {
    "alba": "hf://kyutai/tts-voices/alba-mackenna/casual.wav",
    "marius": "hf://kyutai/tts-voices/voice-donations/Selfie.wav",
    "javert": "hf://kyutai/tts-voices/voice-donations/Butter.wav",
    "jean": "hf://kyutai/tts-voices/ears/p010/freeform_speech_01_enhanced.wav",
}


def api(method, path, body=None, etag=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}{path}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "see-ai-session",
            "Content-Type": "application/json",
            **({"If-None-Match": etag} if etag else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("ETag"), json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 304:  # ما فيش جديد؛ الرد ده ما بيتحسبش في حد الـAPI
            return 304, etag, None
        raise


def parse_request(body):
    voice = re.search(r"voice:\s*(.+)", body or "")
    text = re.search(r"text:\s*(.+)", body or "")
    if not voice or not text:
        return None
    return voice.group(1).strip(), text.group(1).strip()[:500]


def pending_requests(etag):
    """أقدم طلب مفتوح الأول. بيرجع (قائمة الطلبات أو None لو ما فيش جديد, etag)."""
    status, new_etag, issues = api(
        "GET", "/issues?state=open&sort=created&direction=asc&per_page=20", etag=etag
    )
    if status == 304:
        return None, etag
    reqs = [
        i for i in issues
        if MARKER in (i.get("body") or "") and "pull_request" not in i
    ]
    return reqs, new_etag


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def pull_latest():
    # ملف صوت استنساخ ممكن يكون اترفع بعد ما الجلسة بدأت، فنجيب الجديد
    git("pull", "--rebase", "origin", "main", check=False)


def push_output(issue_number):
    git("config", "user.name", "see-ai-bot")
    git("config", "user.email", "actions@github.com")
    git("add", "outputs/")
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        return
    git("commit", "-m", f"voice for issue #{issue_number}")
    for _ in range(3):
        if git("push", check=False).returncode == 0:
            return
        pull_latest()  # حد رفع صوت استنساخ في النص، ندمج ونحاول تاني
    raise RuntimeError("git push failed")


def close_issue(number, comment):
    api("POST", f"/issues/{number}/comments", {"body": comment})
    api("PATCH", f"/issues/{number}", {"state": "closed"})


def load_model():
    import torch
    from huggingface_hub import hf_hub_download
    from pocket_tts import TTSModel

    torch.set_num_threads(os.cpu_count() or 4)
    weights = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/model.safetensors")
    tokenizer = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/tokenizer.json")
    cfg = open("egyptian.yaml").read().replace("WEIGHTS_PATH", weights).replace(
        "TOKENIZER_PATH", tokenizer
    )
    open("egyptian_local.yaml", "w").write(cfg)
    return TTSModel.load_model(config="egyptian_local.yaml")


def generate(model, states, voice, text):
    import numpy as np

    # تطبيع الهمزات: مفردات الموديل ما فيهاش أ/إ
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    if voice.startswith("clone:"):
        ref = os.path.join("voices", os.path.basename(voice[6:].strip()))
        if not os.path.isfile(ref):
            raise FileNotFoundError(f"ملف الصوت مش موجود: {ref}")
    else:
        ref = PRESETS.get(voice, PRESETS["alba"])
    # حالة الصوت تتحسب مرة وتتخزن، فالطلب اللي بعده بنفس الصوت أسرع
    if ref not in states:
        states[ref] = model.get_state_for_audio_prompt(ref)
    t0 = time.time()
    audio = model.generate_audio(states[ref], text)
    print(f"audio {len(audio)/model.sample_rate:.2f}s "
          f"generation {time.time()-t0:.2f}s", flush=True)
    return (np.clip(audio.numpy(), -1, 1) * 32767).astype(np.int16)


def handle(model, states, issue):
    number = issue["number"]
    parsed = parse_request(issue.get("body"))
    if not parsed:
        close_issue(number, "طلب غير صالح.")
        return
    voice, text = parsed
    pull_latest()
    pcm = generate(model, states, voice, text)
    os.makedirs("outputs", exist_ok=True)
    out = f"outputs/issue-{number}.wav"
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(model.sample_rate)
        w.writeframes(pcm.tobytes())
    push_output(number)
    close_issue(
        number,
        f"خلص! اسمع الصوت: https://seeauxyz.github.io/one/?issue={number}",
    )
    print(f"done issue #{number}", flush=True)


def dispatch_successor():
    """لو الجلسة خلصت وفيه طلبات مستنية، تصحّي جلسة جديدة تكملها."""
    try:
        api("POST", "/actions/workflows/generate.yml/dispatches", {"ref": "main"})
        print("successor session dispatched", flush=True)
    except Exception as e:
        print(f"successor dispatch failed: {e}", file=sys.stderr, flush=True)


def main():
    if not TOKEN:
        sys.exit("GH_TOKEN missing")
    print("loading model once...", flush=True)
    model = load_model()
    states = {}
    start = time.time()
    deadline = start + SESSION_MINUTES * 60
    processed = 0
    etag = None
    print(f"warm session ready, {SESSION_MINUTES:.0f} minutes", flush=True)

    while time.time() < deadline:
        try:
            reqs, etag = pending_requests(etag)
        except Exception as e:
            print(f"poll failed: {e}", file=sys.stderr, flush=True)
            reqs = None
        if reqs:
            for issue in reqs:  # نخلّص اللي وصل حتى لو عدّينا المعاد في النص
                try:
                    handle(model, states, issue)
                except Exception as e:
                    print(f"issue #{issue['number']} failed: {e}",
                          file=sys.stderr, flush=True)
                    try:
                        close_issue(issue["number"], f"حصلت مشكلة في التوليد: {e}")
                    except Exception:
                        pass
                processed += 1
            etag = None  # القائمة اتغيرت، نسأل من غير كاش
            continue
        if processed == 0 and time.time() - start > EMPTY_GRACE_SECONDS:
            print("no requests, duplicate session exiting early", flush=True)
            return
        time.sleep(POLL_SECONDS)

    # النص ساعة خلصت: نقف، بس لو فيه طلب مستني نصحّي جلسة جديدة ليه
    try:
        reqs, _ = pending_requests(None)
        if reqs:
            dispatch_successor()
    except Exception as e:
        print(f"final check failed: {e}", file=sys.stderr, flush=True)
    print(f"session over, processed {processed}", flush=True)


if __name__ == "__main__":
    main()
