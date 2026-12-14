(function () {
  // Theme
  const root = document.documentElement;
  const saved = localStorage.getItem("studyflow_theme");
  if (saved === "dark" || saved === "light") root.setAttribute("data-theme", saved);

  function setTheme(next) {
    root.setAttribute("data-theme", next);
    localStorage.setItem("studyflow_theme", next);
  }

  const themeToggle = document.getElementById("themeToggle");
  if (themeToggle) {
    themeToggle.addEventListener("click", function () {
      const current = root.getAttribute("data-theme") === "dark" ? "dark" : "light";
      setTheme(current === "dark" ? "light" : "dark");
    });
  }

  // Mobile sidebar
  window.toggleSidebar = function () {
    const sb = document.getElementById("app-sidebar");
    const ov = document.getElementById("sidebarOverlay");
    if (sb) sb.classList.toggle("open");
    if (ov) ov.classList.toggle("open");
  };

  // Clickable rows
  document.querySelectorAll(".clickable-row[data-href]").forEach(function (row) {
    row.addEventListener("click", function (e) {
      if (e.target.closest("a, button, input, label")) return;
      const href = row.getAttribute("data-href");
      if (href) window.location.href = href;
    });
  });

  function setText(id, value) { const el = document.getElementById(id); if (el) el.textContent = value; }
  function setWidth(id, value) { const el = document.getElementById(id); if (el) el.style.width = value + "%"; }

  async function postJSON(url) {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({})
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  function applySubjectProgress(data) {
    if (!data || !data.subject_progress) return;
    setText("subjectPercent", data.subject_progress.percent);
    setWidth("subjectBar", data.subject_progress.percent);
    setText("subjectCount", data.subject_progress.completed);
    if (data.overall) {
      setText("overallPercent", data.overall.percent);
      setWidth("overallBar", data.overall.percent);
      setText("overallCount", data.overall.completed);
    }
  }

  // Unit toggles (subject page)
  document.addEventListener("change", async function (e) {
    const t = e.target;

    if (t.classList && t.classList.contains("js-unit-toggle")) {
      const unitId = t.dataset.unitId;
      const row = document.getElementById("unit-card-" + unitId);
      const label = document.getElementById("unit-badge-" + unitId);
      try {
        const data = await postJSON("/api/progress/unit/" + unitId);
        if (row) row.classList.toggle("completed", !!data.completed);
        if (label) label.textContent = data.completed ? "Completed" : "Mark complete";
        // sync checkbox state with server truth
        t.checked = !!data.completed;
        applySubjectProgress(data);
      } catch (err) {
        console.error(err);
        t.checked = !t.checked; // revert
      }
    }

    if (t.classList && t.classList.contains("js-exp-toggle")) {
      const expId = t.dataset.expId;
      const row = document.getElementById("exp-row-" + expId);
      try {
        const data = await postJSON("/api/progress/experiment/" + expId);
        if (row) row.classList.toggle("completed", !!data.completed);
        t.checked = !!data.completed;
        applySubjectProgress(data);
      } catch (err) {
        console.error(err);
        t.checked = !t.checked;
      }
    }
  });
})();
