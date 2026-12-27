// Live review (ADR 0004): the session card with its chat, threads under comments, the
// comment box's "Ask the agent now" switch, updates held while that box is open,
// outdated comments, and the "since you looked" view. Runs after the review script and
// works through its window.twbReview hooks; the server side is live.LiveSession.
(function () {
  var R = window.twbReview;
  if (!R || R.liveMode === 'off') return;
  var LIVE_URL = R.statusUrl.replace('/status?', '/live?');
  var SILENT_AFTER = 180;
  var POLL_MS = 1500;

  var active = R.liveMode === 'on';
  var state = null;          // the last GET /live body
  var held = false;          // a new generation waits for the comment box to close
  var askNow = true;         // the comment box's switch
  var chatOpen = false;
  var frozen = false;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function message(m) {
    var box = el('div', 'twb-live-msg');
    var author = el('div', 'twb-live-author' + (m.from === 'agent' ? ' agent' : ''),
      m.from === 'agent' ? 'Agent' : 'You');
    var text = el('div', 'twb-live-text' + (m.html ? ' md' : ''));
    if (m.html) text.innerHTML = m.html; else text.textContent = m.text;
    box.appendChild(author);
    box.appendChild(text);
    return box;
  }
  async function post(data) {
    try {
      var res = await fetch(R.submitUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: JSON.stringify({ kind: 'live', data: data })
      });
      return res.ok ? await res.json() : null;
    } catch (e) { return null; }
  }

  // ---- the session card, fixed at the top of the file list ----
  var nav = document.getElementById('twb-files');
  var card = el('div', 'twb-live-card');
  card.innerHTML =
    '<div class="twb-live-head">Live session</div>' +
    '<div class="twb-live-state"><span class="twb-live-dot"></span><span></span></div>' +
    '<p class="twb-live-desc"></p>';
  var stateText = card.querySelector('.twb-live-state span:last-child');
  var desc = card.querySelector('.twb-live-desc');
  var start = el('button', 'twb-live-start');
  start.type = 'button';
  start.innerHTML = '<span class="twb-live-dot"></span>Start live session';
  var chat = el('div', 'twb-live-chat is-folded');
  chat.innerHTML =
    '<div class="twb-live-chat-list"></div>' +
    '<button type="button" class="twb-live-chat-toggle"></button>' +
    '<div class="twb-live-in twb-live-chat-in">' +
    '<textarea placeholder="Message the agent about the whole change"></textarea>' +
    '<button type="button" class="twb-live-btn">Send</button></div>';
  var chatList = chat.querySelector('.twb-live-chat-list');
  var chatToggle = chat.querySelector('.twb-live-chat-toggle');
  var chatText = chat.querySelector('textarea');
  card.appendChild(start);
  card.appendChild(chat);
  nav.insertBefore(card, nav.firstChild);

  start.addEventListener('click', async function () {
    start.disabled = true;
    if (await R.send('live_start', {})) {
      active = true;
      renderCard();
      poll(true);
    } else start.disabled = false;
  });
  chatToggle.addEventListener('click', function () {
    chatOpen = !chatOpen;
    renderChat();
    if (chatOpen) chatText.focus();
  });
  async function sendChat() {
    var text = chatText.value.trim();
    if (!text || frozen) return;
    if (await post({ type: 'chat', text: text })) {
      chatText.value = '';
      poll(false);
    }
  }
  chat.querySelector('.twb-live-btn').addEventListener('click', sendChat);
  chatText.addEventListener('keydown', function (event) {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
      event.preventDefault();
      event.stopPropagation();
      sendChat();
    }
  });

  function agentState() {
    if (!state || !state.session) return ['working', 'Connecting', 'Waiting for the agent to attach.'];
    if (state.agent.waiting) {
      return ['waiting', 'Waiting for you', 'The agent answers as soon as you send something.'];
    }
    var minutes = Math.floor(state.agent.seconds / 60);
    if (state.agent.seconds >= SILENT_AFTER) {
      return ['silent', 'Agent silent for ' + minutes + ' min',
        'It may be busy elsewhere. Send review still works.'];
    }
    return ['working', 'Agent working',
      (minutes ? 'Since ' + minutes + ' min. ' : '') + 'Keep reviewing; nothing is lost.'];
  }
  function renderCard() {
    start.hidden = active;
    chat.hidden = !active;
    document.body.classList.toggle('twb-live-on', active);
    if (!active) {
      card.dataset.state = 'offer';
      desc.textContent = 'Ask the agent about lines and let it change code while you review.';
      return;
    }
    var s = agentState();
    card.dataset.state = s[0];
    stateText.textContent = s[1];
    desc.textContent = s[2];
    renderChat();
  }
  function renderChat() {
    var messages = (state && state.chat) || [];
    chat.classList.toggle('is-folded', !chatOpen);
    chatList.textContent = '';
    if (!messages.length && !chatOpen) {
      chatList.appendChild(el('div', 'twb-live-empty',
        'Chat: requests about the whole change. Questions about a line go in a comment.'));
    }
    (chatOpen ? messages : messages.slice(-1)).forEach(function (m) {
      chatList.appendChild(message(m));
    });
    chatToggle.textContent = chatOpen ? 'Fold chat'
      : messages.length > 1 ? 'Open chat (' + messages.length + ' messages)'
      : 'Write to the agent';
    if (chatOpen) chatList.scrollTop = chatList.scrollHeight;
  }

  // ---- the comment box: "Ask the agent now" and the held-update notice ----
  var row = document.querySelector('.twb-dock-row');
  var sw = el('span', 'twb-live-switch is-on');
  sw.innerHTML = '<i></i>Ask the agent now';
  sw.setAttribute('role', 'switch');
  sw.tabIndex = 0;
  row.insertBefore(sw, row.firstChild);
  var heldNote = el('div', 'twb-live-held',
    '↻ The agent updated the review. The new version loads once you add or clear this comment.');
  heldNote.hidden = true;
  R.dockText.parentNode.insertBefore(heldNote, R.dockText);
  function relabel() {
    sw.hidden = !active;
    sw.classList.toggle('is-on', askNow);
    sw.setAttribute('aria-checked', askNow ? 'true' : 'false');
    if (!R.editing()) R.dockAdd.textContent = active && askNow ? 'Send to agent' : 'Comment';
  }
  function toggleSwitch() { askNow = !askNow; relabel(); }
  sw.addEventListener('click', toggleSwitch);
  sw.addEventListener('keydown', function (event) {
    if (event.key === ' ' || event.key === 'Enter') { event.preventDefault(); toggleSwitch(); }
  });

  // ---- threads ----
  function threadOf(id) {
    return state && state.threads.filter(function (t) { return t.id === id; })[0];
  }
  function decorate(c) {
    if (!c.thread || !c.el) return;
    var t = threadOf(c.thread);
    var old = c.el.querySelector('.twb-live-body');
    if (old) old.remove();
    c.el.querySelectorAll('.twb-live-x').forEach(function (e) { e.remove(); });
    c.el.classList.add('twb-live-thread');
    var messages = t ? t.messages : [{ from: 'operator', text: c.text }];
    var resolved = !!(t && t.resolved);
    c.el.classList.toggle('twb-live-resolved', resolved);
    var actions = c.el.querySelector('.twb-comment-actions');
    if (resolved) {
      var last = messages[messages.length - 1];
      c.el.querySelector('.twb-comment-head b').insertAdjacentElement('afterend',
        el('span', 'twb-live-muted twb-live-x', 'Resolved · ' +
          (last.from === 'agent' ? 'Agent: ' : 'You: ') + last.text));
      var reopen = el('button', 'twb-live-x', 'Reopen');
      reopen.type = 'button';
      reopen.addEventListener('click', function () { act('reopen', c.thread); });
      actions.insertBefore(reopen, actions.firstChild);
      return;
    }
    var body = el('div', 'twb-live-body');
    messages.forEach(function (m) { body.appendChild(message(m)); });
    var strip = el('div', 'twb-live-strip');
    var lastMsg = messages[messages.length - 1];
    var resolve = el('button', 'twb-live-btn', 'Resolve');
    resolve.type = 'button';
    resolve.addEventListener('click', function () { act('resolve', c.thread); });
    if (t && t.done) {
      strip.appendChild(el('span', '', '✓ The agent marked this done.'));
    } else if (lastMsg.from !== 'agent') {
      strip.appendChild(el('span', 'twb-live-muted', 'Sent to the agent, no reply yet'));
      resolve.classList.add('ghost');
    } else {
      strip.appendChild(el('span', ''));
      resolve.classList.add('ghost');
    }
    strip.appendChild(resolve);
    body.appendChild(strip);
    var input = el('div', 'twb-live-in');
    input.innerHTML = '<input placeholder="Reply"><button type="button" class="twb-live-btn">Send</button>';
    var field = input.querySelector('input');
    async function reply() {
      var text = field.value.trim();
      if (!text || frozen) return;
      if (await post({ type: 'reply', thread: c.thread, text: text })) { field.value = ''; poll(false); }
    }
    input.querySelector('button').addEventListener('click', reply);
    field.addEventListener('keydown', function (event) {
      if (event.key === 'Enter') { event.preventDefault(); event.stopPropagation(); reply(); }
    });
    body.appendChild(input);
    c.el.appendChild(body);
  }
  async function act(kind, id) {
    if (frozen) return;
    if (await post({ type: kind, thread: id })) poll(false);
  }
  function decorateAll() {
    R.comments.forEach(decorate);
  }

  // ---- after a refresh: changed files, outdated comments, the interdiff ----
  function slideOf(path) {
    var diff = document.querySelector('.twb-review-diff[data-path="' + CSS.escape(path) + '"]');
    return diff && diff.closest('.deck-slide');
  }
  function fileButton(slide) {
    var index = Array.prototype.indexOf.call(document.querySelectorAll('.deck-slide'), slide);
    return document.querySelector('.twb-file[data-index="' + index + '"]');
  }
  function label(o) { return (o.side || 'new') + ' ' + o.line; }
  function showOutdated(list) {
    list.forEach(function (o) {
      var slide = slideOf(o.path);
      if (!slide || !o.near) return;
      var diff = slide.querySelector('.twb-review-diff');
      var after = diff.querySelector('.twb-review-row-wrap[data-side="' + o.near.side +
        '"][data-line="' + o.near.line + '"]');
      if (!after) return;
      while (after.nextElementSibling &&
          after.nextElementSibling.matches('.twb-comment, .twb-note, .twb-live-outdated')) {
        after = after.nextElementSibling;
      }
      var t = o.thread && threadOf(o.thread);
      var box = el('details', 'twb-live-outdated');
      var summary = el('summary');
      summary.appendChild(el('b', '', label(o)));
      summary.appendChild(document.createTextNode('outdated · ' +
        (t ? 'thread, ' + t.messages.length + ' messages · ' : '') + o.text));
      box.appendChild(summary);
      var body = el('div', 'twb-live-outdated-body');
      body.appendChild(el('span', 'twb-live-old', o.context));
      (t ? t.messages : [{ from: 'operator', text: o.text }]).forEach(function (m) {
        body.appendChild(message(m));
      });
      var drop = el('button', 'twb-live-btn ghost', 'Delete');
      drop.type = 'button';
      drop.addEventListener('click', async function () {
        if (frozen) return;
        if (await post({ type: 'drop', path: o.path, text: o.text, context: o.context })) box.remove();
      });
      body.appendChild(drop);
      box.appendChild(body);
      after.insertAdjacentElement('afterend', box);
    });
  }
  function interdiffBlock(rows) {
    var box = el('div', 'twb-review-diff twb-live-interdiff');
    box.hidden = true;
    var changed = rows.filter(function (r) { return r.kind === 'add' || r.kind === 'del'; }).length;
    box.appendChild(el('div', 'twb-live-interdiff-note', 'Only what the agent changed since you ' +
      'last looked (' + changed + ' lines). Left numbers: the version you saw; right: now.'));
    rows.forEach(function (r) {
      var line = el('div', 'twb-review-row ' + r.kind);
      if (r.kind === 'hunk') { line.textContent = r.text; box.appendChild(line); return; }
      line.appendChild(el('span', 'twb-review-gutter', r.old == null ? '' : String(r.old)));
      line.appendChild(el('span', 'twb-review-gutter', r.new == null ? '' : String(r.new)));
      line.appendChild(el('span', 'twb-review-text', r.text || ' '));
      box.appendChild(line);
    });
    return { box: box, changed: changed };
  }
  function showInterdiffs(map) {
    Object.keys(map || {}).forEach(function (path) {
      var slide = slideOf(path);
      if (!slide) return;
      var file = fileButton(slide);
      if (file && !file.classList.contains('is-current')) {
        var dot = el('span', 'twb-live-changed');
        file.title += '\nChanged by the agent since you last looked';
        file.querySelector('.twb-file-name').insertAdjacentElement('afterbegin', dot);
      }
      var whole = slide.querySelector('.twb-views') || slide.querySelector('.twb-review-diff');
      var made = interdiffBlock(map[path]);
      whole.insertAdjacentElement('afterend', made.box);
      var head = slide.querySelector('.twb-review-path');
      head.classList.add('twb-live-has-switch');
      var seg = el('span', 'twb-live-seg');
      seg.innerHTML = '<button type="button" class="is-on">Whole change</button>' +
        '<button type="button">Since you looked (' + made.changed + ')</button>';
      seg.addEventListener('click', function (event) {
        var b = event.target.closest('button');
        if (!b) return;
        var since = b === seg.lastChild;
        seg.firstChild.classList.toggle('is-on', !since);
        seg.lastChild.classList.toggle('is-on', since);
        whole.style.display = since ? 'none' : '';
        made.box.hidden = !since;
      });
      head.appendChild(seg);
    });
  }
  function markSeen() {
    var slide = document.querySelector('.deck-slide.is-active');
    var diff = slide && slide.querySelector('.twb-review-diff[data-path]');
    if (!diff) return;
    var file = fileButton(slide);
    var dot = file && file.querySelector('.twb-live-changed');
    if (dot) dot.remove();
    if (active && !frozen) post({ type: 'seen', path: diff.dataset.path });
  }
  document.addEventListener('twb-file-change', function () { setTimeout(markSeen, 0); });

  function restore(r) {
    (r.comments || []).forEach(R.restore);
    if (!R.restored()) restoreNotes(r);
    R.commentsChanged();
    showOutdated(r.outdated || []);
    showInterdiffs(r.interdiffs);
  }
  function restoreNotes(r) {
    var notes = {};
    (Array.isArray(r.page_notes) ? r.page_notes : []).forEach(function (n) { notes[n.path] = n.text; });
    document.querySelectorAll('.twb-page-note').forEach(function (t) {
      if (notes[t.dataset.path]) t.value = notes[t.dataset.path];
    });
    if (typeof r.overall_note === 'string') R.overallNote.value = r.overall_note;
  }

  // ---- polling ----
  var timer = null;
  var version = -1;
  var VIEW_KEY = 'twb-live:view';
  var notice = false;
  var reloading = false;
  async function reloadNow() {
    reloading = true;
    // A poll under way at the click on Send can bring the new version before the refusal does.
    if (frozen) notice = true;
    await R.send('progress', R.collect());
    saveView();
    location.reload();
  }
  function saveView() {
    var slide = document.querySelector('.deck-slide.is-active');
    var diff = slide && slide.querySelector('.twb-review-diff[data-path]');
    try {
      sessionStorage.setItem(VIEW_KEY, JSON.stringify({
        path: diff ? diff.dataset.path : null, y: window.scrollY,
        stopping: !document.getElementById('twb-stop-send').hidden, notice: notice
      }));
    } catch (e) { /* not kept: the reload starts at the first file */ }
  }
  // Back on the file and scroll position the operator had before a refresh reloaded the page,
  // and in the middle of Stop if they were.
  function restoreView() {
    var view;
    try {
      view = JSON.parse(sessionStorage.getItem(VIEW_KEY) || 'null');
      sessionStorage.removeItem(VIEW_KEY);
    } catch (e) { return; }
    if (!view) return;
    if (view.stopping) document.getElementById('twb-stop').click();
    if (view.notice) showNotice();
    if (!view.path) return;
    var slide = slideOf(view.path);
    var file = slide && fileButton(slide);
    if (file && !file.classList.contains('is-current')) file.click();
    window.scrollTo(0, view.y || 0);
  }
  // While a new version waits for the comment box, a reload by the user loads that version,
  // which starts without this page's draft. The box is handed to it here.
  var HELD_KEY = 'twb-live:held';
  function keepBox() {
    if (!held || frozen) return;
    try {
      sessionStorage.setItem(HELD_KEY, JSON.stringify({ session: state.session, box: R.openBox() }));
    } catch (e) { /* storage refused: a reload loses the box */ }
  }
  function restoreHeld(session) {
    var kept = null;
    try {
      kept = JSON.parse(sessionStorage.getItem(HELD_KEY));
      sessionStorage.removeItem(HELD_KEY);
    } catch (e) { return; }
    if (kept && kept.session === session && kept.box) R.reopenBox(kept.box);
  }
  function showNotice() {
    var p = el('p', 'twb-live-notice',
      'The agent changed this review while you were sending. Check it and send again.');
    p.setAttribute('role', 'status');
    var row = document.querySelector('.twb-actions');
    row.parentNode.insertBefore(p, row);
  }
  async function poll(first) {
    if (frozen) return;
    var body;
    try {
      var res = await fetch(LIVE_URL + (first ? '&restore=1' : ''));
      if (!res.ok) return;
      body = await res.json();
    } catch (e) { return; }
    if (!body.session) return;
    if (!active) { active = true; relabel(); }
    var attaching = !state;
    state = body;
    if (first && body.restore) restore(body.restore);
    if (first) { restoreView(); restoreHeld(body.session); }
    if (attaching) markSeen();
    if (body.generation !== R.generation) {
      if (R.dockOpen()) { held = true; heldNote.hidden = false; keepBox(); }
      else { stopPolling(); reloadNow(); return; }
    }
    if (body.version !== version) {
      version = body.version;
      decorateAll();
    }
    renderCard();
  }
  function stopPolling() { if (timer) { clearInterval(timer); timer = null; } }

  window.twbLive = {
    added: async function (c) {
      if (!active || !askNow || frozen) return;
      var spec = R.spec(c);
      delete spec.thread;
      var answer = await post({ type: 'thread', comment: spec });
      if (answer && answer.id) {
        c.thread = answer.id;
        await poll(false);
        decorate(c);
        R.reportSoon();
      }
    },
    decorate: function (c) { if (state) decorate(c); },
    dockOpened: relabel,
    keepBox: keepBox,
    dockClosed: function () {
      if (held) {
        held = false;
        sessionStorage.removeItem(HELD_KEY);
        stopPolling();
        reloadNow();
      }
    },
    // A new version waits for the comment box: sending would only be refused.
    held: function () { return held; },
    noteOnReload: function () { notice = true; },
    // Something sent while the agent was changing the page: true if that was why it failed.
    stale: async function () {
      var body;
      try {
        var res = await fetch(LIVE_URL);
        if (!res.ok) return false;
        body = await res.json();
      } catch (e) { return false; }
      if (!body.session || body.ended || body.generation === R.generation) return false;
      notice = true;
      await reloadNow();
      return true;
    },
    frozen: function () {
      frozen = true;
      stopPolling();
      // Sent while the page was already leaving for a new version: the refusal may come too
      // late to be read here, so the next page is told now.
      if (reloading) { notice = true; saveView(); }
    }
  };

  renderCard();
  relabel();
  // Also when nothing says so yet: the page may have been reloaded in a running session.
  poll(true);
  timer = setInterval(function () { if (active) poll(false); }, POLL_MS);
}());
