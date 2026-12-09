(() => {
  const $ = (id) => document.getElementById(id);

  let currentMode = "sketch";
  let auditInputType = "html";
  let currentRun = null;
  let baselineHtml = "";
  let polishedHtml = "";
  let exportedNextjs = "";
  let exportedGasFiles = {};
  let activeGasFile = "Code.gs";
  let selectedFile = null;
  let selectedAuditImage = null;

  const PRESET_ENDPOINTS = {
    ollama: { url: "http://localhost:11434/v1", model: "qwen3.5:9b" },
    gemini: { url: "https://generativelanguage.googleapis.com/v1beta/openai/", model: "gemini-2.5-flash" },
    openrouter: { url: "https://openrouter.ai/api/v1", model: "google/gemini-2.5-flash" },
    custom: { url: "", model: "" },
  };

  function showError(msg) {
    $("error-text").textContent = msg;
    $("error-banner").classList.remove("hidden");
  }

  function clearError() {
    $("error-banner").classList.add("hidden");
  }

  async function readJsonSafe(res) {
    const text = await res.text();
    try {
      return JSON.parse(text);
    } catch {
      return { detail: text || `HTTP ${res.status} ${res.statusText}` };
    }
  }

  function setBusy(busy, title = "Running pipeline...", sub = "Local vision models + Playwright render may take 20-90 seconds.") {
    $("run-baseline-btn").disabled = busy;
    $("run-audit-btn").disabled = busy;
    $("run-polish-btn").disabled = busy || !currentRun;
    if (busy) {
      $("loading-title").textContent = title;
      $("loading-sub").textContent = sub;
      $("empty-state").classList.add("hidden");
      $("results-area").classList.add("hidden");
      $("loading-state").classList.remove("hidden");
    } else {
      $("loading-state").classList.add("hidden");
      if (currentRun) $("results-area").classList.remove("hidden");
      else $("empty-state").classList.remove("hidden");
    }
  }

  function getBaseProvider() {
    return {
      base_url: $("base-url").value.trim(),
      model: $("base-model").value.trim(),
      api_key: $("base-key").value.trim() || "ollama",
      send_image: true,
      fast_mode: $("base-fast-mode").checked,
      num_ctx: 8192,
    };
  }

  function getRefinerProvider() {
    return {
      base_url: $("refiner-url").value.trim(),
      model: $("refiner-model").value.trim(),
      api_key: $("refiner-key").value.trim(),
      send_image: true,
      fast_mode: $("base-fast-mode").checked,
      num_ctx: 8192,
    };
  }

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      if (data.default_provider) {
        $("base-url").value = data.default_provider.base_url;
        $("base-model").value = data.default_provider.model;
      }
      if (data.default_refiner && data.default_refiner.base_url) {
        $("refiner-url").value = data.default_refiner.base_url;
        $("refiner-model").value = data.default_refiner.model || "";
      }
      const dot = $("health-dot");
      if (data.ollama_reachable) {
        dot.className = "h-2 w-2 rounded-full bg-accent";
        $("health-text").textContent = `Ollama ready (${data.default_provider.model})`;
      } else {
        dot.className = "h-2 w-2 rounded-full bg-amber-400";
        $("health-text").textContent = "Ollama offline (custom API still usable)";
      }
    } catch {
      $("health-text").textContent = "Server status unknown";
    }
  }

  function switchMode(mode) {
    currentMode = mode;
    const isSketch = mode === "sketch";
    $("mode-sketch-btn").setAttribute("aria-selected", String(isSketch));
    $("mode-audit-btn").setAttribute("aria-selected", String(!isSketch));
    $("mode-sketch-btn").className = isSketch
      ? "cursor-pointer rounded-md bg-muted px-3 py-2 text-xs font-semibold text-fg transition-colors"
      : "cursor-pointer rounded-md px-3 py-2 text-xs font-semibold text-sub hover:text-fg transition-colors";
    $("mode-audit-btn").className = !isSketch
      ? "cursor-pointer rounded-md bg-muted px-3 py-2 text-xs font-semibold text-fg transition-colors"
      : "cursor-pointer rounded-md px-3 py-2 text-xs font-semibold text-sub hover:text-fg transition-colors";
    $("panel-sketch").classList.toggle("hidden", !isSketch);
    $("panel-audit").classList.toggle("hidden", isSketch);
    $("polish-btn-label").textContent = isSketch ? "Polish with Another AI" : "Revise Automatically with AI";
  }

  function switchAuditType(type) {
    auditInputType = type;
    const isHtml = type === "html";
    $("audit-type-html-btn").setAttribute("aria-selected", String(isHtml));
    $("audit-type-img-btn").setAttribute("aria-selected", String(!isHtml));
    $("audit-type-html-btn").className = isHtml
      ? "cursor-pointer rounded-md bg-muted px-2.5 py-1.5 text-xs font-semibold text-fg transition-colors"
      : "cursor-pointer rounded-md px-2.5 py-1.5 text-xs font-semibold text-sub hover:text-fg transition-colors";
    $("audit-type-img-btn").className = !isHtml
      ? "cursor-pointer rounded-md bg-muted px-2.5 py-1.5 text-xs font-semibold text-fg transition-colors"
      : "cursor-pointer rounded-md px-2.5 py-1.5 text-xs font-semibold text-sub hover:text-fg transition-colors";
    $("audit-html-wrap").classList.toggle("hidden", !isHtml);
    $("audit-img-wrap").classList.toggle("hidden", isHtml);
  }

  function switchView(view) {
    ["preview", "shots", "report", "code"].forEach((v) => {
      $(`view-${v}`).classList.toggle("hidden", v !== view);
    });
    document.querySelectorAll(".view-tab").forEach((btn) => {
      const active = btn.dataset.view === view;
      btn.setAttribute("aria-selected", String(active));
      btn.className = active
        ? "view-tab cursor-pointer rounded-md bg-muted px-3 py-1.5 text-xs font-semibold text-fg"
        : "view-tab cursor-pointer rounded-md px-3 py-1.5 text-xs font-semibold text-sub hover:text-fg";
    });
  }

  async function renderRun(run) {
    currentRun = run;
    $("run-polish-btn").disabled = false;
    $("empty-state").classList.add("hidden");
    $("results-area").classList.remove("hidden");

    const baseStage = run.baseline;
    const polStage = run.polished;
    const activeStage = polStage || baseStage;
    const activeReport = activeStage.report;

    $("score-baseline").textContent = String(baseStage.report.total_score);
    $("meta-baseline").textContent = `${baseStage.provider.model} • ${(baseStage.latency_ms / 1000).toFixed(1)}s`;

    const deltaEl = $("score-delta");
    if (polStage) {
      $("score-polished").textContent = String(polStage.report.total_score);
      const diff = polStage.report.total_score - baseStage.report.total_score;
      deltaEl.textContent = `${diff >= 0 ? "+" : ""}${diff}`;
      deltaEl.className = diff >= 0
        ? "rounded bg-accent/20 px-1.5 py-0.5 font-mono text-xs font-semibold tabular-nums text-accent"
        : "rounded bg-danger/20 px-1.5 py-0.5 font-mono text-xs font-semibold tabular-nums text-red-300";
      deltaEl.classList.remove("hidden");
      $("meta-polished").textContent = `${polStage.provider.model} (${polStage.used_vision ? "vision" : "text-only"}) • ${(polStage.latency_ms / 1000).toFixed(1)}s`;
    } else {
      $("score-polished").textContent = "--";
      deltaEl.classList.add("hidden");
      $("meta-polished").textContent = "Click Polish / Revise to run Step 2";
    }

    const breakdown = $("score-breakdown");
    const items = run.mode === "sketch"
      ? [
          ["Structure", `${activeReport.structure_score}/35`],
          ["Layout", `${activeReport.layout_score}/25`],
          ["WCAG/A11y", `${activeReport.accessibility_score}/20`],
          ["Visual", `${activeReport.visual_score}/20`],
        ]
      : (run.mode === "audit_image" && !polStage)
        ? [
            ["Visual/UX", `${activeReport.visual_score}/30`],
            ["Scaled", `${activeReport.total_score}/100`],
            ["DOM/WCAG", "On Revise"],
            ["Mode", "Screenshot"],
          ]
        : [
            ["Layout", `${activeReport.layout_score}/35`],
            ["WCAG/A11y", `${activeReport.accessibility_score}/35`],
            ["Visual/UX", `${activeReport.visual_score}/30`],
            ["Mode", run.mode === "audit_image" ? "Revised UI" : "Audit"],
          ];
    breakdown.innerHTML = items
      .map(([k, v]) => `<div class="flex justify-between"><dt class="text-sub">${k}</dt><dd class="text-fg">${v}</dd></div>`)
      .join("");

    // Structural Drift Warning
    const drift = activeReport.drift;
    if (drift && drift.has_drift) {
      const parts = [];
      if (drift.missing_ids.length) parts.push(`Missing IDs: ${drift.missing_ids.join(", ")}`);
      if (drift.extra_ids.length) parts.push(`Extra IDs: ${drift.extra_ids.join(", ")}`);
      if (drift.order_inversions.length) parts.push(drift.order_inversions.join("; "));
      $("drift-text").textContent = parts.join(" | ");
      $("drift-banner").classList.remove("hidden");
    } else {
      $("drift-banner").classList.add("hidden");
    }

    // Fetch HTML for sandboxed iframe previews (or show uploaded UI screenshot when in screenshot-audit mode)
    if (baseStage.html_file) {
      baselineHtml = await (await fetch(`/api/runs/${run.run_id}/artifacts/${baseStage.html_file}`)).text();
      $("iframe-baseline").srcdoc = baselineHtml;
      $("baseline-iframe-wrap").classList.remove("hidden");
      $("baseline-img-wrap").classList.add("hidden");
      $("baseline-html-actions").classList.remove("hidden");
      $("baseline-preview-label").textContent = "Baseline Render (sandboxed)";
    } else {
      baselineHtml = "";
      $("iframe-baseline").srcdoc = "";
      $("baseline-audit-img").src = `/api/runs/${run.run_id}/artifacts/${baseStage.report.desktop_screenshot}?t=${Date.now()}`;
      $("baseline-iframe-wrap").classList.add("hidden");
      $("baseline-img-wrap").classList.remove("hidden");
      $("baseline-html-actions").classList.add("hidden");
      $("baseline-preview-label").textContent = "Original UI Screenshot";
    }

    if (polStage && polStage.html_file) {
      polishedHtml = await (await fetch(`/api/runs/${run.run_id}/artifacts/${polStage.html_file}`)).text();
      $("iframe-polished").srcdoc = polishedHtml;
      $("polished-preview-wrap").classList.remove("hidden");
      $("preview-grid").className = "grid grid-cols-1 gap-4 xl:grid-cols-2";
    } else {
      polishedHtml = "";
      $("polished-preview-wrap").classList.add("hidden");
      $("preview-grid").className = "grid grid-cols-1 gap-4";
    }

    // Screenshots gallery
    const shots = [];
    if (run.mode === "sketch" && run.sketch_file) {
      shots.push(["Original Paper Sketch", `/api/runs/${run.run_id}/artifacts/${run.sketch_file}`]);
    }
    shots.push([
      run.mode === "audit_image" ? "Original UI Screenshot" : "Baseline Desktop (1440px)",
      `/api/runs/${run.run_id}/artifacts/${baseStage.report.desktop_screenshot}`,
    ]);
    if (baseStage.report.mobile_screenshot) {
      shots.push(["Baseline Mobile (375px)", `/api/runs/${run.run_id}/artifacts/${baseStage.report.mobile_screenshot}`]);
    }
    if (polStage) {
      shots.push(["Polished Desktop (1440px)", `/api/runs/${run.run_id}/artifacts/${polStage.report.desktop_screenshot}`]);
      if (polStage.report.mobile_screenshot) {
        shots.push(["Polished Mobile (375px)", `/api/runs/${run.run_id}/artifacts/${polStage.report.mobile_screenshot}`]);
      }
    }
    $("shots-grid").innerHTML = shots
      .map(
        ([label, url]) =>
          `<figure class="rounded-lg border border-line/60 bg-bg p-3"><figcaption class="mb-2 font-mono text-xs text-sub">${label}</figcaption><img src="${url}?t=${Date.now()}" alt="${label}" class="max-h-80 w-full rounded object-contain" /></figure>`
      )
      .join("");

    // Recommendations & Issues
    const recsList = $("recs-list");
    recsList.innerHTML = "";
    const recs = activeReport.recommendations.length ? activeReport.recommendations : ["No major recommendations — UI passed checks."];
    recs.forEach((r) => {
      const li = document.createElement("li");
      li.className = "rounded-lg border border-line/60 bg-bg px-3 py-2 text-sm text-fg";
      li.textContent = r;
      recsList.appendChild(li);
    });

    $("visual-feedback").textContent = activeReport.visual_feedback || "No visual critique recorded.";

    const issuesList = $("issues-list");
    issuesList.innerHTML = "";
    if (!activeReport.issues.length) {
      const li = document.createElement("li");
      li.className = "rounded-lg border border-accent/40 bg-accent/10 px-3 py-2 text-accent";
      li.textContent = "Zero deterministic or accessibility issues detected.";
      issuesList.appendChild(li);
    } else {
      activeReport.issues.forEach((iss) => {
        const li = document.createElement("li");
        const color = iss.severity === "high" ? "border-danger/60 text-red-200" : "border-amber-500/50 text-amber-200";
        li.className = `rounded-lg border ${color} bg-bg px-3 py-2`;
        li.textContent = `[${iss.category.toUpperCase()} / ${iss.severity}] ${iss.message}`;
        issuesList.appendChild(li);
      });
    }

    // Code & Blueprint
    if (run.blueprint) {
      $("blueprint-wrap").classList.remove("hidden");
      $("blueprint-code").textContent = JSON.stringify(run.blueprint, null, 2);
    } else {
      $("blueprint-wrap").classList.add("hidden");
    }
    $("html-code").textContent = polishedHtml || baselineHtml || "No HTML generated yet — click 'Revise Automatically with AI' to generate revised HTML from this screenshot.";
    exportedNextjs = "";
    exportedGasFiles = {};
    $("nextjs-code").classList.add("hidden");
    $("copy-nextjs-btn").classList.add("hidden");
    $("dl-nextjs-btn").classList.add("hidden");
    $("export-nextjs-btn").disabled = !(polishedHtml || baselineHtml);
    $("gas-preview-wrap").classList.add("hidden");
    $("copy-gas-btn").classList.add("hidden");
    $("dl-gas-btn").classList.add("hidden");
    $("export-gas-btn").disabled = !(polishedHtml || baselineHtml);
  }

  function downloadHtml(filename, content) {
    const blob = new Blob([content], { type: "text/html;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function copyHtml(btn, content) {
    await navigator.clipboard.writeText(content);
    const old = btn.textContent;
    btn.textContent = "Copied!";
    setTimeout(() => (btn.textContent = old), 1500);
  }

  // Wire events
  $("dismiss-error").addEventListener("click", clearError);
  $("mode-sketch-btn").addEventListener("click", () => switchMode("sketch"));
  $("mode-audit-btn").addEventListener("click", () => switchMode("audit"));
  $("audit-type-html-btn").addEventListener("click", () => switchAuditType("html"));
  $("audit-type-img-btn").addEventListener("click", () => switchAuditType("image"));
  document.querySelectorAll(".view-tab").forEach((b) => b.addEventListener("click", () => switchView(b.dataset.view)));

  $("vp-desktop-btn").addEventListener("click", () => {
    $("iframe-baseline").style.width = "1440px";
    $("iframe-polished").style.width = "1440px";
    $("vp-desktop-btn").className = "cursor-pointer rounded border border-line bg-muted px-2.5 py-1 font-mono text-[11px] text-fg";
    $("vp-mobile-btn").className = "cursor-pointer rounded border border-line bg-bg px-2.5 py-1 font-mono text-[11px] text-sub";
  });
  $("vp-mobile-btn").addEventListener("click", () => {
    $("iframe-baseline").style.width = "375px";
    $("iframe-polished").style.width = "375px";
    $("vp-mobile-btn").className = "cursor-pointer rounded border border-line bg-muted px-2.5 py-1 font-mono text-[11px] text-fg";
    $("vp-desktop-btn").className = "cursor-pointer rounded border border-line bg-bg px-2.5 py-1 font-mono text-[11px] text-sub";
  });

  $("refiner-preset").addEventListener("change", (e) => {
    const p = PRESET_ENDPOINTS[e.target.value];
    if (p && p.url) {
      $("refiner-url").value = p.url;
      $("refiner-model").value = p.model;
    }
  });

  function handleFile(file) {
    if (!file) return;
    selectedFile = file;
    $("drop-label").textContent = `${file.name} (${(file.size / 1024).toFixed(0)} KB)`;
    const img = $("sketch-preview");
    img.src = URL.createObjectURL(file);
    img.classList.remove("hidden");
  }

  $("sketch-input").addEventListener("change", (e) => handleFile(e.target.files[0]));
  $("drop-zone").addEventListener("dragover", (e) => {
    e.preventDefault();
    $("drop-zone").classList.add("border-accent");
  });
  $("drop-zone").addEventListener("dragleave", () => $("drop-zone").classList.remove("border-accent"));
  $("drop-zone").addEventListener("drop", (e) => {
    e.preventDefault();
    $("drop-zone").classList.remove("border-accent");
    if (e.dataTransfer.files.length) handleFile(e.dataTransfer.files[0]);
  });

  $("audit-file").addEventListener("change", async (e) => {
    const f = e.target.files[0];
    if (f) $("audit-html").value = await f.text();
  });

  function handleAuditImage(file) {
    if (!file) return;
    selectedAuditImage = file;
    $("audit-drop-label").textContent = `${file.name} (${(file.size / 1024).toFixed(0)} KB)`;
    const img = $("audit-img-preview");
    img.src = URL.createObjectURL(file);
    img.classList.remove("hidden");
  }

  $("audit-img-input").addEventListener("change", (e) => handleAuditImage(e.target.files[0]));
  $("audit-drop-zone").addEventListener("dragover", (e) => {
    e.preventDefault();
    $("audit-drop-zone").classList.add("border-accent");
  });
  $("audit-drop-zone").addEventListener("dragleave", () => $("audit-drop-zone").classList.remove("border-accent"));
  $("audit-drop-zone").addEventListener("drop", (e) => {
    e.preventDefault();
    $("audit-drop-zone").classList.remove("border-accent");
    if (e.dataTransfer.files.length) handleAuditImage(e.dataTransfer.files[0]);
  });

  $("run-baseline-btn").addEventListener("click", async () => {
    clearError();
    if (!selectedFile) return showError("Please upload a paper sketch image first.");
    const fd = new FormData();
    fd.append("image", selectedFile);
    fd.append("notes", $("sketch-notes").value.trim());
    fd.append("provider_config", JSON.stringify(getBaseProvider()));

    setBusy(true, "Analyzing sketch, generating baseline HTML & running Playwright audit...");
    try {
      const res = await fetch("/api/runs/baseline", { method: "POST", body: fd });
      const data = await readJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || "Baseline run failed");
      await renderRun(data);
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  });

  $("run-audit-btn").addEventListener("click", async () => {
    clearError();
    if (auditInputType === "image") {
      if (!selectedAuditImage) return showError("Please upload a UI screenshot to inspect.");
      const fd = new FormData();
      fd.append("image", selectedAuditImage);
      fd.append("notes", $("audit-notes").value.trim());
      fd.append("provider_config", JSON.stringify(getBaseProvider()));
      setBusy(true, "Auditing UI screenshot with Vision AI & generating recommendations...");
      try {
        const res = await fetch("/api/runs/audit-image", { method: "POST", body: fd });
        const data = await readJsonSafe(res);
        if (!res.ok) throw new Error(data.detail || "Screenshot audit failed");
        await renderRun(data);
      } catch (err) {
        showError(err.message);
      } finally {
        setBusy(false);
      }
      return;
    }

    const html = $("audit-html").value.trim();
    if (!html) return showError("Please paste or load existing HTML code to inspect.");
    setBusy(true, "Rendering UI in Playwright & generating quality recommendations...");
    try {
      const res = await fetch("/api/runs/audit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          html,
          notes: $("audit-notes").value.trim(),
          provider_config: getBaseProvider(),
        }),
      });
      const data = await readJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || "Audit run failed");
      await renderRun(data);
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  });

  $("run-polish-btn").addEventListener("click", async () => {
    clearError();
    if (!currentRun) return;
    const refiner = getRefinerProvider();
    if (!refiner.base_url || !refiner.model) return showError("Please fill Refiner Base URL and Model Name.");

    setBusy(true, "Polishing UI with Refiner AI & re-inspecting with Fixed Judge...");
    try {
      const res = await fetch(`/api/runs/${currentRun.run_id}/polish`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          refiner_provider_config: refiner,
          inspector_provider_config: getBaseProvider(),
          style_preset: $("style-preset").value,
          extra_instructions: $("polish-extra").value.trim(),
        }),
      });
      const data = await readJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || "Polish run failed");
      await renderRun(data);
    } catch (err) {
      showError(err.message);
    } finally {
      setBusy(false);
    }
  });

  $("copy-baseline-btn").addEventListener("click", (e) => copyHtml(e.currentTarget, baselineHtml));
  $("dl-baseline-btn").addEventListener("click", () => downloadHtml("baseline.html", baselineHtml));
  $("copy-polished-btn").addEventListener("click", (e) => copyHtml(e.currentTarget, polishedHtml));
  $("dl-polished-btn").addEventListener("click", () => downloadHtml("polished.html", polishedHtml));

  $("export-nextjs-btn").addEventListener("click", async () => {
    clearError();
    if (!currentRun) return;
    const refiner = getRefinerProvider();
    const provider = (refiner.base_url && refiner.model) ? refiner : getBaseProvider();
    const btn = $("export-nextjs-btn");
    btn.disabled = true;
    btn.textContent = "Converting to Next.js...";
    try {
      const res = await fetch(`/api/runs/${currentRun.run_id}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: "nextjs", provider_config: provider }),
      });
      const data = await readJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || "Export to Next.js failed");
      exportedNextjs = data.code;
      $("nextjs-code").textContent = exportedNextjs;
      $("nextjs-code").classList.remove("hidden");
      $("copy-nextjs-btn").classList.remove("hidden");
      $("dl-nextjs-btn").classList.remove("hidden");
    } catch (err) {
      showError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Convert to Next.js (.tsx)";
    }
  });
  $("copy-nextjs-btn").addEventListener("click", (e) => copyHtml(e.currentTarget, exportedNextjs));
  $("dl-nextjs-btn").addEventListener("click", () => downloadHtml("page.tsx", exportedNextjs));

  function selectGasFile(fname) {
    activeGasFile = fname;
    $("gas-code").textContent = exportedGasFiles[fname] || "";
    $("gas-file-tabs").querySelectorAll("button").forEach((b) => {
      const active = b.dataset.fname === fname;
      b.className = active
        ? "cursor-pointer rounded bg-muted px-2.5 py-1 font-mono text-xs font-semibold text-fg"
        : "cursor-pointer rounded border border-line/60 px-2.5 py-1 font-mono text-xs text-sub hover:text-fg";
    });
  }

  $("export-gas-btn").addEventListener("click", async () => {
    clearError();
    if (!currentRun) return;
    const refiner = getRefinerProvider();
    const provider = (refiner.base_url && refiner.model) ? refiner : getBaseProvider();
    const btn = $("export-gas-btn");
    btn.disabled = true;
    btn.textContent = "Generating Apps Script bundle...";
    try {
      const res = await fetch(`/api/runs/${currentRun.run_id}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target: "apps_script", provider_config: provider }),
      });
      const data = await readJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || "Export to Google Apps Script failed");
      exportedGasFiles = data.files || {};
      const tabs = $("gas-file-tabs");
      tabs.innerHTML = "";
      Object.keys(exportedGasFiles).forEach((fname) => {
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.fname = fname;
        b.textContent = fname;
        b.addEventListener("click", () => selectGasFile(fname));
        tabs.appendChild(b);
      });
      selectGasFile(exportedGasFiles["Code.gs"] ? "Code.gs" : Object.keys(exportedGasFiles)[0]);
      $("gas-preview-wrap").classList.remove("hidden");
      $("copy-gas-btn").classList.remove("hidden");
      $("dl-gas-btn").href = data.download_url;
      $("dl-gas-btn").classList.remove("hidden");
    } catch (err) {
      showError(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Export Apps Script (.zip)";
    }
  });
  $("copy-gas-btn").addEventListener("click", (e) => copyHtml(e.currentTarget, exportedGasFiles[activeGasFile] || ""));

  loadHealth();
})();
