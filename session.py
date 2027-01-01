"""جلسة دافئة 30 دقيقة على GitHub Actions.

الموديل يتحمّل مرة واحدة، وبعدين الجلسة تلفّ تسأل GitHub عن طلبات
توليد مفتوحة (Issues فيها علامة see-tts-request) كل ثانيتين، تولّد
فورًا من غير إعادة تنزيل مكتبات ولا أوزان، وترفع النتيجة في outputs/
وتقفل الطلب. بعد 30 دقيقة من بداية اللفّة الجلسة تقف (تخلّص الطلب
اللي في إيدها الأول)، ولو فيه طلبات مستنية تصحّي جلسة جديدة بعدها.
الطلب اللي ييجي بعد ما الجلسة وقفت: الوسيط (Worker) يصحّي جلسة جديدة
تحمّل من الأول، زي ما محمود طلب بالظبط.

نفس الجلسة بتفرّغ صوت كمان (TinyASR العربي بتاع Telegram، Apache-2.0):
طلب التفريغ Issue فيها علامة see-asr-request واسم ملف في asr-inbox/،
والنتيجة نص في outputs/asr-<id>.txt. موديل التفريغ بيتحمّل كسولًا
أول طلب تفريغ بس، فجلسة التوليد لوحدها ما تدفعش تمنه.

الطابور ورقم الطلب: كل طلب له ID من 15 رقمًا بيكتبه الوسيط في جسم
الطلب، والنتيجة بتتحفظ باسمه (outputs/<id>.wav أو outputs/asr-<id>.txt)
عشان صاحب الطلب يبحث بيه. الطلبات بتتعالج الأقدم أولًا، وكل نوع له
عامل واحد بس، فطلبات التوليد بتتعالج واحد ورا التاني وطلبات التفريغ
واحد ورا التاني، من غير ما طلبين من نفس النوع يشتغلوا مع بعض أبدًا.

توزيع الأنوية (طلب محمود): اللي شغال لوحده ياخد الأنوية الأربعة كلها،
ولو التوليد والتفريغ اشتغلوا في نفس الوقت التوليد ياخد 3 والتفريغ 1.
عشان كده كل نوع له عامل (thread) لوحده بيشتغلوا بالتوازي، والتوزيع
بيتظبط لحظة بداية كل شغلانة، ولو شغلانة بدأت لوحدها بأربعة وبعدين
التانية دخلت عليها، اللي شغالة بتتقلّص: خيوط PyTorch تنزل ل3، وعملية
التفريغ تتثبّت على نواة واحدة (CPU affinity) لحد ما التوليد يخلّص.
"""
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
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
ASR_MARKER = "see-asr-request"
# مشغّل TinyASR وموديلاته: سير العمل بيبني المشغّل وينزّل الحزمة العربية
ASR_BIN = os.environ.get("ASR_BIN", "./asr_run")
ASR_MODEL = os.environ.get("ASR_MODEL", "asr-models/ar.tzf")
ASR_VAD = os.environ.get("ASR_VAD", "asr-models/silero_vad.onnx")
ASR_LANG = os.environ.get("ASR_LANG", "ar-EG")

# توزيع الأنوية: جهاز GitHub Actions أربع أنوية. لوحده = 4،
# ومع بعض: توليد الصوت 3 + التفريغ 1.
TOTAL_CORES = max(1, min(4, int(os.environ.get("TOTAL_CORES", "4")),
                         os.cpu_count() or 4))
SOLO_CORES = TOTAL_CORES
TTS_SHARED_CORES = max(1, TOTAL_CORES - 1)
ASR_SHARED_CORES = 1
try:
    AFFINITY = sorted(os.sched_getaffinity(0))
except (AttributeError, OSError):
    AFFINITY = list(range(TOTAL_CORES))
ASR_SHARED_CPU = {AFFINITY[-1]}  # آخر نواة للتفريغ وقت المشاركة

GIT_LOCK = threading.RLock()  # عمليات git ما تتعملش من عاملين في نفس الوقت
_state_lock = threading.Lock()
_state = {"tts_busy": False, "asr_busy": False, "asr_pid": None}


def set_tts_threads(n):
    import torch

    torch.set_num_threads(n)
    print(f"cores: tts={n}", flush=True)


def _pin_asr(pid, cpus):
    if not pid:
        return
    try:
        os.sched_setaffinity(pid, cpus)
        print(f"cores: asr pinned to {sorted(cpus)}", flush=True)
    except (AttributeError, OSError) as e:
        print(f"cores: asr affinity failed: {e}", file=sys.stderr, flush=True)


def begin_tts():
    """بداية توليد: 4 لو التفريغ مش شغال، 3 لو شغال (وهو يتثبّت على نواة)."""
    with _state_lock:
        _state["tts_busy"] = True
        shared = _state["asr_busy"]
        pid = _state["asr_pid"]
    if shared:
        _pin_asr(pid, ASR_SHARED_CPU)
    n = TTS_SHARED_CORES if shared else SOLO_CORES
    set_tts_threads(n)
    return n


def end_tts():
    with _state_lock:
        _state["tts_busy"] = False
        pid = _state["asr_pid"] if _state["asr_busy"] else None
    if pid:  # التفريغ بقى لوحده، يرجع ياخد الأنوية كلها
        _pin_asr(pid, set(AFFINITY))


def begin_asr():
    """بداية تفريغ: 4 لو التوليد مش شغال، 1 لو شغال (وهو ينزل ل3)."""
    with _state_lock:
        _state["asr_busy"] = True
        shared = _state["tts_busy"]
    if shared:
        set_tts_threads(TTS_SHARED_CORES)
    n = ASR_SHARED_CORES if shared else SOLO_CORES
    print(f"cores: asr={n}", flush=True)
    return n


def register_asr_pid(pid):
    with _state_lock:
        _state["asr_pid"] = pid
        shared = _state["tts_busy"]
    if shared:
        _pin_asr(pid, ASR_SHARED_CPU)


def end_asr():
    with _state_lock:
        _state["asr_busy"] = False
        _state["asr_pid"] = None
        shared = _state["tts_busy"]
    if shared:  # التوليد بقى لوحده، يرجع للأربعة
        set_tts_threads(SOLO_CORES)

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
    # النص ممكن يكون متعدد الأسطر: خد كل اللي بعد text: لحد علامة
    # الطلب، مش أول سطر بس (كان بيضيع باقي النص بصمت).
    text = re.search(r"text:\s*(.*?)\s*<!--", body or "", re.DOTALL)
    if not text:
        text = re.search(r"text:\s*(.+)", body or "", re.DOTALL)
    if not voice or not text:
        return None
    return voice.group(1).strip(), text.group(1).strip()[:500]


def normalize_text(text):
    """ظبّط النص على مفردات الموديل (79 حرفًا: عربي وتشكيل ومسافة
    و, و. بس). علامات الترقيم العربية (،؛؟) مش في المفردات فكانت
    بتتحول UNK وتعمل وقفات غريبة، ومقسّم جمل المكتبة ما بيعرفش ؟
    فالفقرة كلها كانت قطعة واحدة فوق الحد. الهمزات كمان مش موجودة."""
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    text = (text.replace("،", ",").replace("؛", ",").replace(":", ",")
            .replace("؟", ".").replace("?", ".").replace("!", ".")
            .replace("…", ".").replace("-", " ").replace("–", " "))
    # أي حرف بره مفردات الموديل (أقواس/علامات تنصيص/أرقام) يتشال
    # بدل ما يبقى UNK في نص الكلام
    text = re.sub(r"[^ء-يً-ٰٟٱa-zA-Z ,.\n]", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def split_text(text, limit=200):
    """قطّع النص جملة جملة (النص متطبّع أصلًا: نهايات الجمل . بس).

    كل جملة تتولّد لوحدها: تجميع جمل في نداء واحد كان بيخلي
    الموديل يقف وقفات طويلة بينها جوه النداء نفسه، والتقطيع
    القديم عند 160 حرف كان بيقطع في نص الجملة ويلزق بسكوت.
    الجملة الأطول من الحد تتقطع عند فاصلة ثم مسافة."""
    parts = re.split(r"(?<=\.)\s+|\n+", text.strip())
    chunks = []
    for part in parts:
        part = part.strip()
        while len(part) > limit:
            cut = part.rfind(",", 0, limit)
            if cut < limit // 2:
                cut = part.rfind(" ", 0, limit)
            if cut <= 0:
                cut = limit
            chunks.append(part[:cut + 1].strip().rstrip(","))
            part = part[cut + 1:].strip()
        if part:
            chunks.append(part)
    return chunks or [text.strip()]


def trim_silence(pcm, sample_rate, thr=0.01, keep=0.03):
    """قصّ سكوت أول وآخر القطعة (الموديل بيطلّع سكوت بعد نهاية
    الجملة)، وسيب 30ms بس عشان اللزق ما يبقاش وقفة طويلة."""
    import numpy as np

    x = pcm.astype(np.float64) / 32768.0
    frame = max(1, int(sample_rate * 0.01))
    n = len(x) // frame
    if n == 0:
        return pcm
    energy = np.sqrt((x[:n * frame].reshape(n, frame) ** 2).mean(1))
    idx = np.where(energy > thr)[0]
    if len(idx) == 0:
        return pcm
    start = max(0, int(idx[0] * frame - keep * sample_rate))
    end = min(len(pcm), int((idx[-1] + 1) * frame + keep * sample_rate))
    return pcm[start:end]


REQUEST_ID_RE = re.compile(r"\bid:\s*(\d{15})\b")


def request_id(issue):
    """ID الطلب (15 رقمًا) من جسم الطلب أو عنوانه، أو None للقديمة.
    العنوان احتياطي: الوسيط بيكتب الرقم في العنوان كمان، فلو صيغة
    الجسم اتغيرت النتيجة لسه تتحفظ برقم الطلب مش برقم الـIssue."""
    m = REQUEST_ID_RE.search(issue.get("body") or "")
    if not m:
        m = re.search(r"\b(\d{15})\b", issue.get("title") or "")
    return m.group(1) if m else None


class DeferredRequest(Exception):
    """طلب الجلسة دي ما تقدرش تعالجه (مثلًا جلسة قديمة من قبل ما
    التفريغ يضاف ومفيهاش مشغّل TinyASR): يفضل مفتوح للجلسة الجاية
    بدل ما يتقفل بخطأ ويضيع على صاحبه."""


def output_name(issue, kind):
    """اسم ملف النتيجة برقم الطلب، والطلبات القديمة من غير ID برقم الـIssue."""
    rid = request_id(issue)
    if kind == "asr":
        return f"asr-{rid}.txt" if rid else f"asr-{issue['number']}.txt"
    return f"{rid}.wav" if rid else f"issue-{issue['number']}.wav"


def pending_requests(etag):
    """أقدم طلب مفتوح الأول (طابور FIFO). أقدم 100 طلب يكفوا: اللي يخلص
    ويتقفل يفسح مكان للي بعده في الصفحة الأولى. بيرجع (القائمة أو None, etag)."""
    status, new_etag, issues = api(
        "GET", "/issues?state=open&sort=created&direction=asc&per_page=100", etag=etag
    )
    if status == 304:
        return None, etag
    reqs = [
        i for i in issues
        if (MARKER in (i.get("body") or "") or ASR_MARKER in (i.get("body") or ""))
        and "pull_request" not in i
    ]
    return reqs, new_etag


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, capture_output=True, text=True)


def pull_latest():
    # ملف صوت استنساخ ممكن يكون اترفع بعد ما الجلسة بدأت، فنجيب الجديد
    with GIT_LOCK:
        git("pull", "--rebase", "origin", "main", check=False)


def push_output(issue_number):
    with GIT_LOCK:
        git("config", "user.name", "see-ai-bot")
        git("config", "user.email", "actions@github.com")
        git("add", "outputs/")
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return
        git("commit", "-m", f"result for issue #{issue_number}")
        for _ in range(3):
            if git("push", check=False).returncode == 0:
                return
            pull_latest()  # حد رفع صوت استنساخ في النص، ندمج ونحاول تاني
        raise RuntimeError("git push failed")


def close_issue(number, comment):
    api("POST", f"/issues/{number}/comments", {"body": comment})
    api("PATCH", f"/issues/{number}", {"state": "closed"})


def write_error(issue, message):
    """ملف خطأ برقم الطلب، عشان البحث بالرقم يقول فشل بدل ما يقول مش موجود."""
    rid = request_id(issue)
    if not rid:
        return
    os.makedirs("outputs", exist_ok=True)
    with open(f"outputs/{rid}.error.txt", "w", encoding="utf-8") as f:
        f.write(message + "\n")
    push_output(issue["number"])


def load_model():
    import torch
    from huggingface_hub import hf_hub_download
    from pocket_tts import TTSModel

    torch.set_num_threads(SOLO_CORES)
    weights = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/model.safetensors")
    tokenizer = hf_hub_download("lookbe/pocket-tts-6l", "egyptian/tokenizer.json")
    cfg = open("egyptian.yaml").read().replace("WEIGHTS_PATH", weights).replace(
        "TOKENIZER_PATH", tokenizer
    )
    open("egyptian_local.yaml", "w").write(cfg)
    return TTSModel.load_model(config="egyptian_local.yaml")


def normalize_clone_ref(ref, sample_rate):
    """حوّل ملف صوت الاستنساخ لـWAV أحادي بمعدل عينة الموديل بـffmpeg.

    الموقع بيقبل MP3/OGG/M4A/FLAC/WEBM، بس pocket_tts بيقرأ الملف
    المرجعي بـsoundfile اللي ما بيقراش MP3 أصلًا، فالاستنساخ بملف
    MP3 كان بيقع. التحويل هنا بيخلي أي صيغة مقبولة في الموقع تشتغل،
    وبيظبط كمان WAV غريب (ستيريو/معدل عينة مختلف). النتيجة بتتخزن
    بره المستودع بمفتاح من حجم الملف ووقت تعديله، فما تتلخبطش مع
    رفع النتائج ولا تتعاد لو نفس الملف اتطلب تاني."""
    st = os.stat(ref)
    key = hashlib.sha256(
        f"{os.path.abspath(ref)}:{st.st_size}:{st.st_mtime_ns}".encode()
    ).hexdigest()[:16]
    cache_dir = os.path.join(tempfile.gettempdir(), "see-clone-cache")
    os.makedirs(cache_dir, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.splitext(os.path.basename(ref))[0])
    out = os.path.join(cache_dir, f"{stem}-{key}.wav")
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    tmp = out + ".tmp.wav"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", ref,
             "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", tmp],
            check=True, capture_output=True, text=True, timeout=120,
        )
        os.replace(tmp, out)
        return out
    except (OSError, subprocess.SubprocessError) as e:
        if os.path.exists(tmp):
            os.remove(tmp)
        # WAV سليم ممكن يعدي من غير تحويل؛ غير كده الخطأ واضح لصاحب الطلب
        if ref.lower().endswith(".wav"):
            print(f"clone convert failed, using original wav: {e}",
                  file=sys.stderr, flush=True)
            return ref
        raise RuntimeError(
            f"ما قدرناش نقرأ ملف الصوت ({os.path.basename(ref)})، "
            f"جرّب ملف WAV أو MP3 سليم") from e


def generate(model, states, voice, text):
    import numpy as np

    # تطبيع على مفردات الموديل: همزات وعلامات ترقيم عربية بره المفردات
    text = normalize_text(text)
    if voice.startswith("clone:"):
        ref = os.path.join("voices", os.path.basename(voice[6:].strip()))
        if not os.path.isfile(ref):
            raise FileNotFoundError(f"ملف الصوت مش موجود: {ref}")
        ref = normalize_clone_ref(ref, model.sample_rate)
    else:
        ref = PRESETS.get(voice, PRESETS["alba"])
    # حالة الصوت تتحسب مرة وتتخزن، فالطلب اللي بعده بنفس الصوت أسرع
    if ref not in states:
        states[ref] = model.get_state_for_audio_prompt(ref)
    # كل جملة تتولّد لوحدها ويتقص سكوت أطرافها ويتلزقوا بسكوت
    # قصير. max_tokens=200 هو حد إعداد الموديل نفسه
    # (chunk_target_tokens)، والافتراضي في المكتبة 50 بس فكان
    # بيقطّع الجملة الواحدة لقطع صغيرة كل واحدة تبدأ من الأول
    # وتقف في آخرها، وده اللي خلا الكلام بيقطع وبيقف كتير.
    chunks = split_text(text)
    pieces = []
    for i, chunk in enumerate(chunks):
        # حارس الناتج الفارغ: لو الموديل وقف فورًا وطلّع صمت أو مقطع
        # أقصر من عُشر ثانية، نعيد المحاولة مرة، ولو فضل فارغًا نفشل
        # بخطأ واضح بدل ما نحفظ ملفًا فارغًا ونقول للزائر «خلص».
        for attempt in (1, 2):
            t0 = time.time()
            audio = model.generate_audio(states[ref], chunk,
                                         max_tokens=200)
            pcm = (np.clip(audio.numpy(), -1, 1) * 32767).astype(np.int16)
            pcm = trim_silence(pcm, model.sample_rate)
            ok, why = validate_pcm(pcm, model.sample_rate)
            print(f"chunk {i + 1}/{len(chunks)} "
                  f"audio {len(pcm)/model.sample_rate:.2f}s "
                  f"generation {time.time()-t0:.2f}s attempt={attempt} {why}",
                  flush=True)
            if ok:
                pieces.append(pcm)
                break
        else:
            raise RuntimeError("الموديل طلّع صوت فارغ، جرّب تاني أو غيّر النص")
        if i + 1 < len(chunks):
            pieces.append(np.zeros(int(model.sample_rate * 0.12),
                                   dtype=np.int16))
    return np.concatenate(pieces) if len(pieces) > 1 else pieces[0]


def validate_pcm(pcm, sample_rate):
    """الناتج صوت حقيقي؟ مدة كافية ومستوى مسموع، مش صمت."""
    import numpy as np

    if len(pcm) < sample_rate // 10:
        return False, f"too short ({len(pcm)} samples)"
    rms = float(np.sqrt(np.mean(pcm.astype(np.float64) ** 2)))
    if rms < 30:  # صمت عمليًا (المقياس كامل 32767)
        return False, f"silent (rms={rms:.1f})"
    return True, f"rms={rms:.0f}"


def parse_asr_output(stdout):
    """مخرجات المشغّل: سطر JSON لكل مقطع، كل مقطع قائمة كلمات بتوقيتاتها."""
    words = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("["):
            continue
        for w in json.loads(line):
            t = (w.get("text") or "").strip()
            if t:
                words.append(t)
    return " ".join(words)


def transcribe_file(path, threads):
    """فك أي صيغة صوت لـ16kHz أحادي float32 بـffmpeg، وفرّغ بـTinyASR.
    threads = نصيب التفريغ من الأنوية (4 لوحده، 1 لو التوليد شغال معاه)."""
    raw = path + ".f32"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-threads", str(threads), "-i", path,
         "-ac", "1", "-ar", "16000", "-f", "f32le", raw],
        check=True, capture_output=True, text=True, timeout=300,
    )
    try:
        proc = subprocess.Popen(
            [ASR_BIN, ASR_MODEL, ASR_VAD, raw, ASR_LANG, str(threads)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        register_asr_pid(proc.pid)  # لو التوليد دخل في النص يتثبّت على نواة
        stdout, stderr = proc.communicate(timeout=1800)
        if proc.returncode != 0:
            raise RuntimeError(f"asr_run failed: {stderr.strip()[-500:]}")
    finally:
        if os.path.exists(raw):
            os.remove(raw)
    print(stderr.strip().splitlines()[-1] if stderr.strip() else "",
          flush=True)
    return parse_asr_output(stdout)


def asr_assets_ready():
    return (os.path.isfile(ASR_BIN) and os.access(ASR_BIN, os.X_OK)
            and os.path.isfile(ASR_MODEL) and os.path.isfile(ASR_VAD))


def handle_asr(issue):
    # جلسة بدأت قبل إضافة التفريغ (أو بناء المشغّل فشل فيها) مفيهاش
    # أصول TinyASR: ما نقفلش الطلب بخطأ، نسيبه مفتوح والجلسة الجاية
    # (الوسيط بيصحّيها لما يلاقي الجلسة الصاحية أقدم من آخر كود)
    # تلقطه وتفرّغه. ده اللي علّق طلب تفريغ في الطابور قبل كده.
    if not asr_assets_ready():
        raise DeferredRequest(
            f"asr assets missing in this session "
            f"(bin={ASR_BIN} model={ASR_MODEL} vad={ASR_VAD})")
    number = issue["number"]
    m = re.search(r"file:\s*(\S+)", issue.get("body") or "")
    if not m:
        write_error(issue, "طلب تفريغ غير صالح.")
        close_issue(number, "طلب تفريغ غير صالح.")
        return
    pull_latest()  # ملف الصوت اترفع بعد بداية الجلسة غالبًا
    src = os.path.join("asr-inbox", os.path.basename(m.group(1)))
    if not os.path.isfile(src):
        raise FileNotFoundError(f"ملف الصوت مش موجود: {src}")
    threads = begin_asr()
    try:
        text = transcribe_file(src, threads)
    finally:
        end_asr()
    os.makedirs("outputs", exist_ok=True)
    with open(f"outputs/{output_name(issue, 'asr')}", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    push_output(number)
    rid = request_id(issue)
    link = (f"https://seeauxyz.github.io/one/?id={rid}" if rid
            else f"https://seeauxyz.github.io/one/?asr={number}")
    close_issue(number, f"خلص التفريغ! رقم الطلب {rid}، شوفه: {link}")
    print(f"done asr issue #{number} id={rid}: {len(text)} chars", flush=True)


def handle(model, states, issue):
    number = issue["number"]
    parsed = parse_request(issue.get("body"))
    if not parsed:
        write_error(issue, "طلب غير صالح.")
        close_issue(number, "طلب غير صالح.")
        return
    voice, text = parsed
    pull_latest()
    begin_tts()
    try:
        pcm = generate(model, states, voice, text)
    finally:
        end_tts()
    os.makedirs("outputs", exist_ok=True)
    out = f"outputs/{output_name(issue, 'tts')}"
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(model.sample_rate)
        w.writeframes(pcm.tobytes())
    push_output(number)
    rid = request_id(issue)
    link = (f"https://seeauxyz.github.io/one/?id={rid}" if rid
            else f"https://seeauxyz.github.io/one/?issue={number}")
    close_issue(number, f"خلص! رقم الطلب {rid}، اسمع الصوت: {link}")
    print(f"done issue #{number} id={rid}", flush=True)


def dispatch_successor():
    """لو الجلسة خلصت وفيه طلبات مستنية، تصحّي جلسة جديدة تكملها."""
    try:
        api("POST", "/actions/workflows/generate.yml/dispatches", {"ref": "main"})
        print("successor session dispatched", flush=True)
    except Exception as e:
        print(f"successor dispatch failed: {e}", file=sys.stderr, flush=True)


SESSION_FILE = os.path.abspath(__file__)


def _session_code_hash():
    try:
        with open(SESSION_FILE, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def maybe_self_update(start, deadline, saw_request):
    """لو session.py اتحدث في المستودع والجلسة صاحية، أعد تشغيل
    الجلسة بالكود الجديد بدل ما تفضل نص ساعة بكود قديم ما يعرفش
    طلبات جديدة (ده اللي علّق التفريغ: جلسة من قبل إضافته).
    بيتنادى بس والجلسة فاضية تمامًا، وبيحافظ على معاد نهاية النص
    ساعة الأصلي. بيرجع hash الكود الحالي لو ما عملش إعادة تشغيل."""
    pull_latest()
    current = _session_code_hash()
    if (not current or current == _session_code_hash_at_start
            or current == _self_update_attempted[0]):
        return current
    _self_update_attempted[0] = current  # محاولة واحدة لكل نسخة كود
    # اتأكد إن الكود الجديد سليم نحويًا قبل ما نرمي الجلسة الشغالة
    check = subprocess.run(
        [sys.executable, "-m", "py_compile", SESSION_FILE],
        capture_output=True, text=True)
    if check.returncode != 0:
        print(f"self-update skipped, new code broken: {check.stderr[-300:]}",
              file=sys.stderr, flush=True)
        return current
    print("session code updated in repo, restarting session with new code",
          flush=True)
    os.environ["SESSION_START_EPOCH"] = str(start)
    os.environ["SESSION_DEADLINE_EPOCH"] = str(deadline)
    os.environ["SESSION_SAW_REQUEST"] = "1" if saw_request else "0"
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, SESSION_FILE])


_session_code_hash_at_start = _session_code_hash()
_self_update_attempted = [None]


def main():
    if not TOKEN:
        sys.exit("GH_TOKEN missing")
    print("loading model once...", flush=True)
    model = load_model()
    states = {}
    # بعد إعادة تشغيل ذاتية (تحديث كود) النص ساعة بتكمل من أصلها
    start = float(os.environ.get("SESSION_START_EPOCH") or time.time())
    deadline = float(os.environ.get("SESSION_DEADLINE_EPOCH")
                     or start + SESSION_MINUTES * 60)
    etag = None
    seen = set()
    counters = {"enqueued": 0, "processed": 0, "skipped": 0, "active": 0}
    saw_request_before = os.environ.get("SESSION_SAW_REQUEST") == "1"
    counter_lock = threading.Lock()
    stop = threading.Event()  # بعد النص ساعة: اللي في الإيد يخلّص، والباقي للجلسة الجاية
    tts_q, asr_q = queue.Queue(), queue.Queue()
    print(f"warm session ready, {SESSION_MINUTES:.0f} minutes, "
          f"cores solo={SOLO_CORES} shared tts={TTS_SHARED_CORES} "
          f"asr={ASR_SHARED_CORES}", flush=True)

    def bump(key):
        with counter_lock:
            counters[key] += 1

    def worker(q, fn):
        while True:
            issue = q.get()
            try:
                if issue is None:
                    return
                if stop.is_set():
                    bump("skipped")  # ما بدأش قبل نهاية النص ساعة، للجلسة الجاية
                    continue
                bump("active")
                try:
                    fn(issue)
                except DeferredRequest as e:
                    # الجلسة دي ما تقدرش تعالجه: يفضل مفتوح للجلسة
                    # الجاية، من غير ملف خطأ ولا قفل
                    print(f"issue #{issue['number']} id={request_id(issue)} "
                          f"deferred to next session: {e}", flush=True)
                    bump("skipped")
                except Exception as e:
                    print(f"issue #{issue['number']} id={request_id(issue)} "
                          f"failed: {e}", file=sys.stderr, flush=True)
                    try:
                        write_error(issue, f"حصلت مشكلة في المعالجة: {e}")
                    except Exception:
                        pass
                    try:
                        close_issue(issue["number"], f"حصلت مشكلة في المعالجة: {e}")
                    except Exception:
                        pass
                else:
                    bump("processed")
                finally:
                    with counter_lock:
                        counters["active"] -= 1
            finally:
                q.task_done()

    # عامل للتوليد وعامل للتفريغ بيشتغلوا بالتوازي، وتوزيع الأنوية
    # بينهم بيتظبط في begin_tts/begin_asr لحظة بداية كل شغلانة.
    threads = [
        threading.Thread(target=worker, args=(tts_q, lambda i: handle(model, states, i)),
                         name="tts-worker", daemon=True),
        threading.Thread(target=worker, args=(asr_q, handle_asr),
                         name="asr-worker", daemon=True),
    ]
    for t in threads:
        t.start()

    empty_exit = False
    last_update_check = time.time()
    while time.time() < deadline:
        try:
            reqs, etag = pending_requests(etag)
        except Exception as e:
            print(f"poll failed: {e}", file=sys.stderr, flush=True)
            reqs = None
        if reqs:
            for issue in reqs:
                if issue["number"] in seen:
                    continue
                seen.add(issue["number"])
                bump("enqueued")
                # طابور FIFO لكل نوع: الأقدم أولًا، وعامل واحد لكل نوع
                # فكل طلب يتعالج لوحده من غير مزاحمة من نفس نوعه.
                if ASR_MARKER in (issue.get("body") or ""):
                    asr_q.put(issue)
                    kind, q = "asr", asr_q
                else:
                    tts_q.put(issue)
                    kind, q = "tts", tts_q
                print(f"queued {kind} issue #{issue['number']} "
                      f"id={request_id(issue)} waiting={q.qsize()}",
                      flush=True)
            etag = None  # القائمة اتغيرت، نسأل من غير كاش
        if (counters["enqueued"] == 0 and not saw_request_before
                and time.time() - start > EMPTY_GRACE_SECONDS):
            print("no requests, duplicate session exiting early", flush=True)
            empty_exit = True
            break
        # تحديث ذاتي: لو الكود اتغير في المستودع والجلسة فاضية تمامًا
        # (مفيش طلب في الإيد ولا في الطابور) ولسه فاضل وقت يستاهل،
        # أعد التشغيل بالكود الجديد. الطلبات المفتوحة بتفضل مفتوحة
        # والجلسة الجديدة بتلقطها، فمفيش طلب بيضيع في النص.
        if (time.time() - last_update_check >= 30
                and deadline - time.time() > 120
                and tts_q.empty() and asr_q.empty()
                and counters["active"] == 0):
            last_update_check = time.time()
            try:
                maybe_self_update(
                    start, deadline,
                    saw_request_before or counters["enqueued"] > 0)
            except Exception as e:
                print(f"self-update check failed: {e}",
                      file=sys.stderr, flush=True)
        time.sleep(POLL_SECONDS)

    stop.set()
    tts_q.put(None)
    asr_q.put(None)
    for t in threads:
        t.join()  # الشغلانة اللي في الإيد تخلّص حتى لو عدّينا المعاد
    if empty_exit:
        return

    # النص ساعة خلصت: نقف، بس لو فيه طلب مستني نصحّي جلسة جديدة ليه
    try:
        reqs, _ = pending_requests(None)
        if reqs:
            dispatch_successor()
    except Exception as e:
        print(f"final check failed: {e}", file=sys.stderr, flush=True)
    print(f"session over, processed {counters['processed']}, "
          f"skipped {counters['skipped']}", flush=True)


if __name__ == "__main__":
    main()
