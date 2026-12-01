/* Health tracker UI. Plain JavaScript, no build step.
 * Views are rendered from the module definitions served by /api/config.
 * Every user-facing text comes from i18n/es.json through t().
 */
(function () {
  "use strict";

  const state = {
    texts: {},
    config: null,
    modules: [],        // enabled modules, ordered
    allModules: [],     // every module, including disabled ones
    byId: {},
    renderToken: 0,     // guards against late responses from a previous view
  };

  // ------------------------------------------------------------------ utils

  function t(key, params) {
    let text = state.texts[key] || key;
    if (params) {
      for (const [k, v] of Object.entries(params)) text = text.split("{" + k + "}").join(v);
    }
    return text;
  }

  /** Create an element. attrs: class, text, html-free; on<event> handlers; others set as attributes. */
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (key in node && typeof value !== "string") node[key] = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  /** Replace a node's children; accepts nested arrays and skips null/false. */
  function mount(node, ...children) {
    node.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  }

  class ApiError extends Error {
    constructor(status, data) {
      super((data && data.error) || "http_" + status);
      this.status = status;
      this.data = data || {};
    }
  }

  async function api(method, path, body) {
    let response;
    try {
      response = await fetch(path, {
        method,
        headers: body ? { "Content-Type": "application/json" } : {},
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      throw new ApiError(0, { error: "network" });
    }
    let data = null;
    try { data = await response.json(); } catch (err) { data = null; }
    if (!response.ok) throw new ApiError(response.status, data);
    return data;
  }

  function errorText(err) {
    if (err instanceof ApiError) {
      if (err.status === 0) return t("errors.network");
      const key = "errors." + err.message;
      if (state.texts[key]) return state.texts[key];
    }
    console.error(err);
    return t("errors.generic");
  }

  const pad = (n) => String(n).padStart(2, "0");
  const dateStr = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const dateTimeStr = (d) => `${dateStr(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const todayStr = () => dateStr(new Date());

  function parseTs(ts) {
    // "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM", always local time.
    const [d, time] = ts.split("T");
    const [y, m, day] = d.split("-").map(Number);
    const [h, min] = (time || "00:00").split(":").map(Number);
    return new Date(y, m - 1, day, h, min);
  }

  function dayHeading(day) {
    const today = todayStr();
    const yesterday = dateStr(new Date(Date.now() - 864e5));
    if (day === today) return t("day.today");
    if (day === yesterday) return t("day.yesterday");
    const d = parseTs(day);
    const opts = { weekday: "long", day: "numeric", month: "long" };
    if (d.getFullYear() !== new Date().getFullYear()) opts.year = "numeric";
    const text = d.toLocaleDateString("es-ES", opts);
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  const formatNumber = (n, decimals) =>
    n === null || n === undefined ? "–" :
    Number(n).toLocaleString("es-ES", { maximumFractionDigits: decimals === undefined ? 2 : decimals });

  const formatPct = (n) => (n === null || n === undefined ? "–" : formatNumber(n, 0) + " %");

  function signed(n, decimals, suffix) {
    if (n === null || n === undefined) return "";
    const text = formatNumber(Math.abs(n), decimals) + (suffix || "");
    return n > 0 ? "+" + text : n < 0 ? "−" + text : "±" + text;
  }

  function shortLabel(field) {
    return field.label.replace(/\s*\(.*\)\s*$/, "");
  }

  function formatValue(field, value) {
    switch (field.type) {
      case "number":
      case "computed":
        return `${field.label}: ${formatNumber(value)}${field.unit ? " " + field.unit : ""}`;
      case "scale": {
        const label = field.labels ? field.labels[value - field.min] : null;
        return `${shortLabel(field)} ${value}${label ? " (" + label + ")" : ""}`;
      }
      case "multiselect": return value.join(", ");
      case "boolean": return value ? field.label : null;
      case "longtext": return value.length > 120 ? value.slice(0, 117) + "…" : value;
      case "datetime": return `${field.label}: ${value.replace("T", " ")}`;
      default: return String(value);
    }
  }

  function summarize(module, data) {
    const parts = [];
    for (const field of module.fields) {
      const value = data[field.id];
      if (value === undefined || value === null || value === "" || (Array.isArray(value) && !value.length)) continue;
      // Skip values that only repeat a default, so summaries stay short.
      if (field.type === "scale" && !field.required && value === field.min) continue;
      if (field.type === "select" && field.default !== undefined && value === field.default) continue;
      const text = formatValue(field, value);
      if (text) parts.push(text);
    }
    if (data.note) parts.push("📝 " + (data.note.length > 60 ? data.note.slice(0, 57) + "…" : data.note));
    return parts.join(" · ");
  }

  // ------------------------------------------------------------------ toast

  let toastTimer = null;
  function toast(message, action) {
    const box = document.getElementById("toast");
    box.replaceChildren(el("span", { text: message }));
    if (action) {
      box.append(el("button", {
        type: "button",
        text: action.label,
        onclick: async () => {
          hideToast();
          try { await action.run(); } catch (err) { toast(errorText(err)); }
        },
      }));
    }
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, action ? 6000 : 2500);
  }
  function hideToast() { document.getElementById("toast").hidden = true; }

  // ------------------------------------------------------------------ router

  function navigate(hash, replace) {
    if (replace) { location.replace(hash); } else { location.hash = hash; }
  }

  function currentRoute() {
    const raw = location.hash.replace(/^#/, "") || "/";
    const [path, query] = raw.split("?");
    const params = new URLSearchParams(query || "");
    const parts = path.split("/").filter(Boolean);
    return { parts, params };
  }

  async function render() {
    const token = ++state.renderToken;
    const { parts, params } = currentRoute();
    const view = document.getElementById("view");
    const isCurrent = () => token === state.renderToken;
    let routeName = "home";
    let task;
    if (parts[0] === "new" && parts[1]) { routeName = "home"; task = () => renderForm(view, { moduleId: parts[1], params }, isCurrent); }
    else if (parts[0] === "edit" && parts[1]) { routeName = "home"; task = () => renderForm(view, { entryId: Number(parts[1]) }, isCurrent); }
    else if (parts[0] === "history") { routeName = "history"; task = () => renderHistory(view, params, isCurrent); }
    else if (parts[0] === "analysis") { routeName = "analysis"; task = () => renderAnalysis(view, isCurrent); }
    else if (parts[0] === "settings") { routeName = "settings"; task = () => renderSettings(view, isCurrent); }
    else { task = () => renderHome(view, isCurrent); }

    document.querySelectorAll(".tabbar a").forEach((a) =>
      a.classList.toggle("active", a.dataset.route === routeName));
    try {
      await task();
    } catch (err) {
      if (isCurrent()) mount(view, el("p", { class: "error-box", text: errorText(err) }));
    }
    if (isCurrent()) window.scrollTo(0, 0);
  }

  // ------------------------------------------------------------------ home

  async function renderHome(view, isCurrent) {
    const today = todayStr();
    const { entries } = await api("GET", `/api/entries?from=${today}&to=${today}&limit=500`);
    if (!isCurrent()) return;

    const dailyDone = {};
    for (const e of entries) if (state.byId[e.module] && state.byId[e.module].frequency === "daily") dailyDone[e.module] = e.id;

    const grid = el("div", { class: "module-grid" }, state.modules.map((m) => {
      const done = dailyDone[m.id];
      const href = done ? `#/edit/${done}` : `#/new/${m.id}`;
      return el("a", { class: "module-button" + (done ? " done" : ""), href },
        el("span", { class: "module-icon", "aria-hidden": "true", text: m.icon }),
        el("span", { class: "module-label", text: m.label }),
        done ? el("span", { class: "badge", text: "✓ " + t("home.done") }) : null);
    }));

    const list = entryList(entries.filter((e) => state.byId[e.module]).sort(byTsAsc));
    mount(view,
      grid,
      el("h2", { text: t("home.today") }),
      entries.length ? list : el("p", { class: "muted", text: t("home.empty") }),
    );
  }

  const byTsAsc = (a, b) => (a.ts < b.ts ? -1 : a.ts > b.ts ? 1 : a.id - b.id);

  function entryList(entries) {
    return el("ul", { class: "entry-list" }, entries.map((e) => {
      const module = state.byId[e.module];
      const time = e.ts.includes("T") ? e.ts.slice(11, 16) : t("home.daily");
      return el("li", {},
        el("a", { href: `#/edit/${e.id}` },
          el("span", { class: "entry-time", text: time }),
          el("span", { class: "entry-icon", "aria-hidden": "true", text: module ? module.icon : "•" }),
          el("span", { class: "entry-summary", text: module ? summarize(module, e.data) : e.module })));
    }));
  }

  // ------------------------------------------------------------------ form

  function defaultForHour(field, ts) {
    if (!field.default_by_hour || !ts || !ts.includes("T")) return field.default;
    const hour = parseTs(ts).getHours();
    let value = field.default;
    for (const [from, option] of field.default_by_hour) if (hour >= from) value = option;
    return value;
  }

  function initialValues(module, ts) {
    const values = {};
    for (const field of module.fields) {
      const value = field.default_by_hour ? defaultForHour(field, ts) : field.default;
      if (value !== undefined) values[field.id] = Array.isArray(value) ? value.slice() : value;
    }
    return values;
  }

  async function renderForm(view, { moduleId, entryId, params }, isCurrent) {
    let entry = null;
    let module;
    if (entryId) {
      entry = await api("GET", `/api/entries/${entryId}`);
      module = state.byId[entry.module] || state.allModules.find((m) => m.id === entry.module);
    } else {
      module = state.byId[moduleId];
    }
    if (!module) throw new ApiError(404, { error: "unknown_module" });
    const daily = module.frequency === "daily";

    // A daily module only has one entry per day: open it if it already exists.
    if (!entry && daily) {
      const day = (params && params.get("date")) || todayStr();
      const found = await api("GET", `/api/entries?module=${module.id}&from=${day}&to=${day}&limit=1`);
      if (!isCurrent()) return;
      if (found.entries.length) { navigate(`#/edit/${found.entries[0].id}`, true); return; }
    }
    if (!isCurrent()) return;

    const form = {
      module,
      entry,
      ts: entry ? entry.ts : (daily ? ((params && params.get("date")) || todayStr()) : dateTimeStr(new Date())),
      values: entry ? JSON.parse(JSON.stringify(entry.data)) : {},
      note: entry ? entry.data.note || "" : "",
      touched: new Set(entry ? Object.keys(entry.data) : []),
      errors: {},
      inputs: {},
    };
    delete form.values.note;
    if (!entry) Object.assign(form.values, initialValues(module, form.ts));

    // Latest entry of this module, used as the starting point of number steppers.
    form.last = {};
    if (module.fields.some((f) => f.type === "number")) {
      const latest = await api("GET", `/api/entries?module=${module.id}&limit=1`);
      if (!isCurrent()) return;
      if (latest.entries.length) form.last = latest.entries[0].data;
    }

    const fieldsBox = el("div", { class: "fields" });
    const errorBox = el("p", { class: "error-box", hidden: true });

    const rerenderFields = () => {
      fieldsBox.replaceChildren(...module.fields
        .filter((f) => f.type !== "computed" || entry)
        .map((f) => renderField(form, f, rerenderFields)));
    };

    const onTsChange = async (ts) => {
      form.ts = ts;
      // Keep time-based defaults (like the meal) in sync until the user picks one.
      for (const field of module.fields) {
        if (field.default_by_hour && !form.touched.has(field.id)) form.values[field.id] = defaultForHour(field, ts);
      }
      rerenderFields();
      if (daily && ts) {
        const found = await api("GET", `/api/entries?module=${module.id}&from=${ts}&to=${ts}&limit=1`);
        const other = found.entries.find((e) => !entry || e.id !== entry.id);
        if (other) { toast(t("form.daily_exists")); navigate(`#/edit/${other.id}`); }
      }
    };

    const children = [
      el("div", { class: "form-header" },
        el("span", { class: "form-icon", "aria-hidden": "true", text: module.icon }),
        el("div", {},
          el("h1", { text: module.label }),
          el("p", { class: "muted", text: entry ? t("form.edit") : t("form.new") }))),
    ];

    if (!entry && (module.favorites || module.fields.some((f) => f.type === "text" && f.autocomplete))) {
      children.push(await quickPicks(form, rerenderFields));
      if (!isCurrent()) return;
    }

    children.push(renderWhen(form, daily, onTsChange));
    children.push(fieldsBox);
    if (module.note) children.push(renderNote(form));
    children.push(errorBox);
    children.push(renderActions(form, errorBox, rerenderFields));
    rerenderFields();
    mount(view, el("form", { class: "entry-form", novalidate: true, onsubmit: (e) => e.preventDefault() }, children));
  }

  async function quickPicks(form, rerender) {
    const { module } = form;
    const textField = module.fields.find((f) => f.type === "text" && f.autocomplete);
    const [favorites, recents] = await Promise.all([
      module.favorites ? api("GET", `/api/favorites?module=${module.id}`) : [],
      textField ? api("GET", `/api/recent?module=${module.id}&field=${textField.id}&limit=8`) : [],
    ]);
    if (!favorites.length && !recents.length) return el("div");

    const apply = (data) => {
      for (const field of module.fields) {
        if (field.type === "computed") continue;
        if (data[field.id] !== undefined) {
          form.values[field.id] = JSON.parse(JSON.stringify(data[field.id]));
          form.touched.add(field.id);
        }
      }
      rerender();
    };
    const chips = [
      ...favorites.map((f) => el("button", {
        type: "button", class: "chip favorite", text: "★ " + f.name,
        onclick: () => { apply(f.data); api("POST", `/api/favorites/${f.id}/use`).catch(() => {}); },
      })),
      ...recents.map((r) => el("button", {
        type: "button", class: "chip", text: r.value, onclick: () => apply(r.data),
      })),
    ];
    return el("section", { class: "quick" }, el("h2", { text: t("form.quick") }), el("div", { class: "chips" }, chips));
  }

  function renderWhen(form, daily, onChange) {
    const input = el("input", {
      type: daily ? "date" : "datetime-local",
      value: form.ts,
      required: true,
      onchange: (e) => onChange(e.target.value),
    });
    const set = (value) => { input.value = value; onChange(value); };
    const shift = (minutes) => {
      const base = input.value ? parseTs(input.value) : new Date();
      set(dateTimeStr(new Date(base.getTime() - minutes * 60000)));
    };
    const shortcuts = daily
      ? [
          [t("form.today"), () => set(todayStr())],
          [t("form.yesterday"), () => set(dateStr(new Date(Date.now() - 864e5)))],
        ]
      : [
          [t("form.now"), () => set(dateTimeStr(new Date()))],
          [t("form.minus15"), () => shift(15)],
          [t("form.minus60"), () => shift(60)],
          [t("form.yesterday"), () => shift(24 * 60)],
        ];
    return el("div", { class: "field" },
      el("label", { class: "field-label", text: daily ? t("form.day") : t("form.when") }),
      input,
      el("div", { class: "chips small" }, shortcuts.map(([label, fn]) =>
        el("button", { type: "button", class: "chip", text: label, onclick: fn }))));
  }

  function fieldShell(form, field, control) {
    const error = form.errors[field.id];
    return el("div", { class: "field" + (error ? " has-error" : ""), "data-field": field.id },
      el("div", { class: "field-label" },
        field.label,
        field.unit ? el("span", { class: "muted", text: ` (${field.unit})` }) : null,
        !field.required && field.type !== "computed" && field.type !== "boolean"
          ? el("span", { class: "optional", text: t("form.optional") }) : null),
      control,
      error ? el("p", { class: "field-error", text: t("errors." + error) }) : null);
  }

  function setValue(form, field, value) {
    form.touched.add(field.id);
    if (value === undefined || value === null || value === "" || (Array.isArray(value) && !value.length)) {
      delete form.values[field.id];
    } else {
      form.values[field.id] = value;
    }
    delete form.errors[field.id];
  }

  function renderField(form, field, rerender) {
    const value = form.values[field.id];
    switch (field.type) {
      case "text": {
        const listId = `list-${field.id}`;
        const input = el("input", {
          type: "text", value: value || "", autocomplete: "off",
          list: field.autocomplete ? listId : undefined,
          oninput: (e) => setValue(form, field, e.target.value),
        });
        const children = [input];
        if (field.autocomplete) {
          const datalist = el("datalist", { id: listId });
          api("GET", `/api/values?module=${form.module.id}&field=${field.id}`)
            .then((values) => datalist.replaceChildren(...values.map((v) => el("option", { value: v }))))
            .catch(() => {});
          children.push(datalist);
        }
        return fieldShell(form, field, el("div", {}, children));
      }
      case "longtext":
        return fieldShell(form, field, el("textarea", {
          rows: 6, text: value || "", oninput: (e) => setValue(form, field, e.target.value),
        }));
      case "number": {
        const step = field.step || 1;
        const decimals = String(step).includes(".") ? String(step).split(".")[1].length : 0;
        const input = el("input", {
          type: "number", inputmode: "decimal", step: String(step),
          min: field.min !== undefined ? String(field.min) : undefined,
          max: field.max !== undefined ? String(field.max) : undefined,
          value: value !== undefined ? String(value) : "",
          oninput: (e) => setValue(form, field, e.target.value === "" ? undefined : Number(e.target.value)),
        });
        const bump = (dir) => {
          // From an empty box, start at the last recorded value rather than at the minimum.
          const last = form.last[field.id];
          const start = typeof last === "number" ? last : field.default !== undefined ? field.default : field.min || 0;
          const current = input.value === "" ? start : Number(input.value);
          let next = Number((current + (input.value === "" ? 0 : dir * step)).toFixed(decimals));
          if (field.min !== undefined) next = Math.max(field.min, next);
          if (field.max !== undefined) next = Math.min(field.max, next);
          input.value = String(next);
          setValue(form, field, next);
        };
        return fieldShell(form, field, el("div", { class: "stepper" },
          el("button", { type: "button", class: "step-btn", text: "−", "aria-label": "−", onclick: () => bump(-1) }),
          input,
          el("button", { type: "button", class: "step-btn", text: "+", "aria-label": "+", onclick: () => bump(1) })));
      }
      case "scale": {
        const count = field.max - field.min + 1;
        const vertical = field.labels && count > 4;
        const buttons = [];
        for (let v = field.min; v <= field.max; v++) {
          const label = field.labels ? field.labels[v - field.min] : null;
          buttons.push(el("button", {
            type: "button",
            class: "scale-btn" + (value === v ? " selected" : ""),
            "aria-pressed": value === v ? "true" : "false",
            onclick: () => { setValue(form, field, value === v && !field.required ? undefined : v); rerender(); },
          },
          el("span", { class: "scale-num", text: String(v) }),
          label ? el("span", { class: "scale-label", text: label }) : null));
        }
        return fieldShell(form, field, el("div", { class: "scale " + (vertical ? "vertical" : "horizontal") }, buttons));
      }
      case "select":
        return fieldShell(form, field, el("div", { class: "chips" }, field.options.map((option) =>
          el("button", {
            type: "button", class: "chip" + (value === option ? " selected" : ""), text: option,
            "aria-pressed": value === option ? "true" : "false",
            onclick: () => { setValue(form, field, value === option && !field.required ? undefined : option); rerender(); },
          }))));
      case "multiselect": {
        const selected = Array.isArray(value) ? value : [];
        // Keep values that are no longer offered (e.g. hidden options) visible on old entries.
        const options = field.options.concat(selected.filter((v) => !field.options.includes(v)));
        const chips = options.map((option) => {
          const on = selected.includes(option);
          return el("button", {
            type: "button", class: "chip" + (on ? " selected" : ""), text: option,
            "aria-pressed": on ? "true" : "false",
            onclick: () => {
              setValue(form, field, on ? selected.filter((v) => v !== option) : selected.concat(option));
              rerender();
            },
          });
        });
        if (field.editable) chips.push(addOptionChip(form, field, rerender));
        return fieldShell(form, field, el("div", { class: "chips" }, chips));
      }
      case "boolean":
        return fieldShell(form, field, el("div", { class: "chips" },
          [[true, t("form.yes")], [false, t("form.no")]].map(([v, label]) => el("button", {
            type: "button", class: "chip" + (value === v ? " selected" : ""), text: label,
            onclick: () => { setValue(form, field, value === v ? undefined : v); rerender(); },
          }))));
      case "datetime":
        return fieldShell(form, field, el("input", {
          type: "datetime-local", value: value || "",
          onchange: (e) => setValue(form, field, e.target.value),
        }));
      case "computed":
        return fieldShell(form, field, el("p", {
          class: "computed",
          text: value !== undefined ? formatNumber(value) + (field.unit ? " " + field.unit : "") : t("form.computed_hint"),
        }));
      default:
        return el("div");
    }
  }

  function addOptionChip(form, field, rerender) {
    const wrapper = el("span", { class: "add-option" });
    const showButton = () => wrapper.replaceChildren(el("button", {
      type: "button", class: "chip add", text: t("form.add_option"), onclick: showInput,
    }));
    const showInput = () => {
      const input = el("input", { type: "text", placeholder: t("settings.new_option"), maxlength: "60" });
      const save = async () => {
        const text = input.value.trim();
        if (!text) { showButton(); return; }
        try {
          const option = await api("POST", "/api/options", { module: form.module.id, field: field.id, value: text });
          if (!field.options.includes(option.value)) field.options.push(option.value);
          const selected = Array.isArray(form.values[field.id]) ? form.values[field.id] : [];
          if (!selected.includes(option.value)) setValue(form, field, selected.concat(option.value));
          rerender();
        } catch (err) { toast(errorText(err)); }
      };
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); save(); }
        if (e.key === "Escape") showButton();
      });
      wrapper.replaceChildren(input,
        el("button", { type: "button", class: "chip selected", text: t("form.add"), onclick: save }));
      input.focus();
    };
    showButton();
    return wrapper;
  }

  function renderNote(form) {
    const box = el("div", { class: "field" });
    const showArea = () => box.replaceChildren(
      el("label", { class: "field-label", text: t("form.note") }),
      el("textarea", { rows: 3, text: form.note, oninput: (e) => { form.note = e.target.value; } }));
    if (form.note) showArea();
    else box.append(el("button", { type: "button", class: "link-btn", text: t("form.add_note"), onclick: showArea }));
    return box;
  }

  function payloadOf(form) {
    return { module: form.module.id, ts: form.ts, data: form.values, note: form.note };
  }

  function clientErrors(form) {
    const errors = {};
    for (const field of form.module.fields) {
      const v = form.values[field.id];
      if (field.required && (v === undefined || v === "" || (Array.isArray(v) && !v.length))) errors[field.id] = "required";
    }
    if (!form.ts) errors.ts = "required";
    return errors;
  }

  function showErrors(form, errors, errorBox, rerender) {
    form.errors = errors;
    rerender();
    if (errors.ts) {
      errorBox.textContent = `${t("form.when")}: ${t("errors." + errors.ts)}`;
      errorBox.hidden = false;
    }
    const first = document.querySelector(".field.has-error");
    if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  function renderActions(form, errorBox, rerender) {
    const { module, entry } = form;
    const saveBtn = el("button", { type: "submit", class: "btn primary", text: t("form.save") });

    saveBtn.addEventListener("click", async () => {
      errorBox.hidden = true;
      const errors = clientErrors(form);
      if (Object.keys(errors).length) { showErrors(form, errors, errorBox, rerender); return; }
      saveBtn.disabled = true;
      saveBtn.textContent = t("form.saving");
      try {
        if (entry) {
          const before = { ts: entry.ts, data: Object.assign({}, entry.data), note: entry.data.note || "" };
          delete before.data.note;
          await api("PUT", `/api/entries/${entry.id}`, payloadOf(form));
          navigate("#/");
          toast(t("toast.updated"), {
            label: t("toast.undo"),
            run: async () => { await api("PUT", `/api/entries/${entry.id}`, before); toast(t("toast.undone")); render(); },
          });
        } else {
          const created = await api("POST", "/api/entries", payloadOf(form));
          navigate("#/");
          toast(t("toast.saved"), {
            label: t("toast.undo"),
            run: async () => { await api("DELETE", `/api/entries/${created.id}`); toast(t("toast.undone")); render(); },
          });
        }
      } catch (err) {
        saveBtn.disabled = false;
        saveBtn.textContent = t("form.save");
        if (err instanceof ApiError && err.data && err.data.fields) { showErrors(form, err.data.fields, errorBox, rerender); return; }
        if (err instanceof ApiError && err.status === 409 && err.data.id) {
          toast(t("form.daily_exists")); navigate(`#/edit/${err.data.id}`); return;
        }
        errorBox.textContent = errorText(err);
        errorBox.hidden = false;
      }
    });

    const extra = [];
    if (module.favorites) {
      const favBox = el("div", { class: "favorite-box" });
      const showFavButton = () => favBox.replaceChildren(el("button", {
        type: "button", class: "btn secondary", text: t("form.save_favorite"), onclick: showFavInput,
      }));
      const showFavInput = () => {
        const textField = module.fields.find((f) => f.type === "text");
        const input = el("input", {
          type: "text", maxlength: "80", placeholder: t("form.favorite_name"),
          value: textField && form.values[textField.id] ? form.values[textField.id] : "",
        });
        const save = async () => {
          if (!input.value.trim()) return;
          try {
            await api("POST", "/api/favorites", { module: module.id, name: input.value.trim(), data: form.values });
            toast(t("form.favorite_saved"));
            showFavButton();
          } catch (err) { toast(errorText(err)); }
        };
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); save(); } });
        favBox.replaceChildren(input,
          el("div", { class: "row" },
            el("button", { type: "button", class: "btn secondary", text: t("form.cancel"), onclick: showFavButton }),
            el("button", { type: "button", class: "btn primary", text: t("form.add"), onclick: save })));
        input.focus();
      };
      showFavButton();
      extra.push(favBox);
    }
    if (entry) {
      let armed = false;
      const delBtn = el("button", { type: "button", class: "btn danger", text: t("form.delete") });
      delBtn.addEventListener("click", async () => {
        if (!armed) {
          armed = true;
          delBtn.textContent = t("form.confirm_delete");
          setTimeout(() => { armed = false; delBtn.textContent = t("form.delete"); }, 4000);
          return;
        }
        try {
          const removed = await api("DELETE", `/api/entries/${entry.id}`);
          navigate("#/");
          toast(t("toast.deleted"), {
            label: t("toast.undo"),
            run: async () => {
              const data = Object.assign({}, removed.data);
              const note = data.note || "";
              delete data.note;
              await api("POST", "/api/entries", { module: removed.module, ts: removed.ts, data, note });
              toast(t("toast.undone"));
              render();
            },
          });
        } catch (err) { toast(errorText(err)); }
      });
      extra.push(delBtn);
    }
    return el("div", { class: "actions" }, el("div", { class: "sticky-save" }, saveBtn), extra);
  }

  // ------------------------------------------------------------------ history

  async function renderHistory(view, params, isCurrent) {
    const filters = {
      module: params.get("module") || "",
      from: params.get("from") || "",
      to: params.get("to") || "",
    };
    const apply = () => {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(filters)) if (v) q.set(k, v);
      navigate("#/history" + (q.toString() ? "?" + q : ""), true);
    };
    const moduleSelect = el("select", { onchange: (e) => { filters.module = e.target.value; apply(); } },
      el("option", { value: "", text: t("history.all") }),
      state.allModules.map((m) => el("option", { value: m.id, text: `${m.icon} ${m.label}`, selected: m.id === filters.module })));
    const dateInput = (key, label) => el("label", { class: "inline-field" },
      el("span", { text: label }),
      el("input", { type: "date", value: filters[key], onchange: (e) => { filters[key] = e.target.value; apply(); } }));

    const listBox = el("div");
    const moreBtn = el("button", { type: "button", class: "btn secondary wide", text: t("history.more"), hidden: true });
    let offset = 0;
    let lastDay = null;
    let currentList = null;

    const load = async () => {
      const q = new URLSearchParams({ limit: "100", offset: String(offset) });
      if (filters.module) q.set("module", filters.module);
      if (filters.from) q.set("from", filters.from);
      if (filters.to) q.set("to", filters.to);
      const { entries, has_more } = await api("GET", "/api/entries?" + q);
      if (!isCurrent()) return;
      if (!entries.length && offset === 0) listBox.append(el("p", { class: "muted", text: t("history.empty") }));
      for (const entry of entries) {
        const day = entry.ts.slice(0, 10);
        if (day !== lastDay) {
          lastDay = day;
          listBox.append(el("h2", { class: "day-heading", text: dayHeading(day) }));
          currentList = entryList([]);
          listBox.append(currentList);
        }
        currentList.append(entryList([entry]).firstChild);
      }
      offset += entries.length;
      moreBtn.hidden = !has_more;
    };
    moreBtn.addEventListener("click", () => load().catch((err) => toast(errorText(err))));

    mount(view,
      el("h1", { text: t("history.title") }),
      el("div", { class: "filters" }, moduleSelect, dateInput("from", t("history.from")), dateInput("to", t("history.to"))),
      listBox,
      moreBtn);
    await load();
  }

  // ------------------------------------------------------------------ analysis

  let chartJsPromise = null;
  function loadChartJs() {
    if (window.Chart) return Promise.resolve();
    if (!chartJsPromise) {
      chartJsPromise = new Promise((resolve, reject) => {
        const script = el("script", { src: `/static/vendor/chart.umd.min.js?v=${window.APP_VERSION}` });
        script.onload = resolve;
        script.onerror = () => { chartJsPromise = null; reject(new Error("chart_js")); };
        document.head.append(script);
      });
    }
    return chartJsPromise;
  }

  const analysisState = { period: 30, window: "12-48", charts: [] };

  async function renderAnalysis(view, isCurrent) {
    analysisState.charts.forEach((c) => c.destroy());
    analysisState.charts = [];

    const periodChips = el("div", { class: "chips" }, [[30, t("analysis.days30")], [90, t("analysis.days90")], [0, t("analysis.all")]]
      .map(([value, label]) => el("button", {
        type: "button", class: "chip" + (analysisState.period === value ? " selected" : ""), text: label,
        onclick: () => { analysisState.period = value; render(); },
      })));
    const evolutionBox = el("section", { class: "card" }, el("h2", { text: t("analysis.evolution") }));
    const bowelBox = el("section", { class: "card" });
    const symptomsBox = el("section", { class: "card" });
    mount(view,
      el("h1", { text: t("analysis.title") }),
      periodChips,
      evolutionBox, bowelBox, symptomsBox,
      el("p", { class: "muted small", text: t("analysis.disclaimer") }));

    const period = analysisState.period;
    const [evolution, foodBowel, foodSymptoms] = await Promise.all([
      api("GET", `/api/analysis/evolution?period=${period}`),
      api("GET", `/api/analysis/food-bowel?period=${period}&window=${analysisState.window}`).catch((e) => e),
      api("GET", `/api/analysis/food-symptoms?period=${period}`).catch((e) => e),
      loadChartJs().catch(() => null),
    ]);
    if (!isCurrent()) return;

    renderEvolution(evolutionBox, evolution);
    renderFoodBowel(bowelBox, foodBowel);
    renderFoodSymptoms(symptomsBox, foodSymptoms);
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function renderEvolution(box, evolution) {
    const charts = evolution.charts.filter((c) => c.has_data);
    if (!charts.length || !window.Chart) {
      box.append(el("p", { class: "muted", text: t("analysis.no_charts") }));
      return;
    }
    const labels = evolution.days.map((d) => {
      const date = parseTs(d);
      return date.toLocaleDateString("es-ES", { day: "numeric", month: "short" });
    });
    const accent = cssVar("--accent");
    const muted = cssVar("--muted");
    const grid = cssVar("--line");
    for (const chart of charts) {
      const canvas = el("canvas", { height: "180" });
      box.append(el("div", { class: "chart-block" },
        el("h3", { text: `${chart.icon} ${chart.label}${chart.unit ? " (" + chart.unit + ")" : ""}` }),
        el("div", { class: "chart-wrap" }, canvas)));
      const datasets = [{
        label: chart.label,
        data: chart.values,
        borderColor: accent,
        backgroundColor: chart.type === "bar" ? accent + "99" : accent,
        pointRadius: chart.type === "line" ? 2.5 : 0,
        spanGaps: true,
        borderWidth: 2,
        type: chart.type,
      }];
      if (chart.moving_average) {
        datasets.push({
          label: t("analysis.moving_average", { n: chart.moving_average_days }),
          data: chart.moving_average,
          borderColor: muted,
          borderDash: [5, 4],
          pointRadius: 0,
          borderWidth: 2,
          spanGaps: true,
          type: "line",
        });
      }
      analysisState.charts.push(new window.Chart(canvas, {
        type: chart.type,
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: {
            legend: { display: datasets.length > 1, labels: { color: muted, boxWidth: 12 } },
            tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${formatNumber(ctx.parsed.y)}` } },
          },
          scales: {
            x: { ticks: { color: muted, maxTicksLimit: 6, maxRotation: 0 }, grid: { display: false } },
            y: { ticks: { color: muted, callback: (v) => formatNumber(v) }, grid: { color: grid },
                 beginAtZero: chart.type === "bar" },
          },
        },
      }));
    }
  }

  function diffCell(value, decimals, suffix, threshold) {
    // Only differences big enough to matter are shown; small ones are noise.
    if (value === null || value === undefined || Math.abs(value) < threshold) return null;
    return el("span", { class: "diff " + (value > 0 ? "up" : "down"), text: signed(value, decimals, suffix) });
  }

  function analysisTable(headers, rows) {
    return el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, headers.map((h) => el("th", { text: h })))),
      el("tbody", {}, rows)));
  }

  function renderFoodBowel(box, result) {
    box.replaceChildren(el("h2", { text: t("analysis.food_bowel") }),
      el("p", { class: "muted small", text: t("analysis.food_bowel_intro") }));
    if (result instanceof Error) {
      box.append(el("p", { class: "muted", text: result.message === "analysis_unavailable" ? t("analysis.unavailable") : errorText(result) }));
      return;
    }
    box.append(el("div", { class: "inline-field" },
      el("span", { class: "small muted", text: t("analysis.window") }),
      el("div", { class: "chips small" }, Object.keys({ "6-24": 1, "12-48": 1, "24-72": 1 }).map((w) => el("button", {
        type: "button", class: "chip" + (analysisState.window === w ? " selected" : ""), text: w.replace("-", "–") + " h",
        onclick: async () => {
          analysisState.window = w;
          try {
            renderFoodBowel(box, await api("GET", `/api/analysis/food-bowel?period=${analysisState.period}&window=${w}`));
          } catch (err) { toast(errorText(err)); }
        },
      })))));
    const b = result.baseline;
    if (!result.rows.length || !b.count) {
      box.append(el("p", { class: "muted", text: t("analysis.no_data") }));
      return;
    }
    box.append(el("p", { class: "baseline", text: t("analysis.baseline_bowel", {
      bristol: formatNumber(b.bristol_avg, 1), abnormal: formatPct(b.abnormal_pct),
      urgency: formatNumber(b.urgency_avg, 1), count: b.count,
    }) }));
    box.append(analysisTable(
      [t("analysis.col_tag"), t("analysis.col_meals"), t("analysis.col_bristol"), t("analysis.col_abnormal"), t("analysis.col_urgency")],
      result.rows.map((r) => el("tr", { class: r.low_data ? "low-data" : "" },
        el("td", {}, r.tag, r.low_data ? el("span", { class: "tag-low", text: t("analysis.low_data") }) : null),
        el("td", { class: "num", text: String(r.meals) }),
        el("td", { class: "num" }, formatNumber(r.bristol_avg, 1), " ", diffCell(r.bristol_diff, 1, "", 0.5)),
        el("td", { class: "num" }, formatPct(r.abnormal_pct), " ", diffCell(r.abnormal_diff, 0, "", 10)),
        el("td", { class: "num", text: formatNumber(r.urgency_avg, 1) })))));
    box.append(el("p", { class: "muted small", text: t("analysis.abnormal_hint") }));
  }

  function renderFoodSymptoms(box, result) {
    box.replaceChildren(el("h2", { text: t("analysis.food_symptoms") }),
      el("p", { class: "muted small", text: t("analysis.food_symptoms_intro") }));
    if (result instanceof Error) {
      box.append(el("p", { class: "muted", text: result.message === "analysis_unavailable" ? t("analysis.unavailable") : errorText(result) }));
      return;
    }
    if (!result.rows.length) {
      box.append(el("p", { class: "muted", text: t("analysis.no_data") }));
      return;
    }
    const b = result.baseline;
    box.append(el("p", { class: "baseline", text: t("analysis.baseline_symptoms", { pct: formatPct(b.with_symptoms_pct), count: b.meals }) }));
    box.append(analysisTable(
      [t("analysis.col_tag"), t("analysis.col_meals"), t("analysis.col_with_symptoms"), t("analysis.col_top")],
      result.rows.map((r) => el("tr", { class: r.low_data ? "low-data" : "" },
        el("td", {}, r.tag, r.low_data ? el("span", { class: "tag-low", text: t("analysis.low_data") }) : null),
        el("td", { class: "num", text: String(r.meals) }),
        el("td", { class: "num" }, formatPct(r.with_symptoms_pct), " ", diffCell(r.diff, 0, "", 10)),
        el("td", { class: "small", text: r.top_symptoms.map((s) => `${s.symptom} (${s.count})`).join(", ") })))));
  }

  // ------------------------------------------------------------------ settings

  async function renderSettings(view, isCurrent) {
    const favorites = await api("GET", "/api/favorites");
    if (!isCurrent()) return;
    const cfg = state.config;

    const moduleCards = state.allModules.map((m) => {
      const toggle = el("input", {
        type: "checkbox", class: "switch", checked: m.enabled,
        "aria-label": m.label,
        onchange: async (e) => {
          try {
            await api("PUT", `/api/settings/modules/${m.id}`, { enabled: e.target.checked });
            await loadConfig();
            toast(t("settings.saved"));
          } catch (err) { e.target.checked = !e.target.checked; toast(errorText(err)); }
        },
      });
      const editable = m.fields.filter((f) => (f.type === "select" || f.type === "multiselect") && f.editable);
      return el("div", { class: "card" },
        el("div", { class: "row space" },
          el("h3", {}, `${m.icon} ${m.label}`, m.source === "user" ? el("span", { class: "tag-low", text: t("settings.custom") }) : null),
          toggle),
        editable.map((f) => optionEditor(m, f)));
    });

    const exportLinks = state.allModules.map((m) =>
      el("a", { class: "btn secondary", href: `/api/export/${m.id}.csv`, download: "", text: `${m.icon} ${m.label} (CSV)` }));
    exportLinks.push(el("a", { class: "btn secondary", href: "/api/export.json", download: "", text: t("settings.export_json") }));

    const favList = favorites.length
      ? el("ul", { class: "plain-list" }, favorites.map((f) => {
          let armed = false;
          const del = el("button", { type: "button", class: "btn danger small", text: t("form.delete") });
          del.addEventListener("click", async () => {
            if (!armed) { armed = true; del.textContent = t("form.confirm_delete"); return; }
            try { await api("DELETE", `/api/favorites/${f.id}`); render(); } catch (err) { toast(errorText(err)); }
          });
          const module = state.allModules.find((m) => m.id === f.module);
          return el("li", { class: "row space" },
            el("span", {}, `${module ? module.icon : ""} ${f.name}`), del);
        }))
      : el("p", { class: "muted", text: t("settings.no_favorites") });

    mount(view,
      el("h1", { text: t("settings.title") }),
      el("h2", { text: t("settings.modules") }),
      moduleCards,
      el("h2", { text: t("settings.favorites") }),
      el("div", { class: "card" }, favList),
      el("h2", { text: t("settings.export") }),
      el("div", { class: "card export-links" }, exportLinks),
      cfg.module_errors.length ? el("div", {},
        el("h2", { text: t("settings.module_errors") }),
        el("div", { class: "card error-box" }, cfg.module_errors.map((e) => el("p", {}, el("strong", { text: e.file }), ": " + e.error)))) : null,
      el("h2", { text: t("settings.about") }),
      el("div", { class: "card small" },
        el("p", { text: t("settings.version", { version: cfg.version }) }),
        el("p", { class: "muted", text: t("settings.data_dir", { dir: cfg.data_dir }) }),
        el("p", { class: "muted", text: t("settings.add_module_hint") })));
  }

  function optionEditor(module, field) {
    const details = el("details", { class: "options-editor" },
      el("summary", { text: t("settings.options", { field: field.label }) }));
    const list = el("ul", { class: "plain-list" });
    const load = async () => {
      const options = await api("GET", `/api/options?module=${module.id}&field=${field.id}`);
      list.replaceChildren(...options.map((o) => {
        const input = el("input", { type: "text", value: o.value, maxlength: "60" });
        const commit = async () => {
          const value = input.value.trim();
          if (!value || value === o.value) { input.value = o.value; return; }
          try {
            await api("PUT", `/api/options/${o.id}`, { value });
            o.value = value;
            await loadConfig();
            toast(t("settings.saved"));
          } catch (err) { input.value = o.value; toast(errorText(err)); }
        };
        input.addEventListener("change", commit);
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); input.blur(); } });
        const visibility = el("button", {
          type: "button", class: "chip" + (o.active ? " selected" : ""), text: o.active ? t("settings.visible") : t("settings.hidden"),
          onclick: async () => {
            try { await api("PUT", `/api/options/${o.id}`, { active: !o.active }); await loadConfig(); await load(); }
            catch (err) { toast(errorText(err)); }
          },
        });
        return el("li", { class: "row" + (o.active ? "" : " inactive") }, input, visibility);
      }));
    };
    const newInput = el("input", { type: "text", maxlength: "60", placeholder: t("settings.new_option") });
    const add = async () => {
      const value = newInput.value.trim();
      if (!value) return;
      try {
        await api("POST", "/api/options", { module: module.id, field: field.id, value });
        newInput.value = "";
        await loadConfig();
        await load();
      } catch (err) { toast(errorText(err)); }
    };
    newInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
    details.addEventListener("toggle", () => { if (details.open) load().catch((err) => toast(errorText(err))); });
    details.append(
      el("p", { class: "muted small", text: t("settings.rename_hint") }),
      list,
      el("div", { class: "row" }, newInput, el("button", { type: "button", class: "btn primary", text: t("form.add"), onclick: add })));
    return details;
  }

  // ------------------------------------------------------------------ boot

  async function loadConfig() {
    const config = await api("GET", "/api/config");
    state.config = config;
    state.allModules = config.modules;
    state.modules = config.modules.filter((m) => m.enabled);
    state.byId = Object.fromEntries(config.modules.map((m) => [m.id, m]));
  }

  async function boot() {
    try {
      const [texts] = await Promise.all([
        fetch(`/static/i18n/es.json?v=${window.APP_VERSION}`).then((r) => r.json()),
        loadConfig(),
      ]);
      state.texts = texts;
      document.querySelectorAll("[data-t]").forEach((node) => { node.textContent = t(node.dataset.t); });
    } catch (err) {
      document.getElementById("view").replaceChildren(el("p", { class: "error-box", text: "No se puede conectar con el servidor." }));
      return;
    }
    window.addEventListener("hashchange", render);
    render();
  }

  boot();
})();
