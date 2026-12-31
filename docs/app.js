const REPO = "seeauxyz/one";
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

// لو رجعنا من طلب توليد: ?issue=رقم  -> نستنى الصوت يظهر في outputs
const issue = new URLSearchParams(location.search).get("issue");
if (issue) poll(issue);

async function poll(n) {
  const url = `https://raw.githubusercontent.com/${REPO}/main/outputs/issue-${n}.wav`;
  $("status").textContent = "الموديل شغال على معالج GitHub... بنستنى الصوت";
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

$("go").onclick = () => {
  const text = $("text").value.trim();
  if (!text) { $("status").textContent = "اكتب النص الأول."; return; }
  let v = voice;
  if (voice === "clone") {
    const f = $("cloneFile").value.trim();
    if (!f) { $("status").textContent = "ارفع صوتك واكتب اسم الملف."; return; }
    v = "clone:" + f;
  }
  const title = encodeURIComponent("توليد صوت");
  const body = encodeURIComponent(`voice: ${v}\ntext: ${text}\n\n<!-- see-tts-request -->`);
  // فتح طلب توليد على GitHub؛ الـworkflow بيشتغل لوحده ويرجع الصوت
  window.open(`https://github.com/${REPO}/issues/new?title=${title}&body=${body}`, "_blank");
  $("status").innerHTML = "اتفتح طلب التوليد في نافذة جديدة، اضغط <b>Submit new issue</b> هناك، وبعدين ارجع هنا واكتب رقم الطلب في الرابط كده: ?issue=الرقم";
};
