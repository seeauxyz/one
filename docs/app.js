const REPO = "seeauxyz/one";
const WORKER_URL = "https://see-ai-tts.seeaixyz.workers.dev";
let voice = "alba";
const $ = id => document.getElementById(id);

document.querySelectorAll("#voices button").forEach(b => {
  b.onclick = () => {
    document.querySelectorAll("#voices button").forEach(x => x.classList.remove("sel"));
    b.classList.add("sel");
    voice = b.dataset.voice;
    $("cloneBox").hidden = voice !== "clone";
  };
});

const issue = new URLSearchParams(location.search).get("issue");
if (issue) poll(issue);

async function poll(n, warm) {
  const url = `https://raw.githubusercontent.com/${REPO}/main/outputs/issue-${n}.wav`;
  // جلسة صاحية: التوليد على طول. جلسة نايمة: بنصحيها وتحمّل الموديل الأول.
  $("status").textContent = warm
    ? "الجلسة صاحية، بيولّد دلوقتي..."
    : "بنصحّي الجلسة ونحمّل الموديل، حوالي دقيقة...";
  for (let i = 0; i < 150; i++) {
    try {
      const r = await fetch(url + "?t=" + Date.now(), { method: "HEAD" });
      if (r.ok) {
        $("player").src = url; $("player").hidden = false; $("player").play();
        $("download").href = url; $("download").hidden = false;
        $("status").textContent = "خلص! اسمع الصوت.";
        return;
      }
    } catch (e) {}
    await new Promise(s => setTimeout(s, 2000));
  }
  $("status").textContent = "لسه مخلصش، حدّث الصفحة بعد شوية.";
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
    if (!r.ok || !data.issue) throw new Error(data.error || "فشل الطلب");
    history.replaceState(null, "", "?issue=" + data.issue);
    await poll(data.issue, data.warm);
  } catch (e) {
    $("status").textContent = "حصلت مشكلة: " + e.message;
  } finally {
    $("go").disabled = false;
  }
};
