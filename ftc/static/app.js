// Small conveniences only. Every page and form also works without this file.
"use strict";

// Home: fetch the page again every 20 seconds and replace the content, unless someone is using it.
const live = document.querySelector("main[data-live]");
if (live) {
  setInterval(async () => {
    if (document.hidden || live.contains(document.activeElement) || String(getSelection()) || live.querySelector("input[type=search]")?.value) return;
    try {
      const r = await fetch(location.pathname);
      if (r.redirected) return location.reload();          // session ended
      const next = new DOMParser().parseFromString(await r.text(), "text/html").querySelector("main[data-live]");
      if (r.ok && next) live.replaceChildren(...next.childNodes);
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
    const collection = form.elements.collection?.value ?? "";
    const text = asked = input.value.trim();
    if (text.length < 2) return close();
    try {
      const r = await fetch("/suggest?" + new URLSearchParams({ q: text, collection }));
      if (!r.ok || r.redirected) return close();
      const found = await r.json();
      if (asked !== text || collection !== (form.elements.collection?.value ?? "") || document.activeElement !== input) return;       // an older answer, or the person moved on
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
