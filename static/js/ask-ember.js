(() => {
  const dialog = document.getElementById("ask-ember-dialog");
  const launcher = document.getElementById("ask-ember-open");
  const form = document.getElementById("ask-ember-form");
  const history = document.getElementById("ask-ember-history");
  const status = document.getElementById("ask-ember-status");
  const send = form.querySelector('button[type="submit"]');
  let timer;
  let displayedMessages;
  let busy = false;

  function render(messages) {
    const serialized = JSON.stringify(messages);
    if (serialized === displayedMessages) return;
    displayedMessages = serialized;
    const labels = { staff: "You", ember: "Ember", notice: "Status" };
    history.replaceChildren(...messages.map(({ role, text }) => {
      const entry = document.createElement("li");
      entry.className = "rounded-lg bg-base-200 p-3 text-sm";
      const author = document.createElement("strong");
      author.textContent = labels[role] || "Message";
      const content = document.createElement("p");
      content.className = "mt-1 whitespace-pre-wrap";
      content.textContent = text;
      entry.append(author, content);
      return entry;
    }));
    history.scrollTop = history.scrollHeight;
  }

  async function refresh(body) {
    if (busy) return;
    busy = true;
    send.disabled = true;
    clearTimeout(timer);
    let poll = false;
    try {
      const options = body ? { method: "POST", body } : {};
      const response = await fetch(form.action, options);
      const isJson = response.headers.get("content-type")?.includes("application/json");
      const data = isJson ? await response.json() : null;
      if (!response.ok || !data) {
        status.textContent = data?.error || "Ask Ember is unavailable. Reload if your session has expired.";
        poll = !body && response.status >= 500;
        return;
      }
      render(data.messages);
      if (body) form.elements.question.value = "";
      status.textContent = data.pending ? "Waiting for Ember…" : "";
      poll = data.pending;
    } catch {
      status.textContent = "Could not reach Ask Ember. Try again shortly.";
      poll = !body;
    } finally {
      busy = false;
      send.disabled = poll;
      if (poll && dialog.open) timer = setTimeout(() => refresh(), 4000);
    }
  }

  launcher.addEventListener("click", () => {
    dialog.showModal();
    refresh();
  });
  dialog.addEventListener("close", () => clearTimeout(timer));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    refresh(new FormData(form));
  });
})();
