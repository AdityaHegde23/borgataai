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
  // --- home: greeting, count-up, typewriter, composer ---------------------------------
  const motion = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  };

  function greet() {
    const h = new Date().getHours();
    const word = h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
    document.querySelectorAll("[data-greet]").forEach((el) => { el.textContent = word; });
  }

  function countUp() {
    if (!motion) return;
    document.querySelectorAll("[data-count]:not([data-counted])").forEach((el) => {
      el.dataset.counted = "1";
      const end = parseInt(el.dataset.count, 10) || 0;
      if (end === 0) return;
      const t0 = performance.now();
      const step = (t) => {
        const p = Math.min(1, (t - t0) / 700);
        el.textContent = String(Math.round(end * (1 - Math.pow(1 - p, 3))));
        if (p < 1) requestAnimationFrame(step);
      };
      requestAnimationFrame(step);
    });
  }

  // Reveal agent text word by word the first time this browser sees it.
  function typewrite() {
    document.querySelectorAll("[data-typewriter]:not([data-typed])").forEach((el) => {
      el.dataset.typed = "1";
      const key = "borgata-seen:" + el.dataset.typewriter;
      if (!motion || store.get(key)) return;
      store.set(key, "1");
      const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
      const nodes = [];
      while (walker.nextNode()) nodes.push(walker.currentNode);
      const texts = nodes.map((n) => n.textContent);
      nodes.forEach((n) => { n.textContent = ""; });
      el.classList.add("tw-caret");
      let i = 0, pos = 0;
      const tick = () => {
        if (i >= nodes.length) { el.classList.remove("tw-caret"); return; }
        const words = texts[i].split(/(\s+)/);
        pos = Math.min(words.length, pos + 3);
        nodes[i].textContent = words.slice(0, pos).join("");
        if (pos >= words.length) { i += 1; pos = 0; }
        setTimeout(tick, 28);
      };
      tick();
    });
  }

  function wireComposer() {
    document.querySelectorAll("[data-composer]:not([data-wired])").forEach((form) => {
      form.dataset.wired = "1";
      const ta = form.querySelector("textarea");
      const grow = () => { ta.style.height = "auto"; ta.style.height = Math.min(160, ta.scrollHeight) + "px"; };
      ta.addEventListener("input", grow);
      ta.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (ta.value.trim()) form.requestSubmit(); }
      });
      form.querySelectorAll("[data-suggest]").forEach((b) => {
        b.addEventListener("click", () => { ta.value = b.dataset.suggest; grow(); form.requestSubmit(); });
      });
      form.addEventListener("htmx:afterRequest", (e) => { if (e.detail.successful) { ta.value = ""; grow(); } });
    });
  }

  // Chat threads open at their latest message once; after that a refresh never moves them
  // unless a message arrived while the reader was already at the bottom.
  function scrollThreads() {
    document.querySelectorAll(".thread:not([data-scrolled])").forEach((t) => {
      t.dataset.scrolled = "1";
      t.scrollTop = t.scrollHeight;
    });
  }

  const atBottom = (el) => el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  const threadState = {};
  document.addEventListener("htmx:beforeSwap", (e) => {
    const old = e.detail.target;
    if (!old || !old.classList || !old.classList.contains("thread") || !old.id) return;
    const sig = (e.detail.serverResponse || "").match(/data-sig="([^"]*)"/);
    if (sig && old.dataset.sig === sig[1]) { e.detail.shouldSwap = false; return; }  // nothing new
    const asked = e.detail.requestConfig && e.detail.requestConfig.verb === "post";  // Don just asked
    threadState[old.id] = { top: old.scrollTop, stick: asked || atBottom(old) };
  });
  document.addEventListener("htmx:afterSettle", () => {
    Object.entries(threadState).forEach(([id, st]) => {
      const t = document.getElementById(id);
      delete threadState[id];
      if (!t) return;
      t.dataset.scrolled = "1";
      if (st.stick) t.scrollTo({ top: t.scrollHeight, behavior: motion ? "smooth" : "auto" });
      else t.scrollTop = st.top;
    });
  });

  // Close top-bar popovers on an outside click or Escape.
  document.addEventListener("click", (e) => {
    document.querySelectorAll("details.pop[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") document.querySelectorAll("details.pop[open]").forEach((d) => { d.open = false; });
  });

  // The ear's phase changes without a ledger row, so the orb is polled. Swap only when
  // the phase or the line changed, or the gold ring restarts every tick.
  function watchAudience() {
    if (watchAudience.started || !document.getElementById("audience")) return;
    watchAudience.started = true;
    const tick = async () => {
      const current = document.getElementById("audience");
      if (!current) return;
      try {
        const res = await fetch("/fragments/audience");
        if (!res.ok) return;
        const doc = new DOMParser().parseFromString(await res.text(), "text/html");
        const next = doc.getElementById("audience");
        if (!next) return;
        if (current.dataset.phase === next.dataset.phase && current.dataset.line === next.dataset.line && current.dataset.brain === next.dataset.brain) return;
        const phase = next.dataset.phase || "";
        document.querySelectorAll(".ask, .ear-live").forEach((el) => { el.dataset.ear = phase; });
        current.replaceWith(next);
      } catch (_) {}
    };
    setInterval(() => { if (document.visibilityState === "visible") tick(); }, 350);
  }

  function home() { greet(); countUp(); typewrite(); wireComposer(); scrollThreads(); watchAudience(); }

  document.addEventListener("DOMContentLoaded", () => { boot(); home(); });
  document.addEventListener("htmx:afterSwap", (e) => {
    wireDropzones(); colourDiffs(); home();
    if (e.detail.target && e.detail.target.id === "job-body") borgataOpen("job-dialog");  // task pop-up
  });
})();
