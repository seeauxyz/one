const REPO = "seeauxyz/one";
const WORKER_URL = "https://see-ai-tts.seeaixyz.workers.dev";
let voice = "alba";
const $ = id => document.getElementById(id);
const sleep = ms => new Promise(s => setTimeout(s, ms));
const rawUrl = path =>
  `https://raw.githubusercontent.com/${REPO}/main/outputs/${path}`;
// التشغيل من الوسيط بنوع audio/wav صحيح: raw بيقدّم الـWAV بنوع
// عام، فمشغّل الهاتف كان بيعرضه 0:00/0:00 كأنه فارغ وهو سليم.
const audioUrl = id => `${WORKER_URL}/audio?id=${id}`;
const audioFileUrl = file => `${WORKER_URL}/audio?file=${file}`;

document.querySelectorAll("#voices button").forEach(b => {
  b.onclick = () => {
    document.querySelectorAll("#voices button").forEach(x => x.classList.remove("sel"));
    b.classList.add("sel");
    voice = b.dataset.voice;
    $("cloneBox").hidden = voice !== "clone";
  };
});

// رقم الطلب (15 رقمًا) بيظهر فورًا بعد إرسال الطلب، وصاحبه يقدر ينسخه
// ويرجع يبحث بيه في أي وقت من قسم البحث تحت.
function showRequestId(id) {
  $("requestId").textContent = id;
  $("requestBox").hidden = false;
}

$("copyId").onclick = async () => {
  await navigator.clipboard.writeText($("requestId").textContent.trim());
  $("copyId").textContent = "اتنسخ";
  setTimeout(() => { $("copyId").textContent = "انسخ الرقم"; }, 2000);
};

function queueText(queue) {
  if (!queue) return "";
  if (queue.ahead === 0) return "طلبك الأول في الطابور، بيتمعالج دلوقتي.";
  return `قدامك ${queue.ahead} طلب في الطابور، دورك رقم ${queue.position}.`;
}

async function lookup(id) {
  const r = await fetch(`${WORKER_URL}/lookup?id=${id}`);
  return r.json().catch(() => ({}));
}

// نص التفريغ من الوسيط (بيجيبه من GitHub API) قبل raw: raw ممكن
// يتأخر في إظهار ملف لسه مرفوع، فالموقع كان بيقول فشل/يعرض 404
// على تفريغ ناجح. لو النص لسه مش جاهز نرجع null ونكمل انتظار.
async function fetchAsrText(info) {
  for (const u of [info.textUrl, info.url]) {
    if (!u) continue;
    try {
      const r = await fetch(u + (u.includes("?") ? "&" : "?") +
                            "t=" + Date.now());
      if (r.ok) return await r.text();
    } catch (e) {}
  }
  return null;
}

// انتظار نتيجة طلب برقمه: بنسأل عن ملف النتيجة كل ثانيتين، وكل عشر
// ثواني نحدّث دور الطلب في الطابور من الوسيط. الانتظار لحد نص ساعة
// عشان الطابور لو فيه طلبات كتير قبلك.
async function pollById(id, type, statusEl, warm, queue, stale) {
  const path = type === "asr" ? `asr-${id}.txt` : `${id}.wav`;
  // التفريغ بنسأل عنه الوسيط (GitHub API) مش raw المتأخر في الكاش
  const url = type === "asr" ? `${WORKER_URL}/text?id=${id}` : rawUrl(path);
  statusEl.textContent = (warm
    ? "الجلسة صاحية. "
    : stale
      ? "الجلسة الصاحية قديمة والجديدة في الطابور وراها، ممكن تستنى شوية. "
      : "بنصحّي الجلسة ونحمّل الموديل، حوالي دقيقة. ") + queueText(queue);
  let failedCount = 0;
  for (let i = 0; i < 900; i++) {
    try {
      const r = await fetch(url + (url.includes("?") ? "&" : "?") +
                            "t=" + Date.now(),
        type === "asr" ? {} : { method: "HEAD" });
      if (r.ok) {
        if (type === "asr") showAsrText(await r.text());
        else showAudio(audioUrl(id));
        statusEl.textContent = "خلص! رقم طلبك " + id;
        return true;
      }
    } catch (e) {}
    if (i > 0 && i % 5 === 0) {
      const info = await lookup(id).catch(() => null);
      if (info && info.status === "done") {
        // النتيجة ممكن تكون اتحفظت باسم الـIssue من جلسة قديمة،
        // والبحث لقاها: اعرضها من رابطها بدل انتظار ملف برقم الطلب
        if (info.type === "asr") {
          const text = await fetchAsrText(info);
          if (text === null) {
            statusEl.textContent = "خلص، بنجيب النص...";
            await sleep(2000);
            continue;
          }
          showAsrText(text);
        } else showAudio(info.audioUrl || audioUrl(id));
        statusEl.textContent = "خلص! رقم طلبك " + id;
        return true;
      } else if (info && info.status === "queued") {
        failedCount = 0;
        statusEl.textContent = queueText(info.queue);
      } else if (info && info.status === "failed") {
        // ما نعلنش فشل من أول رد: النتيجة ممكن تكون اترفعت ولسه
        // مش باينة للبحث (سباق كاش). تلات تأكيدات ورا بعض
        // (حوالي 30 ثانية) وبعدها بس نقول فشل.
        failedCount++;
        if (failedCount >= 3) {
          statusEl.textContent = "الطلب فشل، جرّب تاني.";
          return false;
        }
        statusEl.textContent = "بنأكد النتيجة...";
      }
    }
    await sleep(2000);
  }
  statusEl.textContent =
    "لسه مخلصش، احفظ رقم طلبك " + id + " وابحث بيه بعد شوية.";
  return false;
}

function showAudio(url) {
  const p = $("player");
  p.preload = "auto";
  p.src = url; p.hidden = false; p.load();
  // التشغيل التلقائي ممكن يترفض من غير لمسة، ساعتها الزرار جاهز
  p.play().catch(() => {});
  $("download").href = url + (url.includes("?") ? "&" : "?") + "download=1";
  $("download").hidden = false;
}

function showAsrText(text) {
  $("asrText").value = text.trim();
  $("asrText").hidden = false;
  $("asrCopy").hidden = false;
}

// روابط قديمة برقم الـIssue لسه شغالة
async function pollLegacy(n, type) {
  const path = type === "asr" ? `asr-${n}.txt` : `issue-${n}.wav`;
  const url = rawUrl(path);
  const statusEl = type === "asr" ? $("asrStatus") : $("status");
  statusEl.textContent = "بنستنى النتيجة...";
  for (let i = 0; i < 900; i++) {
    try {
      const r = await fetch(url + "?t=" + Date.now(),
        type === "asr" ? {} : { method: "HEAD" });
      if (r.ok) {
        if (type === "asr") showAsrText(await r.text());
        else showAudio(audioFileUrl(path));
        statusEl.textContent = "خلص!";
        return;
      }
    } catch (e) {}
    await sleep(2000);
  }
  statusEl.textContent = "لسه مخلصش، حدّث الصفحة بعد شوية.";
}

// رفع صوت الاستنساخ للوسيط من نفس الصفحة، وهو يرفعه للمستودع بتوكنه المخفي
async function uploadCloneVoice(file) {
  const form = new FormData();
  form.append("file", file);
  const r = await fetch(WORKER_URL + "/upload-voice", {
    method: "POST",
    body: form,
  });
  const data = await r.json();
  if (!r.ok || !data.file) throw new Error(data.error || "فشل رفع الصوت");
  return data.file;
}

$("go").onclick = async () => {
  const text = $("text").value.trim();
  if (!text) { $("status").textContent = "اكتب النص الأول."; return; }
  $("go").disabled = true;
  try {
    let v = voice;
    if (voice === "clone") {
      const f = $("cloneFile").files[0];
      if (!f) { $("status").textContent = "اختار ملف صوتك الأول."; return; }
      $("status").textContent = "بنرفع صوتك...";
      v = "clone:" + await uploadCloneVoice(f);
    }
    $("status").textContent = "بنبعت الطلب...";
    const r = await fetch(WORKER_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voice: v, text }),
    });
    const data = await r.json();
    if (!data.id) throw new Error(data.error || "فشل الطلب");
    showRequestId(data.id);
    history.replaceState(null, "", "?id=" + data.id);
    if (!r.ok) throw new Error(data.error || "فشل الطلب");
    await pollById(data.id, "tts", $("status"), data.warm, data.queue, data.stale);
  } catch (e) {
    $("status").textContent = "حصلت مشكلة: " + e.message;
  } finally {
    $("go").disabled = false;
  }
};

// تفريغ الصوت: ارفع الملف للوسيط، وهو يرفعه للمستودع ويعمل طلب
// ويصحّي نفس الجلسة الدافئة لو نايمة، والنص يظهر هنا في نفس الصفحة.
$("asrCopy").onclick = async () => {
  await navigator.clipboard.writeText($("asrText").value);
  $("asrStatus").textContent = "اتنسخ النص.";
};

$("asrGo").onclick = async () => {
  const f = $("asrFile").files[0];
  if (!f) { $("asrStatus").textContent = "اختار ملف الصوت الأول."; return; }
  $("asrGo").disabled = true;
  try {
    $("asrStatus").textContent = "بنرفع الصوت...";
    const form = new FormData();
    form.append("file", f);
    const r = await fetch(WORKER_URL + "/transcribe", {
      method: "POST",
      body: form,
    });
    const data = await r.json();
    if (!data.id) throw new Error(data.error || "فشل طلب التفريغ");
    showRequestId(data.id);
    history.replaceState(null, "", "?id=" + data.id);
    if (!r.ok) throw new Error(data.error || "فشل طلب التفريغ");
    await pollById(data.id, "asr", $("asrStatus"), data.warm, data.queue, data.stale);
  } catch (e) {
    $("asrStatus").textContent = "حصلت مشكلة: " + e.message;
  } finally {
    $("asrGo").disabled = false;
  }
};

// البحث برقم الطلب: اكتب الـ15 رقمًا، لو خلص تسمع صوتك أو تشوف التفريغ،
// ولو لسه في الطابور تعرف دورك وتستنى هنا لحد ما يخلص.
async function searchById(id) {
  id = String(id || "").replace(/\D/g, "");
  if (id.length !== 15) {
    $("searchStatus").textContent = "رقم الطلب لازم يكون 15 رقمًا.";
    return;
  }
  $("searchId").value = id;
  showRequestId(id);
  history.replaceState(null, "", "?id=" + id);
  $("searchStatus").textContent = "بندور على طلبك...";
  const info = await lookup(id).catch(() => null);
  if (!info || info.status === "not_found") {
    $("searchStatus").textContent =
      "مش لاقيين طلب بالرقم ده، اتأكد من الرقم.";
    return;
  }
  if (info.status === "failed") {
    $("searchStatus").textContent = "الطلب ده فشل، اعمل طلب جديد.";
    return;
  }
  if (info.status === "done") {
    if (info.type === "asr") {
      const text = await fetchAsrText(info);
      if (text === null) {
        $("searchStatus").textContent =
          "التفريغ خلص ولسه بيظهر، ابحث تاني بعد ثواني.";
        return;
      }
      showAsrText(text);
      $("searchStatus").textContent = "لقينا التفريغ، ظاهر تحت.";
    } else {
      showAudio(info.audioUrl || audioUrl(id));
      $("searchStatus").textContent = "لقينا صوتك، اسمعه تحت.";
    }
    return;
  }
  // لسه في الطابور: نستنى هنا ونعرض النتيجة أول ما تخلص
  $("searchStatus").textContent = queueText(info.queue);
  await pollById(id, info.queue.type, $("searchStatus"), info.warm, info.queue, info.stale);
}

$("searchGo").onclick = () => searchById($("searchId").value);
$("searchId").addEventListener("keydown", e => {
  if (e.key === "Enter") searchById($("searchId").value);
});

const params = new URLSearchParams(location.search);
const idParam = params.get("id");
if (idParam) searchById(idParam);
else if (params.get("issue")) pollLegacy(params.get("issue"), "tts");
else if (params.get("asr")) pollLegacy(params.get("asr"), "asr");
