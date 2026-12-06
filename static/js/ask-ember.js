(() => {
  const dialog = document.getElementById("ask-ember-dialog");
  const launcher = document.getElementById("ask-ember-launcher");
  const form = document.getElementById("ask-ember-form");
  const question = form.elements.question;
  const history = document.getElementById("ask-ember-history");
  const scroller = document.getElementById("ask-ember-scroll");
  const typing = document.getElementById("ask-ember-typing");
  const suggestions = document.getElementById("ask-ember-suggestions");
  const status = document.getElementById("ask-ember-status");
  const pageLabel = document.getElementById("ask-ember-page");
  const send = form.querySelector('button[type="submit"]');
  const newer = document.getElementById("ask-ember-new");
  const avatar = dialog.querySelector("header img").src;
  const OPEN_KEY = "askEmberOpen";
  let timer;
  let displayedMessages;
  let busy = false;
  let requestId = 0;
  let returnFocus = launcher;

  // What Ember is told about this page: the server maps the path to its own route name.
  const heading = () =>
    (document.querySelector("main h1")?.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120);
  if (heading()) pageLabel.textContent = heading();

  const remember = (open) => {
    try {
      open ? sessionStorage.setItem(OPEN_KEY, "1") : sessionStorage.removeItem(OPEN_KEY);
    } catch {}
  };

  function bubble({ role, text }) {
    const entry = document.createElement("li");
    const content = document.createElement("p");
    content.className = "whitespace-pre-wrap";
    content.textContent = text;
    const label = document.createElement("span");
    label.className = "sr-only";
    if (role === "staff") {
      entry.className = "flex justify-end";
      label.textContent = "You: ";
      const box = document.createElement("div");
      box.className = "max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-3 py-2 text-sm text-primary-content";
      box.append(label, content);
      entry.append(box);
    } else if (role === "ember") {
      entry.className = "flex items-end gap-2";
      label.textContent = "Ember: ";
      const img = document.createElement("img");
      img.src = avatar;
      img.alt = "";
      img.className = "h-7 w-7 shrink-0 rounded-full bg-neutral";
      const box = document.createElement("div");
      box.className = "max-w-[85%] rounded-2xl rounded-bl-sm bg-base-200 px-3 py-2 text-sm";
      box.append(label, content);
      entry.append(img, box);
    } else {
      entry.className = "text-center text-xs text-base-content/60";
      entry.append(content);
    }
    return entry;
  }

  function render(messages) {
    const serialized = JSON.stringify(messages);
    if (serialized === displayedMessages) return;
    displayedMessages = serialized;
    history.replaceChildren(...messages.map(bubble));
    suggestions.hidden = messages.length > 0;
    scroller.scrollTop = scroller.scrollHeight;
  }

  function setTyping(on) {
    typing.classList.toggle("hidden", !on);
    typing.classList.toggle("flex", on);
    if (on) scroller.scrollTop = scroller.scrollHeight;
  }

  async function refresh(body) {
    if (busy) return;
    const id = ++requestId;
    busy = true;
    send.disabled = true;
    newer.disabled = true;
    clearTimeout(timer);
    let poll = false;
    try {
      const options = body ? { method: "POST", body } : {};
      const response = await fetch(form.action, options);
      const isJson = response.headers.get("content-type")?.includes("application/json");
      const data = isJson ? await response.json() : null;
      if (id !== requestId) return;
      if (!response.ok || !data) {
        status.textContent = data?.error || "Ember is unavailable right now. Reload if your session has expired.";
        poll = !body && response.status >= 500;
        return;
      }
      render(data.messages);
      // Server sends a same-origin job path only after it has checked access.
      if (/^\/jobs\/[0-9a-f-]{36}\/$/i.test(data.open || "")) {
        status.textContent = "Opening the new job…";
        location.assign(data.open);
        return;
      }
      if (data.reload) {
        status.textContent = "Updating the open file…";
        location.reload();
        return;
      }
      if (body) {
        question.value = "";
        resize();
      }
      status.textContent = data.pending ? "Ember is thinking…" : "";
      setTyping(data.pending);
      poll = data.pending;
    } catch {
      if (id !== requestId) return;
      status.textContent = "Could not reach Ember. Try again shortly.";
      poll = !body;
    } finally {
      if (id === requestId) {
        busy = false;
        send.disabled = poll;
        newer.disabled = false;
        if (!poll) setTyping(false);
        if (poll && dialog.open) timer = setTimeout(() => refresh(), 4000);
      }
    }
  }

  async function startNew() {
    const hasMessages = history.childElementCount > 0;
    if (hasMessages && !window.confirm("Start a new chat? This conversation will be cleared.")) return;
    const id = ++requestId;
    busy = true;
    send.disabled = true;
    newer.disabled = true;
    clearTimeout(timer);
    setTyping(false);
    try {
      const body = new FormData();
      body.set("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
      body.set("new_chat", "1");
      const response = await fetch(form.action, { method: "POST", body });
      const isJson = response.headers.get("content-type")?.includes("application/json");
      const data = isJson ? await response.json() : null;
      if (id !== requestId) return;
      if (!response.ok || !data) {
        status.textContent = data?.error || "Could not start a new chat. Try again shortly.";
        return;
      }
      render(data.messages);
      question.value = "";
      resize();
      status.textContent = "";
      question.focus();
    } catch {
      if (id !== requestId) return;
      status.textContent = "Could not start a new chat. Try again shortly.";
    } finally {
      if (id === requestId) {
        busy = false;
        send.disabled = false;
        newer.disabled = false;
        setTyping(false);
      }
    }
  }

  function ask(text) {
    const body = new FormData(form);
    body.set("question", text);
    body.set("page_path", location.pathname);
    body.set("page_heading", heading());
    refresh(body);
  }

  function open(trigger, focus = true) {
    if (trigger) returnFocus = trigger;
    if (!dialog.open) dialog.show();
    launcher.hidden = true;
    remember(true);
    if (focus) question.focus();
    refresh();
  }

  // The phone sidebar slides off-screen rather than hiding, so check the box is in view.
  function onScreen(element) {
    if (!element?.isConnected) return false;
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.right > 0 && box.bottom > 0
      && box.left < innerWidth && box.top < innerHeight;
  }

  function close() {
    dialog.close();
  }

  function resize() {
    question.style.height = "auto";
    question.style.height = `${question.scrollHeight}px`;
  }

  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-ask-ember-open]");
    if (!trigger) return;
    event.preventDefault();
    window.Alpine?.store("nav") && (window.Alpine.store("nav").open = false);
    open(trigger);
  });
  document.getElementById("ask-ember-close").addEventListener("click", close);
  newer.addEventListener("click", startNew);
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
  });
  dialog.addEventListener("close", () => {
    clearTimeout(timer);
    launcher.hidden = false;
    remember(false);
    (onScreen(returnFocus) ? returnFocus : launcher).focus();
  });
  suggestions.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-suggestion]");
    if (chip && !send.disabled) ask(chip.textContent.trim());
  });
  question.addEventListener("input", resize);
  question.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = question.value.trim();
    if (text && !send.disabled) ask(text);
  });

  // Float the launcher above a page's fixed bottom toolbar (e.g. Send to Printer).
  const bottomBar = document.querySelector("[data-fixed-bottom-bar]");
  if (bottomBar) {
    const lift = () => {
      launcher.style.bottom = `calc(${bottomBar.offsetHeight}px + 1rem)`;
    };
    lift();
    if ("ResizeObserver" in window) new ResizeObserver(lift).observe(bottomBar);
    else addEventListener("resize", lift);
  }

  // Keep the chat open as staff move between pages.
  try {
    if (sessionStorage.getItem(OPEN_KEY)) open(null, false);
  } catch {}
})();
