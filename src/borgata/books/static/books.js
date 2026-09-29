// The Books: small, dependency-free behaviour on top of HTMX.
(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  // --- theme -------------------------------------------------------------------------
  window.borgataTheme = () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("borgata-theme", next); } catch (_) {}
  };

  // --- sidebar (narrow screens) -----------------------------------------------------
  window.borgataMenu = () => $(".sidebar")?.classList.toggle("open");

  // --- tabs: #board, #setup, ... ----------------------------------------------------
  function showTab(name) {
    const tabs = $$(".tabs a[data-tab]");
    if (!tabs.length) return;
    const wanted = tabs.some((t) => t.dataset.tab === name) ? name : tabs[0].dataset.tab;
    tabs.forEach((t) => t.classList.toggle("on", t.dataset.tab === wanted));
    $$(".tab").forEach((p) => p.classList.toggle("on", p.id === "tab-" + wanted));
  }
  window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

  // --- dialogs ----------------------------------------------------------------------
  window.borgataOpen = (id) => { const d = document.getElementById(id); if (d && !d.open) d.showModal(); };
  window.borgataClose = (id) => document.getElementById(id)?.close();

  // --- folder browser for Add racket ------------------------------------------------
  let current = "";
  window.borgataBrowse = async (path) => {
    const res = await fetch("/browse.json?path=" + encodeURIComponent(path || ""));
    const data = await res.json();
    current = data.path;
    $("#browser-path").textContent = data.path;
    const list = $("#browser-list");
    list.replaceChildren();
    const add = (label, target, git) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = "#";
      a.textContent = (target === data.parent ? "↩ " : "📁 ") + label + (git ? "  · git" : "");
      a.onclick = (e) => { e.preventDefault(); borgataBrowse(target); };
      li.append(a);
      list.append(li);
    };
    if (data.parent) add("..", data.parent, false);
    data.dirs.forEach((d) => add(d.name, d.path, d.is_git));
    borgataOpen("browser");
  };
  window.borgataPick = () => {
    const input = $("#path");
    if (input) input.value = current;
    borgataClose("browser");
    input?.form?.requestSubmit();
  };

  // --- drag & drop uploads -----------------------------------------------------------
  function wireDropzones() {
    $$(".dropzone").forEach((zone) => {
      if (zone.dataset.wired) return;
      zone.dataset.wired = "1";
      const form = zone.closest("form");
      const input = $("input[type=file]", form);
      ["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => {
        e.preventDefault(); zone.classList.add("over");
      }));
      ["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, () => zone.classList.remove("over")));
      zone.addEventListener("drop", (e) => {
        e.preventDefault();
        input.files = e.dataTransfer.files;
        form.requestSubmit();
      });
      zone.addEventListener("click", () => input.click());
      input.addEventListener("change", () => input.files.length && form.requestSubmit());
    });
  }

  // --- diff colouring ----------------------------------------------------------------
  function colourDiffs() {
    $$("pre.diff:not([data-coloured])").forEach((pre) => {
      pre.dataset.coloured = "1";
      const frag = document.createDocumentFragment();
      pre.textContent.split("\n").forEach((line) => {
        const span = document.createElement("span");
        span.textContent = line + "\n";
        if (line.startsWith("diff --git")) span.className = "file";
        else if (line.startsWith("@@")) span.className = "hunk";
        else if (line.startsWith("+") && !line.startsWith("+++")) span.className = "add";
        else if (line.startsWith("-") && !line.startsWith("---")) span.className = "del";
        frag.append(span);
      });
      pre.replaceChildren(frag);
    });
  }

  // --- command palette (Cmd/Ctrl+K) --------------------------------------------------
  function paletteItems() {
    const items = [
      { label: "Home", hint: "board", href: "/" },
      { label: "Hits", hint: "running and queued", href: "/hits" },
      { label: "Add racket", hint: "enlist a folder", href: "/#add-racket" },
    ];
    $$(".nav-rackets a[data-racket]").forEach((a) => {
      const name = a.dataset.name;
      items.push({ label: name, hint: "racket", href: a.getAttribute("href") });
      items.push({ label: "New task in " + name, hint: "task", href: a.getAttribute("href") + "?new=1#board" });
    });
    return items;
  }
  let sel = 0;
  function renderPalette(q) {
    const list = $("#palette-list");
    const items = paletteItems().filter((i) => i.label.toLowerCase().includes(q.toLowerCase())).slice(0, 12);
    sel = Math.min(sel, Math.max(items.length - 1, 0));
    list.replaceChildren(...items.map((i, n) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = i.href;
      a.className = n === sel ? "sel" : "";
      a.textContent = i.label;
      const hint = document.createElement("span");
      hint.className = "muted small";
      hint.style.marginLeft = "auto";
      hint.textContent = i.hint;
      a.append(hint);
      li.append(a);
      return li;
    }));
  }
  window.borgataPalette = () => {
    const d = $("#palette");
    if (!d) return;
    sel = 0;
    const input = $("input", d);
    input.value = "";
    renderPalette("");
    d.showModal();
    input.focus();
  };
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); borgataPalette(); }
    const d = $("#palette");
    if (!d?.open) return;
    const links = $$("#palette-list a");
    if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(sel + 1, links.length - 1); renderPalette($("input", d).value); }
    if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(sel - 1, 0); renderPalette($("input", d).value); }
    if (e.key === "Enter" && links[sel]) { e.preventDefault(); location.href = links[sel].href; }
  });
  document.addEventListener("input", (e) => {
    if (e.target.closest?.("#palette")) { sel = 0; renderPalette(e.target.value); }
  });

  // --- toast from ?ok=... --------------------------------------------------------------
  function toast() {
    const params = new URLSearchParams(location.search);
    const msg = params.get("ok");
    if (!msg) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = msg;
    document.body.append(el);
    setTimeout(() => el.remove(), 3200);
    params.delete("ok");
    const q = params.toString();
    history.replaceState(null, "", location.pathname + (q ? "?" + q : "") + location.hash);
  }

  function boot() {
    showTab(location.hash.slice(1));
    wireDropzones();
    colourDiffs();
    toast();
    if (new URLSearchParams(location.search).get("new") === "1") borgataOpen("new-task");
  }
  document.addEventListener("DOMContentLoaded", boot);
  document.addEventListener("htmx:afterSwap", () => { wireDropzones(); colourDiffs(); });
})();
