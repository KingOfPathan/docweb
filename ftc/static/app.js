// Small conveniences only. Every page and form also works without this file.
"use strict";

// Home and a running test: fetch the page again every 20 seconds and replace the content, unless someone is using it.
const live = document.querySelector("main[data-live]");
if (live) {
  setInterval(async () => {
    if (document.hidden || live.contains(document.activeElement) || String(getSelection()) || live.querySelector("input[type=search]")?.value) return;
    try {
      const r = await fetch(location.pathname);
      if (r.redirected) return location.reload();          // session ended
      const next = new DOMParser().parseFromString(await r.text(), "text/html").querySelector("main[data-live]");
      if (r.ok && next) live.replaceChildren(...next.childNodes);
      else if (r.ok) location.reload();                    // the test report is finished, its page does not renew itself
    } catch { /* offline for a moment: keep what is shown */ }
  }, 20000);
}

document.addEventListener("click", async (e) => {
  const b = e.target.closest("button[data-copy]");
  if (!b) return;
  const label = b.dataset.label ??= b.textContent;
  try {
    await navigator.clipboard.writeText(b.dataset.copy);
    b.textContent = "Copied";
  } catch {
    b.textContent = "Select and copy it by hand";
  }
  setTimeout(() => { b.textContent = label; }, 2000);
});

for (const box of document.querySelectorAll("input[data-filter]")) {
  const items = document.getElementById(box.dataset.filter)?.children ?? [];
  box.addEventListener("input", () => {
    const want = box.value.trim().toLowerCase();
    for (const li of items) li.hidden = !li.textContent.toLowerCase().includes(want);
  });
}

// Add a folder: name and options belong to a new collection only.
for (const pick of document.querySelectorAll("select[data-new]")) {
  const part = document.getElementById(pick.dataset.new);
  const show = () => { part.hidden = pick.value !== ""; };
  pick.addEventListener("change", show);
  show();
}

// Document: move inside the text pane only, so the title and the original stay in view.
const sheet = document.querySelector(".sheet");
if (sheet) {
  const links = document.querySelectorAll(".jump a");
  const go = (id) => {
    const part = document.getElementById(id);
    if (!part) return;
    for (const x of sheet.querySelectorAll(".here")) x.classList.remove("here");
    part.classList.add("here");
    for (const a of links) a.toggleAttribute("aria-current", a.hash === "#" + id);
    sheet.scrollTop = part.offsetTop;
  };
  for (const a of links) a.addEventListener("click", (e) => { e.preventDefault(); go(a.hash.slice(1)); });
  const first = sheet.querySelector(".here");
  if (first) go(first.id);
}

// "/" puts the cursor in the search box from anywhere.
document.addEventListener("keydown", (e) => {
  if (e.key !== "/" || e.ctrlKey || e.altKey || e.metaKey || e.target.closest("input, select, textarea")) return;
  e.preventDefault();
  document.querySelector("form[role=search] input")?.focus();
});

// Search boxes: matching file names while typing. Enter without choosing one searches the text as usual.
function suggest(input) {
  const form = input.form, list = document.createElement("ul");
  list.id = "suggestions-" + (suggest.count = (suggest.count ?? 0) + 1);
  list.className = "suggest";
  list.hidden = true;
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Documents with this in the file name");
  (input.closest("label") ?? form).append(list);
  const set = (o) => { for (const k in o) input.setAttribute(k, o[k]); };
  set({ role: "combobox", "aria-autocomplete": "list", "aria-controls": list.id, "aria-expanded": "false" });
  let timer, asked = "", at = -1;
  const close = () => { list.hidden = true; at = -1; set({ "aria-expanded": "false", "aria-activedescendant": "" }); };
  const choose = (n) => {
    at = (n + list.children.length + 1) % (list.children.length + 1);      // one step past the end is the text box itself
    [...list.children].forEach((li, i) => li.setAttribute("aria-selected", i === at));
    set({ "aria-activedescendant": list.children[at]?.id ?? "" });
    list.children[at]?.scrollIntoView({ block: "nearest" });
  };
  const open = (li) => { location.href = "/doc?id=" + li.dataset.id; };
  const ask = async () => {
    const collection = form.elements.collection?.value ?? "", type = form.elements.type?.value ?? "";
    const text = asked = input.value.trim();
    if (text.length < 2) return close();
    try {
      const r = await fetch("/suggest?" + new URLSearchParams({ q: text, collection, type }));
      if (!r.ok || r.redirected) return close();
      const found = await r.json();
      if (asked !== text || collection !== (form.elements.collection?.value ?? "") || type !== (form.elements.type?.value ?? "") || document.activeElement !== input) return;       // an older answer, or the person moved on
      list.replaceChildren(...found.map((d, i) => {
        const li = document.createElement("li"), badge = document.createElement("span"), name = document.createElement("b"),
          place = document.createElement("small"), words = document.createElement("span");
        li.id = list.id + "-" + i;
        li.dataset.id = d.id;
        li.setAttribute("role", "option");
        badge.className = "file " + d.kind;
        badge.setAttribute("aria-hidden", "true");
        badge.textContent = d.type;
        name.textContent = d.name;
        place.textContent = d.place;
        words.append(name, place);
        li.append(badge, words);
        return li;
      }));
      if (!found.length) return close();
      list.hidden = false;
      at = -1;
      set({ "aria-expanded": "true", "aria-activedescendant": "" });
    } catch { close(); }
  };
  const reset = () => { asked = ""; clearTimeout(timer); close(); };
  form.elements.collection?.addEventListener("change", reset);
  form.elements.type?.addEventListener("input", reset);
  input.addEventListener("input", () => { reset(); timer = setTimeout(ask, 160); });
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (e) => {
    if (list.hidden || e.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); choose(at < 0 && e.key === "ArrowUp" ? list.children.length - 1 : at + (e.key === "ArrowDown" ? 1 : -1)); }
    else if (e.key === "Enter" && list.children[at]) { e.preventDefault(); open(list.children[at]); }
    else if (e.key === "Escape") { e.preventDefault(); close(); }
  });
  list.addEventListener("mousedown", (e) => e.preventDefault());            // keep the cursor in the box until the click lands
  list.addEventListener("click", (e) => { e.preventDefault(); const li = e.target.closest("li"); if (li) open(li); });
}
const ready = new WeakSet();
const prepare = (el) => { if (el?.matches?.("input[data-suggest]") && !ready.has(el)) { ready.add(el); suggest(el); } };
document.addEventListener("focusin", (e) => prepare(e.target));             // Home replaces its content, so not once at load
prepare(document.activeElement);

// A pressed button shows that it works, and a second press cannot send the request twice.
document.addEventListener("submit", (e) => {
  const b = e.submitter ?? e.target.querySelector("button:not([type=button])");
  if (b) setTimeout(() => { b.disabled = true; b.setAttribute("aria-busy", "true"); });
});
addEventListener("pageshow", () => {
  for (const b of document.querySelectorAll("button[aria-busy]")) { b.disabled = false; b.removeAttribute("aria-busy"); }
});

for (const b of document.querySelectorAll("button[data-show]")) {
  const box = document.getElementById(b.dataset.show);
  b.hidden = false;
  b.addEventListener("click", () => {
    const hide = box.type === "text";
    box.type = hide ? "password" : "text";
    b.textContent = hide ? "Show password" : "Hide password";
  });
  box.form.addEventListener("submit", () => { box.type = "password"; });
}

// Setup: the time zone of this computer, and folders to click instead of typing.
const zone = document.querySelector("select[data-zone]");
if (zone) {
  const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if ([...zone.options].some((o) => o.value === here)) zone.value = here;
}
const shares = document.getElementById("f-shares");
if (shares) {
  const box = document.createElement("dialog"), crumbs = document.createElement("nav"), list = document.createElement("ul"),
    foot = document.createElement("div"), cancel = document.createElement("button"), use = document.createElement("button");
  let target, at = "/mnt", earlier = false;
  box.className = "folders";
  box.setAttribute("aria-label", "Choose a folder");
  crumbs.className = "crumbs";
  crumbs.setAttribute("aria-label", "Folder path");
  foot.className = "foot";
  cancel.type = use.type = "button";
  cancel.textContent = "Cancel";
  use.className = "primary";
  foot.append(cancel, use);
  box.append(crumbs, list, foot);
  document.body.append(box);
  const button = (text, path) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.addEventListener("click", () => show(path));
    return b;
  };
  const result = () => target.id === "f-state" && !earlier && !/\/docweb$/i.test(at) ? at + "/docweb" : at;      // never straight into a folder in use
  const show = async (path) => {
    let got = { error: "The folders cannot be read. Load this page again and type the code." };
    try {
      const r = await fetch("/setup/folders?" + new URLSearchParams({ at: path }));
      const answer = await r.json();
      if (r.ok || answer.error) got = answer;
    } catch { /* the message above */ }
    if (got.error) {
      list.replaceChildren(Object.assign(document.createElement("li"), { textContent: got.error }));
      use.disabled = true;
      return;
    }
    at = got.at;
    earlier = got.settings;
    const parts = at.split("/").slice(2);
    crumbs.replaceChildren(button("NAS", "/mnt"), ...parts.flatMap((x, i) => [
      Object.assign(document.createElement("i"), { textContent: "/" }), button(x, "/mnt/" + parts.slice(0, i + 1).join("/"))]));
    list.replaceChildren(...got.folders.map((x) => { const li = document.createElement("li"); li.append(button(x, at + "/" + x)); return li; }));
    if (!got.folders.length) list.append(Object.assign(document.createElement("li"), { textContent: "No folders inside this one." }));
    use.disabled = !parts.length;
    use.textContent = parts.length ? "Use " + result() : "Open a pool first";
    list.scrollTop = 0;
  };
  cancel.addEventListener("click", () => box.close());
  use.addEventListener("click", () => {
    target.value = result();
    target.dispatchEvent(new Event("change"));
    box.close();
    target.focus();
  });
  for (const b of document.querySelectorAll("button[data-folder]")) {
    b.hidden = false;
    b.addEventListener("click", async () => {
      target = document.getElementById(b.dataset.folder);
      const typed = target.value.trim();
      list.replaceChildren();
      box.showModal();
      if (typed.startsWith("/mnt/")) await show(typed);
      if (use.disabled || !typed.startsWith("/mnt/")) await show("/mnt");       // nothing typed yet, or not there
    });
  }
  // the folder of an earlier installation: its short page asks for no new administrator
  document.getElementById("f-state")?.addEventListener("change", async (e) => {
    const path = e.target.value.trim();
    try {
      const got = await (await fetch("/setup/folders?" + new URLSearchParams({ at: path }))).json();
      if (got.settings && e.target.value.trim() === path) location.href = "/setup?" + new URLSearchParams({ use: got.at });
    } catch { /* the server looks again when the form is sent */ }
  });
  // the usual places on the same pool, as long as nobody typed something else
  const usual = { "f-state": "/apps/docweb", "f-library": "/TextLibrary" };
  shares.addEventListener("change", () => {
    const pool = shares.value.trim().match(/^\/mnt\/[^/]+/)?.[0];
    for (const id in usual) {
      const el = document.getElementById(id);
      if (pool && el && (!el.value || el.value === el.dataset.usual)) el.value = el.dataset.usual = pool + usual[id];
    }
  });
}

const terminal = document.getElementById("terminal");
if (terminal) {
  const snapshot = document.getElementById("snapshot");
  const connection = document.getElementById("connection");
  const filters = document.getElementById("filters");
  const [pause, errors] = filters.querySelectorAll("button");
  filters.hidden = false;
  function follow() {
    if (pause.getAttribute("aria-pressed") === "false") terminal.scrollTop = terminal.scrollHeight;
  }
  for (const button of [pause, errors]) {
    button.addEventListener("click", () => {
      const pressed = button.getAttribute("aria-pressed") === "false";
      button.setAttribute("aria-pressed", String(pressed));
      if (button === errors) terminal.classList.toggle("errors", pressed);
      follow();
    });
  }
  follow();
  let started = performance.now();
  const tick = setInterval(() => {
    if (document.hidden) return;
    const delta = Math.round((performance.now() - started) / 1000);
    for (const span of snapshot.querySelectorAll("[data-seconds]")) {
      const seconds = Number(span.dataset.seconds) + delta;
      const m = Math.floor(seconds / 60), h = Math.floor(m / 60);        // same rule as duration() in web.py
      span.textContent = [[h, "h"], [m % 60, "min"], [h ? 0 : seconds % 60, "s"]].filter(([n]) => n).map((x) => x.join(" ")).join(" ") || "0 s";
    }
  }, 1000);
  let pending = false;
  const poll = setInterval(async () => {
    if (pending || document.hidden) return;
    pending = true;
    try {
      const response = await fetch("/live?after=" + terminal.dataset.last, {cache: "no-store", signal: AbortSignal.timeout(20000)});
      if (response.redirected || [401, 403].includes(response.status)) {
        clearInterval(poll);
        clearInterval(tick);
        connection.innerHTML = "Updates stopped. <a href='/login'>Sign in again</a>.";
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
      const at = snapshot.contains(document.activeElement) && document.activeElement.getAttribute("href");
      snapshot.innerHTML = data.top;
      started = performance.now();
      if (at) [...snapshot.querySelectorAll("a")].find((a) => a.getAttribute("href") === at)?.focus({preventScroll: true});
      terminal.dataset.last = data.last;
      terminal.insertAdjacentHTML("beforeend", data.log);
      while (terminal.childElementCount > 200) terminal.firstElementChild.remove();
      follow();
      if (connection.textContent) connection.textContent = "";
    } catch {
      if (!connection.textContent) connection.textContent = "Updates interrupted. Retrying.";
    } finally {
      pending = false;
    }
  }, 5000);
}
