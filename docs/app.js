const REPO = "seeauxyz/one";
// بعد نشر الـWorker حط رابطه هنا، مثال: https://see-ai-tts.اسمك.workers.dev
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

async function poll(n) {
  const url = `https://raw.githubusercontent.com/${REPO}/main/outputs/issue-${n}.wav`;
  $("status").textContent = "الموديل شغال... بنستنى الصوت";
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(url + "?t=" + Date.now(), { method: "HEAD" });
      if (r.ok) {
        $("player").src = url; $("player").hidden = false; $("player").play();
        $("download").href = url; $("download").hidden = false;
        $("status").textContent = "خلص! اسمع الصوت.";
        return;
      }
    } catch (e) {}
    await new Promise(s => setTimeout(s, 10000));
  }
  $("status").textContent = "لسه مخلصش، حدّث الصفحة بعد شوية.";
}

$("go").onclick = async () => {
  const text = $("text").value.trim();
  if (!text) { $("status").textContent = "اكتب النص الأول."; return; }
  let v = voice;
  if (voice === "clone") {
    const f = $("cloneFile").value.trim();
    if (!f) { $("status").textContent = "ارفع صوتك واكتب اسم الملف."; return; }
    v = "clone:" + f;
  }
  $("go").disabled = true;
  $("status").textContent = "بنبعت الطلب...";
  try {
    const r = await fetch(WORKER_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ voice: v, text }),
    });
    const data = await r.json();
    if (!r.ok || !data.issue) throw new Error(data.error || "فشل الطلب");
    history.replaceState(null, "", "?issue=" + data.issue);
    await poll(data.issue);
  } catch (e) {
    $("status").textContent = "حصلت مشكلة: " + e.message;
  } finally {
    $("go").disabled = false;
  }
};
