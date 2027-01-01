// See AI — Cloudflare Worker وسيط
// 1) POST /            : يستقبل طلب توليد ويعمل Issue على GitHub، ولو ما فيش
//                        جلسة دافئة شغالة يصحّي واحدة (30 دقيقة تولّد فورًا)،
//                        ولو فيه جلسة صاحية يسيب الطلب ليها تلقطه على طول.
// 3) GET  /status      : الجلسة صاحية ولا نايمة (عشان الموقع يقول الحقيقة).
// 2) POST /upload-voice: يستقبل ملف صوت الاستنساخ من نفس صفحة الموقع
//                        ويرفعه لمجلد voices/ في المستودع بتوكنه المخفي،
//                        فالزائر ما يتحولش لـGitHub ولا يحتاج حساب.
// 4) POST /transcribe  : يستقبل ملف صوت للتفريغ (TinyASR العربي)، يرفعه
//                        لمجلد asr-inbox/ ويعمل Issue طلب تفريغ، ويصحّي
//                        نفس الجلسة الدافئة لو نايمة. النتيجة نص في
//                        outputs/asr-<id>.txt والموقع يعرضها في الصفحة.
// كل طلب توليد أو تفريغ له ID عشوائي من 15 رقمًا، ويدخل طابور نوعه
// (الأقدم أولًا، وطلب واحد من كل نوع في نفس الوقت). النتيجة باسم الـID:
// outputs/<id>.wav أو outputs/asr-<id>.txt، وGET /lookup?id=<15 رقمًا>
// يقول للزائر: خلصت، ولا لسه في الطابور ودوره رقم كام، ولا فشلت.
// التوكن سرّي عند Cloudflare بس (GITHUB_TOKEN)، مش في الموقع ولا المستودع.
// الصلاحيات المطلوبة للتوكن (مستودع seeauxyz/one بس):
//   Issues: Read and write  +  Contents: Read and write
//   + Actions: Read and write (تصحية الجلسة ومعرفة هي صاحية ولا لأ)

const REPO = "seeauxyz/one";
const ALLOWED_ORIGIN = "https://seeauxyz.github.io";
const VOICES = ["alba", "marius", "javert", "jean"];
const AUDIO_EXTS = ["wav", "mp3", "ogg", "m4a", "flac", "webm"];
const MAX_VOICE_BYTES = 10 * 1024 * 1024; // 10MB، مقطع 5–15 ثانية أصغر من كده بكتير
const MAX_ASR_BYTES = 25 * 1024 * 1024; // 25MB للتفريغ، دقائق كتير بصيغة مضغوطة

function cors() {
  return {
    "Access-Control-Allow-Origin": ALLOWED_ORIGIN,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Range",
    "Access-Control-Expose-Headers":
      "Content-Length, Content-Range, Accept-Ranges",
  };
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json", ...cors() },
  });
}

function ghHeaders(env) {
  return {
    "Authorization": `Bearer ${env.GITHUB_TOKEN}`,
    "Accept": "application/vnd.github+json",
    "User-Agent": "see-ai-worker",
    "Content-Type": "application/json",
  };
}

// تحويل ArrayBuffer لـbase64 على دفعات (من غير ما نفيض الستاك)
function toBase64(buf) {
  const bytes = new Uint8Array(buf);
  let bin = "";
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  }
  return btoa(bin);
}

// ID الطلب: 15 رقمًا عشوائيًا (أول رقم مش صفر)، الزائر يبحث بيه عن
// نتيجته بعدين. بنتأكد إنه مش مستخدم في نتيجة موجودة ولا طلب مفتوح.
function newRequestId() {
  const a = new Uint32Array(15);
  crypto.getRandomValues(a);
  return String(1 + (a[0] % 9)) +
    Array.from(a.slice(1), n => String(n % 10)).join("");
}

function rawOutputUrl(path) {
  return `https://raw.githubusercontent.com/${REPO}/main/outputs/${path}`;
}

// وجود النتيجة بنسأل عنه GitHub API نفسه مش raw CDN: الجلسة بترفع
// النتيجة وتقفل الطلب في ثواني، وraw ممكن يفضل شايف الملف مش موجود
// شوية بعد الرفع، فالبحث كان بيقول «فشل» على طلب ناجح أصلًا
// (تفريغ 855567043189628 خلص في 6 ثواني والموقع قال فشل).
// الـAPI بيرد من المستودع مباشرة من غير تأخير كاش.
async function outputExists(path, env) {
  if (env && env.GITHUB_TOKEN) {
    try {
      const r = await fetch(
        `https://api.github.com/repos/${REPO}/contents/outputs/${path}` +
        `?ref=main`,
        { headers: ghHeaders(env) });
      if (r.ok) return true;
      if (r.status === 404) return false;
    } catch {}
  }
  try {
    const r = await fetch(rawOutputUrl(path) + "?t=" + Date.now(),
      { method: "HEAD" });
    return r.ok;
  } catch { return false; }
}

// نص التفريغ من الوسيط نفسه عبر الـAPI، لنفس سبب تأخير raw فوق:
// الموقع لو جاب النص من raw بدري ممكن يلاقي 404 على نتيجة موجودة.
const TEXT_FILE_RE = /^asr-(\d{15}|\d+)\.txt$/;

async function serveText(url, env) {
  const id = url.searchParams.get("id") || "";
  const file = url.searchParams.get("file") ||
    (/^\d{15}$/.test(id) ? `asr-${id}.txt` : "");
  if (!TEXT_FILE_RE.test(file))
    return json({ error: "رقم الطلب لازم يكون 15 رقمًا" }, 400);
  const r = await fetch(
    `https://api.github.com/repos/${REPO}/contents/outputs/${file}` +
    `?ref=main`,
    { headers: { ...ghHeaders(env),
                 "Accept": "application/vnd.github.raw+json" } });
  if (!r.ok) return json({ error: "التفريغ لسه مش جاهز" }, 404);
  return new Response(await r.text(), {
    headers: { "Content-Type": "text/plain; charset=utf-8", ...cors() },
  });
}

// تقديم الصوت الناتج من الوسيط نفسه بنوع audio/wav صحيح.
// المشغّل كان بياخد الملف من raw.githubusercontent.com مباشرة،
// وده بيقدّم الـWAV بنوع عام مش audio/wav، فمتصفح الهاتف
// (أندرويد) كان بيرفضه ويعرض المشغّل 0:00/0:00 كأن الملف فارغ،
// مع إن الملف نفسه سليم وفيه كلام (طلب 518153141761749: 2.08 ثانية).
// هنا بنجيب الملف من المستودع ونرجّعه بـaudio/wav وطوله وRange،
// فالمشغّل يعرف مدته ويشغّله ويقدّم ويرجّع فيه.
const AUDIO_FILE_RE = /^(\d{15}|issue-\d+)\.wav$/;

async function serveAudio(url, request) {
  const id = url.searchParams.get("id") || "";
  const file = url.searchParams.get("file") ||
    (/^\d{15}$/.test(id) ? `${id}.wav` : "");
  if (!AUDIO_FILE_RE.test(file))
    return json({ error: "رقم الطلب لازم يكون 15 رقمًا" }, 400);
  const headers = {};
  const range = request.headers.get("Range");
  if (range) headers["Range"] = range;
  const r = await fetch(rawOutputUrl(file), { headers });
  if (!r.ok && r.status !== 206)
    return json({ error: "الصوت لسه مش جاهز" }, 404);
  const out = {
    "Content-Type": "audio/wav",
    "Accept-Ranges": "bytes",
    "Cache-Control": "public, max-age=86400",
    ...cors(),
  };
  for (const h of ["Content-Length", "Content-Range"]) {
    const v = r.headers.get(h);
    if (v) out[h] = v;
  }
  if (url.searchParams.get("download") === "1")
    out["Content-Disposition"] = `attachment; filename="${file}"`;
  return new Response(r.body, { status: r.status, headers: out });
}

// كل الطلبات المفتوحة (توليد + تفريغ) الأقدم أولًا، ده هو الطابور.
async function openRequests(env) {
  const all = [];
  for (let page = 1; page <= 20; page++) {
    const r = await fetch(
      `https://api.github.com/repos/${REPO}/issues` +
      `?state=open&sort=created&direction=asc&per_page=100&page=${page}`,
      { headers: ghHeaders(env) }
    );
    if (!r.ok) break;
    const issues = await r.json();
    for (const i of issues) {
      const body = i.body || "";
      if (!("pull_request" in i) &&
          (body.includes("see-tts-request") || body.includes("see-asr-request")))
        all.push(i);
    }
    if (issues.length < 100) break;
  }
  return all;
}

function requestType(issue) {
  return (issue.body || "").includes("see-asr-request") ? "asr" : "tts";
}

// دور الطلب في طابور نوعه: position=1 يعني بيتمعالج دلوقتي أو هو التالي،
// وahead = عدد الطلبات اللي قبله ولسه ما خلصتش.
function queueOf(reqs, issue) {
  const type = requestType(issue);
  const same = reqs.filter(i => requestType(i) === type);
  const idx = same.findIndex(i => i.number === issue.number);
  const position = idx >= 0 ? idx + 1 : 1;
  return { type, position, ahead: position - 1, total: same.length };
}

async function uniqueRequestId(env) {
  const open = await openRequests(env).catch(() => []);
  for (let tries = 0; tries < 5; tries++) {
    const id = newRequestId();
    if (open.some(i => (i.body || "").includes(`id: ${id}`))) continue;
    if (await outputExists(`${id}.wav`, env)) continue;
    if (await outputExists(`asr-${id}.txt`, env)) continue;
    return id;
  }
  return newRequestId();
}

// هات طلب برقم الـID حتى لو اتقفل: بحث GitHub الأول، ولو الفهرسة
// لسه ما لحقتش طلب لسه مقفول، مسح أحدث الطلبات كلها احتياطيًا.
async function findIssueById(env, id) {
  try {
    const q = encodeURIComponent(`repo:${REPO} "id: ${id}" in:body`);
    const r = await fetch(`https://api.github.com/search/issues?q=${q}`,
      { headers: ghHeaders(env) });
    if (r.ok) {
      const data = await r.json();
      const hit = (data.items || []).find(
        i => (i.body || "").includes(`id: ${id}`));
      if (hit) return hit;
    }
  } catch {}
  for (let page = 1; page <= 3; page++) {
    const r = await fetch(
      `https://api.github.com/repos/${REPO}/issues` +
      `?state=all&sort=created&direction=desc&per_page=100&page=${page}`,
      { headers: ghHeaders(env) });
    if (!r.ok) break;
    const issues = await r.json();
    const hit = issues.find(i => !("pull_request" in i) &&
      ((i.body || "").includes(`id: ${id}`) ||
       (i.title || "").includes(id)));
    if (hit) return hit;
    if (issues.length < 100) break;
  }
  return null;
}

// بحث برقم الطلب: خلصت؟ لسه في الطابور ودورها كام؟ فشلت؟ مش موجودة؟
async function lookup(url, env) {
  const id = url.searchParams.get("id") || "";
  if (!/^\d{15}$/.test(id))
    return json({ error: "رقم الطلب لازم يكون 15 رقمًا" }, 400);
  if (await outputExists(`${id}.wav`, env))
    return json({ id, status: "done", type: "tts",
                  url: rawOutputUrl(`${id}.wav`),
                  audioUrl: `${url.origin}/audio?id=${id}` });
  if (await outputExists(`asr-${id}.txt`, env))
    return json({ id, status: "done", type: "asr",
                  url: rawOutputUrl(`asr-${id}.txt`),
                  textUrl: `${url.origin}/text?id=${id}` });
  if (await outputExists(`${id}.error.txt`, env))
    return json({ id, status: "failed",
                  url: rawOutputUrl(`${id}.error.txt`) });
  const reqs = await openRequests(env);
  const mine = reqs.find(i => (i.body || "").includes(`id: ${id}`));
  if (mine) {
    // طلب مستني وجلسة قديمة صاحية ما تعرفوش: البحث نفسه يصحّي
    // جلسة جديدة وراها بدل ما الطلب يفضل معلّق لحد ما حد يطلب تاني
    const w = await wakeIfNeeded(env).catch(
      () => ({ warm: false, stale: false }));
    return json({ id, status: "queued", queue: queueOf(reqs, mine),
                  warm: w.warm, stale: !!w.stale });
  }
  // نتيجة اتحفظت باسم الـIssue من جلسة قديمة قبل تسمية رقم الطلب:
  // دور على الطلب نفسه وجرّب أسماء النتائج القديمة برقم الـIssue
  const issue = await findIssueById(env, id);
  if (issue) {
    const n = issue.number;
    if (await outputExists(`issue-${n}.wav`, env))
      return json({ id, status: "done", type: "tts", issue: n,
                    url: rawOutputUrl(`issue-${n}.wav`),
                    audioUrl: `${url.origin}/audio?file=issue-${n}.wav` });
    if (await outputExists(`asr-${n}.txt`, env))
      return json({ id, status: "done", type: "asr", issue: n,
                    url: rawOutputUrl(`asr-${n}.txt`),
                    textUrl: `${url.origin}/text?file=asr-${n}.txt` });
    if (issue.state === "closed") {
      // اتقفل من ثواني ولسه النتيجة مش باينة: ده سباق رفع/كاش مش
      // فشل مؤكد (الفشل الحقيقي له ملف .error.txt واتفحص فوق).
      // نقول «لسه بيتمعالج» خمس دقائق بعد القفل، وبعدها فشل.
      const closedAt = Date.parse(issue.closed_at || issue.updated_at || "");
      if (closedAt && Date.now() - closedAt < 5 * 60 * 1000)
        return json({ id, status: "queued", issue: n, warm: true,
                      queue: { type: requestType(issue), position: 1,
                               ahead: 0, total: 1 } });
      return json({ id, status: "failed", issue: n });
    }
    return json({ id, status: "queued", issue: n,
                  queue: queueOf(reqs, issue) });
  }
  return json({ id, status: "not_found" }, 404);
}

// ملفات الكود اللي الجلسة بتشغلها. رفع صوت أو نتيجة بيغيّر آخر
// commit في المستودع، فالمقارنة بآخر commit عمومًا كانت هتعتبر
// الجلسة قديمة بعد كل طلب؛ المقارنة بملفات الكود بس هي الصح.
const CODE_PATHS = ["session.py", ".github/workflows/generate.yml",
                    "asr_run.c"];

// وقت آخر تعديل على كود الجلسة، أو null لو ما عرفناش (ساعتها
// بنرجع للسلوك القديم: أي جلسة شغالة تعتبر صاحية).
async function latestCodeTime(env) {
  const times = await Promise.all(CODE_PATHS.map(async path => {
    try {
      const r = await fetch(
        `https://api.github.com/repos/${REPO}/commits` +
        `?path=${encodeURIComponent(path)}&per_page=1`,
        { headers: ghHeaders(env) });
      if (!r.ok) return null;
      const commits = await r.json();
      const date = commits[0]?.commit?.committer?.date;
      return date ? Date.parse(date) : null;
    } catch { return null; }
  }));
  const known = times.filter(t => t !== null);
  return known.length ? Math.max(...known) : null;
}

async function sessionRuns(env) {
  const byStatus = {};
  // "pending" هي حالة الجلسة المستنية في طابور concurrency، مش
  // "queued" بس: من غيرها الوسيط كان بيصحّي جلسة جديدة كل ما
  // يسأل، فاتكومت جلسات مكررة ورا بعض (تشغيلات 9-15).
  for (const status of ["in_progress", "queued", "pending"]) {
    const r = await fetch(
      `https://api.github.com/repos/${REPO}/actions/workflows/generate.yml/runs?status=${status}&per_page=5`,
      { headers: ghHeaders(env) });
    byStatus[status] = r.ok ? (await r.json()).workflow_runs || [] : [];
  }
  return byStatus;
}

// جلسة تقدر تعالج طلبات النهاردة؟ بس لو بدأت بعد آخر تعديل على
// كود الجلسة. جلسة بدأت قبل إضافة التفريغ فضلت صاحية نص ساعة
// والوسيط ساب طلب التفريغ ليها وهي ما تعرفوش، ففضل في الطابور.
function runIsCurrent(run, codeTime) {
  if (codeTime === null) return true;
  return Date.parse(run.created_at) >= codeTime;
}

async function sessionState(env) {
  const [runs, codeTime] = await Promise.all(
    [sessionRuns(env), latestCodeTime(env)]);
  const running = runs.in_progress || [];
  const queued = [...(runs.queued || []), ...(runs.pending || [])];
  return {
    warm: running.some(r => runIsCurrent(r, codeTime)),
    stale: running.length > 0 &&
      !running.some(r => runIsCurrent(r, codeTime)),
    queuedCurrent: queued.some(r => runIsCurrent(r, codeTime)),
  };
}

// تصحية الجلسة الدافئة لو نايمة أو صاحية بكود قديم، وترك الطلب
// ليها بس لو صاحية بالكود الحالي. الجلسة الجديدة بتقف في طابور
// concurrency ورا القديمة وتبدأ أول ما تخلص، فالطلب ما يضيعش.
async function wakeIfNeeded(env) {
  const state = await sessionState(env);
  if (state.warm) return { warm: true, stale: false, wakeError: null };
  if (state.queuedCurrent)
    return { warm: false, stale: state.stale, wakeError: null };
  const d = await fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/generate.yml/dispatches`,
    {
      method: "POST",
      headers: ghHeaders(env),
      body: JSON.stringify({ ref: "main" }),
    }
  );
  return { warm: false, stale: state.stale,
           wakeError: d.ok ? null : d.status };
}

// رفع ملف صوت من الموقع لمجلد في المستودع باسم فريد من عندنا:
// ما فيش كتابة فوق ملف حد، وما فيش أسماء غريبة من الزائر.
async function uploadAudio(request, env, { dir, prefix, maxBytes, tooBigMsg, commitMsg }) {
  let form;
  try { form = await request.formData(); }
  catch { return { error: json({ error: "طلب رفع غير صالح" }, 400) }; }

  const file = form.get("file");
  if (!file || typeof file === "string")
    return { error: json({ error: "اختار ملف الصوت الأول" }, 400) };
  if (file.size === 0) return { error: json({ error: "الملف فاضي" }, 400) };
  if (file.size > maxBytes)
    return { error: json({ error: tooBigMsg }, 413) };

  const ext = (String(file.name || "").split(".").pop() || "").toLowerCase();
  if (!AUDIO_EXTS.includes(ext))
    return { error: json({ error: "الصيغة مش مدعومة، ارفع WAV أو MP3" }, 400) };

  const rand = Math.random().toString(36).slice(2, 10);
  const name = `${prefix}-${Date.now()}-${rand}.${ext}`;

  const content = toBase64(await file.arrayBuffer());
  const r = await fetch(
    `https://api.github.com/repos/${REPO}/contents/${dir}/${name}`,
    {
      method: "PUT",
      headers: ghHeaders(env),
      body: JSON.stringify({ message: `${commitMsg}: ${name}`, content }),
    }
  );
  if (!r.ok)
    return { error: json({ error: "GitHub رفض رفع الصوت", status: r.status }, 502) };
  return { file: name };
}

async function uploadVoice(request, env) {
  const up = await uploadAudio(request, env, {
    dir: "voices", prefix: "voice", maxBytes: MAX_VOICE_BYTES,
    tooBigMsg: "الملف كبير، الحد 10 ميجا (مقطع 5–15 ثانية)",
    commitMsg: "رفع صوت استنساخ من الموقع",
  });
  if (up.error) return up.error;
  return json({ file: up.file });
}

// تفريغ: ارفع الصوت، اعمل Issue طلب، وصحّي نفس الجلسة الدافئة لو نايمة
async function transcribe(request, env) {
  const up = await uploadAudio(request, env, {
    dir: "asr-inbox", prefix: "asr", maxBytes: MAX_ASR_BYTES,
    tooBigMsg: "الملف كبير، الحد 25 ميجا",
    commitMsg: "رفع صوت للتفريغ من الموقع",
  });
  if (up.error) return up.error;

  const id = await uniqueRequestId(env);
  const r = await fetch(`https://api.github.com/repos/${REPO}/issues`, {
    method: "POST",
    headers: ghHeaders(env),
    body: JSON.stringify({
      title: `تفريغ صوت ${id}`,
      body: `id: ${id}\nfile: ${up.file}\n\n<!-- see-asr-request -->`,
    }),
  });
  if (!r.ok) return json({ error: "GitHub رفض طلب التفريغ", status: r.status }, 502);
  const issue = await r.json();
  const queue = queueOf(await openRequests(env), issue);

  const { warm, stale, wakeError } = await wakeIfNeeded(env);
  if (wakeError)
    return json({ error: "الطلب اتسجل بس تصحية الجلسة فشلت",
                  status: wakeError, id, issue: issue.number, queue }, 502);
  return json({ id, issue: issue.number, warm, stale, queue });
}

async function generate(request, env) {
  let body;
  try { body = await request.json(); }
  catch { return json({ error: "طلب غير صالح" }, 400); }

  // الحد 500 حرف، والقص عند آخر مسافة عشان ما نقطعش في نص كلمة
  let text = String(body.text || "").trim();
  if (text.length > 500) text = text.slice(0, 500).replace(/\s+\S*$/, "");
  let voice = String(body.voice || "alba").trim();
  if (!text) return json({ error: "اكتب النص الأول" }, 400);
  if (voice.startsWith("clone:")) {
    const name = voice.slice(6).replace(/[^A-Za-z0-9._-]/g, "");
    if (!name) return json({ error: "اسم ملف الصوت غير صالح" }, 400);
    voice = "clone:" + name;
  } else if (!VOICES.includes(voice)) {
    voice = "alba";
  }

  const id = await uniqueRequestId(env);
  const r = await fetch(`https://api.github.com/repos/${REPO}/issues`, {
    method: "POST",
    headers: ghHeaders(env),
    body: JSON.stringify({
      title: `توليد صوت ${id}`,
      body: `id: ${id}\nvoice: ${voice}\ntext: ${text}\n\n<!-- see-tts-request -->`,
    }),
  });

  if (!r.ok) return json({ error: "GitHub رفض الطلب", status: r.status }, 502);
  const issue = await r.json();
  const queue = queueOf(await openRequests(env), issue);

  // الجلسة صاحية؟ لو أيوه هتلقط الطلب في ثواني من غير تحميل.
  // لو نايمة (عدّت النص ساعة أو أول مرة) نصحّي جلسة جديدة تحمّل من الأول.
  const { warm, stale, wakeError } = await wakeIfNeeded(env);
  if (wakeError)
    return json({ error: "الطلب اتسجل بس تصحية الجلسة فشلت",
                  status: wakeError, id, issue: issue.number, queue }, 502);
  return json({ id, issue: issue.number, warm, stale, queue });
}

async function status(env) {
  const state = await sessionState(env);
  return json({ warm: state.warm, stale: state.stale });
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") return new Response(null, { headers: cors() });
    if (!env.GITHUB_TOKEN) return json({ error: "الوسيط مش مهيأ: ناقص GITHUB_TOKEN" }, 500);

    const url = new URL(request.url);
    const path = url.pathname;
    if (request.method === "GET" && path === "/status") return status(env);
    if (request.method === "GET" && path === "/lookup") return lookup(url, env);
    if (request.method === "GET" && path === "/audio") return serveAudio(url, request);
    if (request.method === "GET" && path === "/text") return serveText(url, env);
    if (request.method !== "POST") return json({ error: "POST only" }, 405);
    if (path === "/upload-voice") return uploadVoice(request, env);
    if (path === "/transcribe") return transcribe(request, env);
    return generate(request, env);
  },
};
