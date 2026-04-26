const elStatus = document.getElementById("status");
const elLog = document.getElementById("log");

const btnNew = document.getElementById("btnNew");
const btnBuild = document.getElementById("btnBuild");
const btnAccuracy = document.getElementById("btnAccuracy");

const fileRun = document.getElementById("fileRun");
const fileSched = document.getElementById("fileSched");

const teacherSelect = document.getElementById("teacherSelect");
const btnDownloadTeacher = document.getElementById("btnDownloadTeacher");

function log(s) {
  elLog.textContent = (elLog.textContent + s + "\n").slice(-12000);
}

async function apiGet(url) {
  const r = await fetch(url, { cache: "no-store" });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || "request failed");
  return j;
}

async function apiPostJson(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {})
  });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || "request failed");
  return j;
}

async function apiPostFile(type, file) {
  const fd = new FormData();
  fd.append("type", type);
  fd.append("file", file);

  const r = await fetch("/api/upload", {
    method: "POST",
    body: fd
  });

  const j = await r.json();
  if (!r.ok) throw new Error(j.error || "upload failed");
  return j;
}

async function refresh() {
  const j = await apiGet("/api/session/status");

  if (!j.has_session) {
    elStatus.textContent = "сессии нет";
    return;
  }

  elStatus.textContent =
    `сессия: ok | run=${j.has_run} | sched=${j.has_sched} | unmatched=${j.has_unmatched} | output=${j.has_output}`;
}

async function uploadSelectedFile(type, inputEl) {
  try {
    if (!inputEl.files.length) return;

    const file = inputEl.files[0];
    await apiPostFile(type, file);
    await refresh();
  } catch (e) {
    elLog.textContent = "произошла ошибка";
  }
}

async function loadTeachers() {
  if (!teacherSelect) return;

  try {
    const j = await apiGet("/api/teachers");

    teacherSelect.innerHTML = '<option value="">выберите преподавателя</option>';

    (j.teachers || []).forEach((teacher) => {
      const opt = document.createElement("option");
      opt.value = teacher;
      opt.textContent = teacher;
      teacherSelect.appendChild(opt);
    });
  } catch (e) {
    // специально ничего не выводим, чтобы не засорять интерфейс
  }
}

btnNew.addEventListener("click", async () => {
  try {
    await apiPostJson("/api/session/new", {});
    elLog.textContent = "";
    fileRun.value = "";
    fileSched.value = "";

    if (teacherSelect) {
      teacherSelect.innerHTML = '<option value="">выберите преподавателя</option>';
    }

    await refresh();
  } catch (e) {
    elLog.textContent = "произошла ошибка";
  }
});

fileRun.addEventListener("change", async () => {
  await uploadSelectedFile("run", fileRun);
});

fileSched.addEventListener("change", async () => {
  await uploadSelectedFile("sched", fileSched);
});

btnBuild.addEventListener("click", async () => {
  try {
    await apiPostJson("/api/build_draft", {});
    await refresh();
    await loadTeachers();
    elLog.textContent = "расписание создано успешно !";
  } catch (e) {
    elLog.textContent = "произошла ошибка";
  }
});

if (btnAccuracy) {
  btnAccuracy.addEventListener("click", async () => {
    try {
      const j = await apiGet("/api/session/status");

      if (!j.has_session) {
        alert("Сначала создайте сессию");
        return;
      }

      if (!j.has_output) {
        alert("Сначала постройте расписание");
        return;
      }

      window.location.href = `/accuracy_view/${j.session}`;
    } catch (e) {
      elLog.textContent = "произошла ошибка";
    }
  });
}

if (btnDownloadTeacher) {
  btnDownloadTeacher.addEventListener("click", () => {
    if (!teacherSelect || !teacherSelect.value) {
      alert("Выберите преподавателя");
      return;
    }

    const teacher = teacherSelect.value;
    window.location.href = `/download/teacher?name=${encodeURIComponent(teacher)}`;
  });
}

refresh().catch(() => {});