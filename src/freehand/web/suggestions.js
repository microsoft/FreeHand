/* Suggestions are not drafts. Only accepting one writes to the editor; nothing here ever sends a message. */
(() => {
  const hint = $("next-question"), words = $("next-question-text");
  // Already-submitted attempts kept across in-app conversation switches, keyed by session id.
  const kept = new Map();
  let job = null, navigating = false, inComposition = false;

  const attachments = () => view.images.length || view.files.length || pendingAttachments().length;
  const empty = () => !input.value && !attachments();
  const current = (item) => item?.session === view.session && item?.turn === view.state?.suggestion_turn
    && view.state?.next_question && !atWork(view.state);
  // Editing only hides an already-paid-for suggestion; pending requests still get cancelled.
  const restorable = (item = job) => item?.text && !item.dismissed && current(item) && !attachments();
  const eligible = () => view.session && view.state?.next_question && view.state?.suggestion_turn
    && !atWork(view.state) && !inComposition && !view.popupItems.length && !fileSuggestPending && empty();
  const matches = (item) => item === job && item.session === view.session
    && item.turn === view.state?.suggestion_turn && eligible();
  const hide = () => {
    hint.hidden = true;
    input.removeAttribute("aria-describedby");
  };
  const remember = (item) => {
    if (!item?.requested || item.dismissed) return;
    kept.delete(item.session);
    kept.set(item.session, item);
    if (kept.size > 64) kept.delete(kept.keys().next().value);
  };
  const drop = (item) => {
    if (item && kept.get(item.session) === item) kept.delete(item.session);
  };
  const render = (item) => {
    if (!item || !matches(item) || item.dismissed || !item.text) return;
    words.textContent = item.text;
    words.title = item.text;
    hint.hidden = false;
    input.setAttribute("aria-describedby", "next-question-text");
  };
  const display = (result, item = job) => {
    if (!item || !matches(item) || item.dismissed || result?.turn !== item.turn) return;
    if (result.status === "empty" || result.status === "failed" || result.status === "cancelled") {
      clearTimeout(item.timer);
      item.timer = null;
      item.requested = true;
      item.status = result.status;
      return;
    }
    if (result.status !== "ready" || !result.text) return;
    clearTimeout(item.timer);
    item.timer = null;
    item.requested = true;
    item.status = "ready";
    item.text = result.text;
    render(item);
  };
  const cancel = () => {
    hide();
    if (!job || job.dismissed) return;
    job.dismissed = true;
    clearTimeout(job.timer);
    job.timer = null;
    drop(job);
    // The turn key also covers cancellation arriving before the request on the server.
    if (job.requested) api(`/api/sessions/${job.session}/suggestion`, {turn: job.turn, cancel: true}).catch(() => {});
  };
  const detach = () => {
    hide();
    if (!job) return;
    clearTimeout(job.timer);
    job.timer = null;
    if (job.requested && !job.dismissed) {
      job.left = true;
      remember(job);
    }
    job = null;
  };
  const request = (item) => {
    item.requested = true;
    const pending = api(`/api/sessions/${item.session}/suggestion`, {turn: item.turn});
    item.inFlight = pending;
    pending.then((result) => {
      if (item.inFlight === pending) item.inFlight = null;
      if (item.dismissed || !result || result.turn !== item.turn) return;
      if (result.status === "ready" && result.text) {
        item.status = "ready";
        item.text = result.text;
        item.left = false;
        render(item);
      } else if (result.status === "pending") {
        if (item.status === "ready") return;
        item.status = "pending";
        if (item.left && matches(item)) {
          // Switching away closed this session's SSE stream, so re-read the server cache once on return.
          item.left = false;
          request(item);
        }
      } else if (result.status === "empty" || result.status === "failed" || result.status === "cancelled") {
        if (item.status === "ready") return;
        item.status = result.status;
        item.left = false;
      } else {
        if (item.status !== "ready") item.status = result.status;
        drop(item);
      }
    }, () => {
      if (item.inFlight === pending) item.inFlight = null;
      if (item.status !== "ready") item.status = "failed";
      item.left = false;
      /* Optional, and never retry: a failed request may already have incurred a charge. */
    });
  };
  const sync = () => {
    if (navigating) return;
    if (job && job.session !== view.session) detach();
    if (!eligible()) {
      if (restorable()) { hide(); return; }
      if (job) { cancel(); return; }
      const saved = view.session ? kept.get(view.session) : null;
      if (!saved || !view.state) return;
      if (restorable(saved)) {
        job = saved;
        hide();
        return;
      }
      kept.delete(view.session);
      const stillCurrent = current(saved);
      const wasActive = !saved.dismissed;
      saved.dismissed = true;
      if (wasActive && stillCurrent && !saved.text) {
        api(`/api/sessions/${saved.session}/suggestion`, {turn: saved.turn, cancel: true}).catch(() => {});
      }
      return;
    }
    if (job?.session === view.session && job.turn === view.state.suggestion_turn) {
      if (restorable()) render(job);
      return;
    }
    cancel();
    const saved = kept.get(view.session);
    if (saved && saved.turn === view.state.suggestion_turn && !saved.dismissed) {
      job = saved;
      if (saved.status === "ready" && saved.text) {
        saved.left = false;
        render(saved);
      } else if (saved.status === "pending" && !saved.inFlight && saved.left) {
        saved.left = false;
        request(saved);
      }
      return;
    }
    if (saved) {
      saved.dismissed = true;
      kept.delete(view.session);
    }
    const item = job = {
      session: view.session, turn: view.state.suggestion_turn,
      dismissed: false, requested: false, status: "waiting", text: "",
      left: false, timer: null, inFlight: null,
    };
    item.timer = setTimeout(() => {
      item.timer = null;
      if (!matches(item) || item.dismissed) return;
      request(item);
    }, 250);
  };
  const leave = () => {
    navigating = true;
    // In-app navigation is not dismissal: keep already-submitted attempts alive, stop unsubmitted timers.
    detach();
  };
  const pageHide = () => {
    navigating = true;
    hide();
    if (job) clearTimeout(job.timer);
    // A detached session no longer receives events. Only the server knows if its attempt finished meanwhile.
    for (const item of new Set([...kept.values(), job])) {
      if (!item?.requested || item.dismissed || item.text || (!item.inFlight && item.status !== "pending")) continue;
      item.dismissed = true;
      api(`/api/sessions/${item.session}/suggestion`, {turn: item.turn, cancel: true, pending_only: true},
          undefined, {keepalive: true}).catch(() => {});
    }
    job = null;
    kept.clear();
  };
  const forget = (session = view.session) => {
    if (!session) return;
    const saved = kept.get(session);
    if (saved) {
      saved.dismissed = true;
      clearTimeout(saved.timer);
      kept.delete(session);
    }
    if (job?.session === session) {
      hide();
      job.dismissed = true;
      clearTimeout(job.timer);
      job = null;
    }
  };
  const resume = () => { navigating = false; sync(); };
  const accept = () => {
    if (hint.hidden || !job?.text || !matches(job) || job.dismissed) return false;
    setInput(job.text);
    grow();
    return true;
  };
  const editing = () => { if (restorable()) hide(); else cancel(); };
  const draftChanged = () => {
    if (restorable()) {
      if (eligible()) render(job);
      else hide();
    } else if (!empty()) cancel();
  };
  window.freehandSuggestions = {sync, cancel, accept, display, draftChanged, editing, leave, resume, forget};
  input.addEventListener("compositionstart", () => { inComposition = true; editing(); });
  input.addEventListener("compositionend", () => { inComposition = false; draftChanged(); });
  addEventListener("freehand-state", sync);
  addEventListener("pagehide", pageHide);
  addEventListener("pageshow", resume);
  sync();
})();
