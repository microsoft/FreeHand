// A pending request belongs to a running session. A reconnect can repeat it while the person is typing.
"use strict";

function showQuestion(request) {
  const panel = $("questions");
  if (request?.id === panel.dataset.request) return;
  const restore = panel.contains(document.activeElement);
  panel.replaceChildren();
  panel.hidden = !request;
  $("composer").hidden = Boolean(request);
  if (!request) {
    delete panel.dataset.request;
    panel.onkeydown = null;
    if (restore) $("input").focus();
    return;
  }
  panel.dataset.request = request.id;
  const { id, questions } = request;
  const answers = questions.map(() => ({ selected: [], other: "", notes: "" }));
  const review = questions.length > 1 || Boolean(questions[0].multiSelect);
  const total = questions.length + Number(review);
  let page = 0, sending = false;
  const complete = a => Boolean(a.selected.length || a.other.trim());
  const sendAnswers = guard(async action => {
    if (sending || panel.dataset.request !== id) return;
    sending = true;
    try {
      await api(at("answer"), { id, action, answers: action === "cancel" ? undefined : answers });
    } finally {
      sending = false;
    }
  }, true);

  function button(label, cls, fn) {
    const node = el("button", cls, label);
    node.type = "button";
    node.onclick = fn;
    return node;
  }

  function go(index) {
    page = (index + total) % total;
    draw();
  }

  function draw() {
    const q = questions[page], a = answers[page];
    const tabs = el("div", "question-tabs");
    const choices = el("div", "question-choices");
    const preview = el("pre", "question-preview");
    preview.hidden = true;
    const footer = el("div", "question-actions");
    const title = el("h3", "", q ? q.question : "Review your answers");
    const body = el("div", "question-body");
    body.append(choices, preview);
    panel.replaceChildren(tabs, title, body, footer);
    function markTabs() {
      questions.forEach((question, i) => {
        tabs.children[i].textContent = `${complete(answers[i]) ? "☑" : "☐"} ${question.header}`;
      });
    }
    for (let i = 0; i < total; i++) {
      const tab = button("✓ Submit", "", () => go(i));
      if (i === page) tab.setAttribute("aria-current", "step");
      tabs.append(tab);
    }
    markTabs();
    if (q) {
      const other = el("input", "question-other");
      other.placeholder = "Type something…";
      other.setAttribute("aria-label", "Other answer");
      other.value = a.other;
      const next = button(page + 1 === questions.length ? (review ? "Review answers" : "Submit") : "Next",
        "question-next", () => review ? go(page + 1) : sendAnswers("submit"));
      function markChoices() {
        q.options.forEach((option, i) => {
          const node = choices.children[i];
          const selected = a.selected.includes(i);
          node.setAttribute("aria-pressed", String(selected));
          node.firstChild.textContent = q.multiSelect ? (selected ? "☑" : "☐") : `${i + 1}.`;
        });
        next.disabled = !complete(a);
        next.hidden = !q.multiSelect && !a.other.trim();
        markTabs();
      }
      q.options.forEach((option, i) => {
        const node = button("", "question-option", () => {
          if (q.multiSelect) {
            if (a.selected.includes(i)) a.selected.splice(a.selected.indexOf(i), 1);
            else a.selected.push(i);
            markChoices();
          } else {
            a.selected = [i];
            a.other = "";
            if (review) go(page + 1); else sendAnswers("submit");
          }
        });
        const label = el("span", "", option.label);
        label.append(el("small", "", option.description));
        node.append(el("span", "question-mark"), label);
        node.onfocus = node.onmouseenter = () => {
          preview.textContent = option.preview || "";
          preview.hidden = !option.preview;
        };
        choices.append(node);
      });
      choices.append(other);
      other.oninput = () => {
        a.other = other.value;
        if (!q.multiSelect && a.other.trim()) a.selected = [];
        markChoices();
      };
      if (q.options.some(o => o.preview)) {
        const notes = el("input", "question-notes");
        notes.placeholder = "Add a note to your choice…";
        notes.setAttribute("aria-label", "Notes");
        notes.value = a.notes;
        notes.oninput = () => { a.notes = notes.value; };
        choices.append(notes);
      }
      markChoices();
      footer.append(button("Chat about this", "question-discuss", () => sendAnswers("discuss")), next);
    } else {
      questions.forEach((question, i) => {
        const answer = answers[i];
        const labels = answer.selected.map(n => question.options[n].label);
        if (answer.other.trim()) labels.push(answer.other);
        const row = button(question.question, "question-review", () => go(i));
        row.append(el("small", "", labels.join(", ") || "Choose an answer"));
        if (answer.notes) row.append(el("small", "", answer.notes));
        choices.append(row);
      });
      const submit = button("Submit answers", "question-next", () => sendAnswers("submit"));
      submit.disabled = !answers.every(complete);
      footer.append(submit);
    }
    footer.append(button("Cancel", "question-cancel", () => sendAnswers("cancel")));
    panel.append(el("div", "question-hint", "↑↓ move · Enter select · Tab switch · Esc cancel"));
    const target = !q && answers.every(complete) ? footer.firstChild : choices.firstChild;
    target.focus({ preventScroll: true });
    panel.scrollTop = 0;
  }

  panel.onkeydown = event => {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    event.stopPropagation();
    const key = event.key, typing = event.target.tagName === "INPUT";
    const rows = [...panel.querySelectorAll(
      ".question-choices > *, .question-actions button:not(:disabled):not([hidden])")];
    if (key === "Escape") sendAnswers("cancel");
    else if (key === "Tab" && total > 1) go(page + (event.shiftKey ? -1 : 1));
    else if (!typing && key === "ArrowLeft" && total > 1) go(page - 1);
    else if (!typing && key === "ArrowRight" && total > 1) go(page + 1);
    else if (!typing && key === "n") panel.querySelector(".question-notes")?.focus();
    else if (key === "ArrowUp" || key === "ArrowDown") {
      const index = rows.indexOf(event.target) + (key === "ArrowUp" ? -1 : 1);
      rows[(index + rows.length) % rows.length].focus();
    } else if (typing && key === "Enter") {
      if (event.target.classList.contains("question-notes")) rows[0].focus();
      else if (event.target.value.trim()) panel.querySelector(".question-next").click();
    } else if (!typing && /^[1-5]$/.test(key) && questions[page]) {
      const row = rows[Number(key) - 1];
      if (row?.classList.contains("question-other")) row.focus();
      else if (row?.classList.contains("question-option")) row.click();
    } else return;
    event.preventDefault();
  };
  draw();
  announce(questions[0].question);
}
