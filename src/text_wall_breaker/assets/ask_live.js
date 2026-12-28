// Live ask (ADR 0005): a thought-bubble on each option starts a discussion with the agent
// in a side panel; the operator still sends the answer with the page's own buttons. Runs
// after the ask script and works through its window.twbAsk hooks; the server side is
// live_ask.LiveAsk. A page opened with `live=true` starts in the calling state.
(function () {
  var A = window.twbAsk;
  if (!A || A.liveMode === 'off') return;
  var LIVE_URL = A.statusUrl.replace('/status?', '/live?');
  var SILENT_AFTER = 30;  // seconds of no agent call before the panel says so
  var POLL_MS = 1000;
  var ICON = __ICON__;

  var state = 'offer';    // offer | calling | joined | working | silent | ended
  var ready = false;      // the server has created the session
  var joinedOnce = false;
  var timer = null;
  var queue = [];         // messages typed before the session existed

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  // ---- the panel ----
  var panel = el('aside', 'twb-live-panel');
  panel.id = 'twb-live-panel';
  panel.hidden = true;
  panel.setAttribute('aria-label', 'Discussion with the agent');
  // The page's Ctrl/Cmd+Enter shortcut skips events from inside this marker.
  panel.setAttribute('data-twb-no-shortcuts', '');
  // The chat belongs to one question: the panel shows the thread of the step on screen,
  // and the header names that question.
  var head = el('div', 'twb-live-head');
  head.appendChild(el('span', 'twb-live-ring'));
  head.appendChild(el('span', 'twb-live-title', 'Discuss with the agent'));
  var stepLabel = el('span', 'twb-live-step');
  head.appendChild(stepLabel);
  var subject = el('div', 'twb-live-subject');
  var status = el('div', 'twb-live-status');
  // Shown while the ask is shared: what is written from here on reaches the guest too.
  var SEEN = 'Your guest will see the chat.';
  var sharedNote = el('div', 'twb-live-shared', SEEN);
  sharedNote.hidden = true;
  var list = el('div', 'twb-live-list');
  list.setAttribute('role', 'log');
  list.setAttribute('aria-live', 'polite');
  // Under the list while a message arrived out of view there.
  var below = el('button', 'twb-live-below', 'New message below');
  below.type = 'button';
  below.hidden = true;
  var inRow = el('div', 'twb-live-in');
  var prompt = el('span', 'twb-live-prompt', '›');
  prompt.setAttribute('aria-hidden', 'true');
  var box = el('textarea');
  box.rows = 1;
  box.placeholder = 'Ask the agent…';
  box.setAttribute('aria-label', 'Message to the agent');
  var sendBtn = el('button', 'twb-live-send');
  sendBtn.type = 'button';
  sendBtn.setAttribute('aria-label', 'Send message');
  sendBtn.title = 'Send (Enter)';
  sendBtn.innerHTML = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" ' +
    'stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" ' +
    'aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>';
  var hint = el('div', 'twb-live-hint', 'Enter to send · Shift+Enter for a new line');
  inRow.appendChild(prompt);
  inRow.appendChild(box);
  inRow.appendChild(sendBtn);
  [head, subject, status, sharedNote, list, below, inRow, hint].forEach(function (n) { panel.appendChild(n); });
  // Inside <main>: on a narrow viewport the panel flows under the form, in its column.
  (document.querySelector('main') || document.body).appendChild(panel);
  head.addEventListener('click', function () { panel.classList.toggle('is-folded'); updateBelow(); });
  below.addEventListener('click', function () { list.scrollTop = list.scrollHeight; });
  list.addEventListener('scroll', function () { updateBelow(); });

  var TEXT = {
    calling: 'Calling the agent…',
    joined: 'The agent is here.',
    working: 'The agent is working on it…',
    silent: 'The agent has not joined yet. You can still answer below.',
    ended: 'Discussion ended.'
  };
  function setState(next) {
    state = next;
    panel.setAttribute('data-state', next);
    status.textContent = TEXT[next] || '';
    box.disabled = next === 'ended';
    sendBtn.disabled = next === 'ended' || !box.value.trim();
    redraw();
  }

  var scopes = document.querySelectorAll('.twb-step');
  if (!scopes.length) scopes = [document];
  function active() { return A.currentStep(); }
  function scopeOf(q) { return scopes[q] || document; }
  function titleOf(q) {
    // The bold lead sentence only: the rest of the question is context, too long for a header.
    var node = scopeOf(q).querySelector('.twb-question');
    if (!node) return '';
    var lead = node.querySelector('strong, b, p, h1, h2, h3') || node;
    return lead.textContent.replace(/\s+/g, ' ').trim();
  }
  function optionExists(q, id) {
    return Array.prototype.some.call(scopeOf(q).querySelectorAll('[data-option-id]'),
      function (n) { return n.dataset.optionId === id; });
  }
  function messageQuestion(m) { return m.q !== undefined ? m.q : (m.ref ? m.ref.question : 0); }

  function message(m) {
    var mine = m.from !== 'agent';
    var wrap = el('div', 'twb-live-msg ' + (mine ? 'op' : 'ag'));
    wrap.appendChild(el('div', 'twb-live-who', mine ? 'You' : 'Agent'));
    var bubble = el('div', 'twb-live-bubble');
    var optionId = m.option || (m.ref && m.ref.option);
    // A message names its option in its own text. Only an option the agent has since
    // replaced is quoted, struck through, since it is gone from the page.
    if (optionId && !optionExists(messageQuestion(m), optionId)) {
      var gone = el('div', 'twb-live-gone');
      gone.appendChild(el('span', '', 'earlier option'));
      gone.appendChild(el('s', '', m.label || (m.ref && m.ref.label) || optionId));
      bubble.appendChild(gone);
    }
    var text = el('div', 'twb-live-text' + (m.html ? ' md' : ''));
    if (m.html) text.innerHTML = m.html; else text.textContent = m.text;
    bubble.appendChild(text);
    wrap.appendChild(bubble);
    return wrap;
  }
  function typingRow() {
    var wrap = el('div', 'twb-live-msg ag twb-live-typing');
    wrap.appendChild(el('div', 'twb-live-who', 'Agent'));
    var bubble = el('div', 'twb-live-bubble');
    var dots = el('span', 'twb-live-dots');
    dots.setAttribute('role', 'img');
    dots.setAttribute('aria-label', 'The agent is working on it');
    for (var i = 0; i < 3; i++) dots.appendChild(el('i'));
    bubble.appendChild(dots);
    wrap.appendChild(bubble);
    return wrap;
  }
  // The list is the server's chat plus the operator's messages it has not acknowledged
  // yet, so a sent message shows at once and the server's copy replaces it. Only the
  // thread of the question on screen is drawn.
  var serverChat = [];
  var pending = [];
  // Messages of a guest that the operator has still to pass on or dismiss.
  var held = [];
  var drawn = '';
  // By the message's id, so that a redraw keeps a card and its pressed buttons.
  var cards = {};
  function heldCard(m) {
    var card = cards[m.id];
    if (!card) card = cards[m.id] = newCard(m);
    card.querySelector('.twb-held-who').lastChild.textContent = ' would like to ask' +
      (m.q === active() ? '' : ' (question ' + (m.q + 1) + ')');
    return card;
  }
  function newCard(m) {
    var card = el('div', 'twb-held');
    var who = el('div', 'twb-held-who');
    who.appendChild(el('strong', '', m.name));
    who.appendChild(document.createTextNode(''));
    var row = el('div', 'twb-held-row');
    var buttons = [];
    function enable(on) { buttons.forEach(function (each) { each.disabled = !on; }); }
    [['Pass on', 'pass', 'primary'], ['Dismiss', 'dismiss', '']].forEach(function (choice) {
      var b = el('button', choice[2], choice[0]);
      b.type = 'button';
      b.addEventListener('click', function () {
        enable(false);
        post({ type: choice[1], id: m.id }).then(function (ok) {
          if (!ok) enable(true);
          drawn = '';
          poll();
        });
      });
      buttons.push(b);
      row.appendChild(b);
    });
    card.appendChild(who);
    card.appendChild(el('div', 'twb-held-text', m.text));
    card.appendChild(row);
    return card;
  }

  // The list's content, in order. A row's key tells it from the others across redraws.
  function rows(q) {
    var out = [];
    var seen = {};
    var thread = serverChat.concat(pending).filter(function (m) { return messageQuestion(m) === q; });
    thread.forEach(function (m) {
      // Not the HTML where there is text: the server's copy of a pending message must match.
      var key = JSON.stringify([m.from === 'agent', m.text || m.html]);
      seen[key] = (seen[key] || 0) + 1;
      out.push({ key: key + seen[key], node: function () { return message(m); } });
    });
    // The agent owes an answer when the thread ends with the operator's message.
    var last = thread[thread.length - 1];
    if (last && last.from !== 'agent' && (state === 'calling' || state === 'working')) {
      out.push({ key: 'typing', node: typingRow });
    }
    // Those of every question, so that none waits unseen on another one.
    held.forEach(function (m) {
      out.push({ key: 'held' + m.id, node: function () { return heldCard(m); } });
    });
    return out;
  }
  function add(row) {
    var node = row.node();
    node.dataset.key = row.key;
    list.appendChild(node);
    return node;
  }
  // Rows that arrived below what the list shows.
  var unseen = [];
  function updateBelow() {
    // A folded panel shows nothing to measure.
    if (list.clientHeight) {
      var bottom = list.getBoundingClientRect().bottom;
      unseen = unseen.filter(function (node) {
        return node.parentNode === list && node.getBoundingClientRect().bottom > bottom + 1;
      });
    }
    below.hidden = !unseen.length;
  }
  var drawnStep = active();
  function redraw() {
    var q = active();
    // Redrawn only on a change, so that a poll never replaces a button under the pointer.
    var now = JSON.stringify([q, state, serverChat, pending, held]);
    if (now === drawn) return;
    drawn = now;
    stepLabel.textContent = A.stepCount > 1 ? (q + 1) + ' of ' + A.stepCount : '';
    subject.textContent = titleOf(q);
    subject.title = subject.textContent;
    var wanted = rows(q);
    if (held.length && q === drawnStep && list.querySelector('.twb-held')) {
      keepInPlace(wanted);
    } else {
      var stick = list.scrollTop + list.clientHeight >= list.scrollHeight - 8;
      list.textContent = '';
      wanted.forEach(add);
      unseen = [];
      if (stick) list.scrollTop = list.scrollHeight;
    }
    drawnStep = q;
    updateBelow();
  }
  function cardBelow(node) {
    while ((node = node.nextElementSibling)) {
      if (node.classList.contains('twb-held')) return true;
    }
    return false;
  }
  // While a held card is shown, no row moves: whoever is about to press "Pass on" must release
  // the message they read. What arrives goes below, and the list is not scrolled.
  function keepInPlace(wanted) {
    var missing = {};
    wanted.forEach(function (row) { missing[row.key] = row; });
    Array.prototype.slice.call(list.children).forEach(function (node) {
      var row = missing[node.dataset.key];
      if (row) {
        delete missing[node.dataset.key];
        if (node.classList.contains('twb-held')) row.node();  // brings its question up to date
      } else if (node.classList.contains('twb-live-typing') && cardBelow(node)) {
        // Taken out, the dots would pull up every card below them.
        node.style.visibility = 'hidden';
        delete node.dataset.key;
      } else if (node.dataset.key) {
        node.remove();
      }
    });
    wanted.forEach(function (row) {
      if (missing[row.key]) unseen.push(add(row));
    });
  }
  function render(chat, waiting) {
    var arrived = waiting.some(function (m) {
      return !held.some(function (known) { return known.id === m.id; });
    });
    var holding = !!list.querySelector('.twb-held');
    serverChat = chat;
    held = waiting;
    if (arrived) panel.classList.remove('is-folded');
    redraw();
    // The first card moves no other one, so the list may go to it.
    if (arrived && !holding) list.scrollTop = list.scrollHeight;
    updateBelow();
  }
  // Moving to another question swaps the thread, and what was typed stays with its question.
  var drafts = {};
  var shown = active();
  A.onStep = function () {
    drafts[shown] = box.value;
    shown = active();
    box.value = drafts[shown] || '';
    grow();
    sendBtn.disabled = state === 'ended' || !box.value.trim();
    redraw();
  };

  async function post(data) {
    try {
      var res = await fetch(A.submitUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: JSON.stringify({ kind: 'live', data: data })
      });
      return res.ok;
    } catch (e) { return false; }
  }

  // A message is drawn as soon as it is typed or pressed, then sent once the session
  // exists; the next poll brings the server's copy, and `pending` drops this one.
  // `target` is the question and, from a bubble, the option the message is about.
  function enqueue(text, target) {
    var entry = {
      from: 'operator', text: text,
      ref: { question: target.question, option: target.option, label: target.label }
    };
    pending.push(entry);
    queue.push(entry);
    redraw();
    flush();
  }
  var sending = false;
  function flush() {
    if (sending || !ready || !queue.length) return;
    sending = true;
    var next = queue[0];
    post({ type: 'chat', text: next.text, ref: next.ref }).then(function (ok) {
      sending = false;
      if (!ok) return;
      queue.shift();
      pending.splice(pending.indexOf(next), 1);
      poll();
      flush();
    });
  }
  function submitMessage() {
    var text = box.value.trim();
    if (!text || state === 'ended') return;
    enqueue(text, { question: active() });
    box.value = '';
    grow();
    sendBtn.disabled = true;
  }
  function grow() {
    box.style.height = 'auto';
    box.style.height = Math.min(box.scrollHeight, 120) + 'px';
  }
  sendBtn.addEventListener('click', function () { submitMessage(); box.focus(); });
  box.addEventListener('input', function () {
    grow();
    sendBtn.disabled = state === 'ended' || !box.value.trim();
  });
  // Enter sends, Shift+Enter breaks the line. Every key stays in the box: the page's own
  // Ctrl/Cmd+Enter shortcut moves the wizard on or sends the answer, which a chat message
  // must never do (the page's handler also skips events from the panel).
  box.addEventListener('keydown', function (e) {
    e.stopPropagation();
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
    e.preventDefault();
    submitMessage();
  });

  // ---- polling ----
  async function poll() {
    var body = null;
    try {
      var res = await fetch(LIVE_URL);
      if (res.ok) body = await res.json();
    } catch (e) {
      // The session closes its listener once it ends; after an answer that is expected.
      if (A.isFrozen()) { held = []; setState('ended'); stop(); }
      return;
    }
    if (!body || !body.session) return;
    if (body.generation !== A.generation) { reloadForRefresh(); return; }
    ready = true;
    render(body.chat || [], body.held || []);
    flush();
    if (body.ended) { setState('ended'); stop(); return; }
    if (body.agent.waiting) { joinedOnce = true; setState('joined'); }
    else if (joinedOnce) setState('working');
    else if (body.agent.seconds > SILENT_AFTER) setState('silent');
    else setState('calling');
  }
  // The agent replaced the question or options: the server holds the new page. What the
  // operator picked, typed in the answer and typed in the chat survives the reload, and so
  // does a Stop still waiting for its reason.
  var DRAFT_KEY = 'twb-ask-live-draft';
  var notice = false;
  var sent = false;
  var reloading = false;
  function reloadForRefresh() {
    stop();
    reloading = true;
    // A poll can bring the new version before the refusal of an answer does. Not isFrozen():
    // a page that lost its connection is frozen too, without anything sent.
    if (sent) notice = true;
    saveDraft();
    location.reload();
  }
  // The page stays usable until the new one arrives, and the refusal of an answer sent in
  // between may come too late to be read here.
  A.onSend = function () {
    sent = true;
    if (reloading) { notice = true; saveDraft(); }
  };
  function saveDraft() {
    try {
      var answer = A.collect();
      // Not answer.free_text: a box that Stop added is not part of the answer.
      var reason = document.getElementById('twb-free-text');
      sessionStorage.setItem(DRAFT_KEY, JSON.stringify({
        selected: answer.selected, noted: window.twbPicks.note(), notice: notice, free_text: reason ? reason.value : '', typed: box.value,
        stopping: !document.getElementById('twb-stop-send').hidden
      }));
    } catch (e) { /* storage refused: the reload still shows the new page */ }
  }
  // An answer sent while the agent was changing the page: true if that was why it failed.
  A.stale = async function () {
    var body;
    try {
      var res = await fetch(LIVE_URL);
      if (!res.ok) return false;
      body = await res.json();
    } catch (e) { return false; }
    if (!body.session || body.ended || body.generation === A.generation) return false;
    notice = true;
    reloadForRefresh();
    return true;
  };
  function showNotice() {
    var p = el('p', 'twb-live-notice',
      'The agent changed this page while you were sending. Check it and send again.');
    p.setAttribute('role', 'status');
    var row = document.querySelector('.twb-actions');
    row.parentNode.insertBefore(p, row);
  }
  function restoreDraft() {
    var draft = null;
    try {
      draft = JSON.parse(sessionStorage.getItem(DRAFT_KEY));
      sessionStorage.removeItem(DRAFT_KEY);
    } catch (e) { return; }
    if (!draft) return;
    var still = window.twbPicks.still(draft.selected, draft.noted);
    Array.prototype.forEach.call(document.querySelectorAll('input[data-option-id]'), function (i) {
      var pick = still.indexOf(i.dataset.optionId) >= 0;
      if (i.checked !== pick) { i.checked = pick; i.dispatchEvent(new Event('change', { bubbles: true })); }
    });
    if (draft.stopping) document.getElementById('twb-stop').click();
    var free = document.getElementById('twb-free-text');
    if (free && draft.free_text) { free.value = draft.free_text; free.dispatchEvent(new Event('input', { bubbles: true })); }
    box.value = draft.typed || '';
    if (draft.notice) showNotice();
    grow();
  }
  function start() { if (timer === null) { poll(); timer = setInterval(poll, POLL_MS); } }
  function stop() { if (timer !== null) { clearInterval(timer); timer = null; } }

  function open() {
    panel.hidden = false;
    panel.classList.remove('is-folded');
    grow();  // a hidden box measures 0, so one restored before this had no height
    box.focus();
  }

  // ---- entry: the bubble ----
  // `node` is an option row, a ranking row or a tier chip: whatever holds the label. The
  // whole label goes into the message, so two options sharing a prefix stay apart in the chat.
  function labelOf(node, id) {
    var label = node.querySelector('.twb-option-label');
    // The label holds the Recommended tag, the Details pill and guests' names; their text is
    // not the option's name.
    var text = label.cloneNode(true);
    text.querySelectorAll('.twb-option-tags, .twb-advice-chip').forEach(function (n) { n.remove(); });
    return text.textContent.trim() || id;  // an image-only label has no text
  }
  // A press on a bubble is the question: it sends one at once, so the agent answers
  // without the operator typing. The text names the option, since the chat has no other
  // marker of what it is about; the server gets the option's id in `ref`.
  function askNow(next) {
    enqueue(next.option ? 'Tell me about “' + next.label + '”.' : 'Tell me about this question.', next);
  }
  async function begin(next) {
    if (state !== 'offer') { open(); askNow(next); return; }
    A.liveStarted = true;
    setState('calling');
    open();
    askNow(next);  // drawn now, sent once the session exists
    if (!(await A.send('live_start', A.collect()))) {
      A.liveStarted = false;
      queue.length = 0;
      pending.length = 0;
      redraw();
      setState('offer');
      panel.hidden = true;
      return;
    }
    start();
  }
  var bubbles = [];
  function nameBubble(b, label, shared) {
    var full = shared ? label + '. ' + SEEN : label;
    b.setAttribute('aria-label', full);
    b.title = full;
  }
  // The share popover (share.js) says whether the ask is shared.
  A.onShare = function (shared) {
    sharedNote.hidden = !shared;
    bubbles.forEach(function (each) { nameBubble(each.node, each.label, shared); });
  };
  function bubble(onClick, label) {
    var b = el('button', 'twb-live-ask');
    b.type = 'button';
    b.innerHTML = ICON;
    nameBubble(b, label, false);
    bubbles.push({ node: b, label: label });
    b.addEventListener('click', function (e) { e.preventDefault(); e.stopPropagation(); onClick(); });
    return b;
  }
  Array.prototype.forEach.call(scopes, function (scope, index) {
    var rows = scope.querySelectorAll('.twb-option');
    Array.prototype.forEach.call(rows, function (row) {
      var input = row.querySelector('input[data-option-id]');
      if (!input) return;
      var label = labelOf(row, input.dataset.optionId);
      row.appendChild(bubble(function () {
        begin({ question: index, option: input.dataset.optionId, label: label });
      }, 'Ask the agent about ' + label));
    });
    // A ranking row or tier chip carries its option id itself; the question keeps its own
    // bubble too, for the order as a whole.
    var ranked = scope.querySelectorAll('.twb-rank-item, .twb-tier-chip');
    Array.prototype.forEach.call(ranked, function (node) {
      var label = labelOf(node, node.dataset.optionId);
      node.appendChild(bubble(function () {
        begin({ question: index, option: node.dataset.optionId, label: label });
      }, 'Ask the agent about ' + label));
    });
    // A question without options has no row to hang the bubble on.
    var q = scope.querySelector('.twb-question');
    if (!rows.length && q) {
      q.appendChild(bubble(function () { begin({ question: index }); },
        'Ask the agent about this question'));
    }
  });

  restoreDraft();
  if (A.liveMode === 'on') {
    A.liveStarted = true;
    setState('calling');
    open();
    start();
  } else {
    setState('offer');
    // The page was reloaded after the user had started the discussion.
    fetch(LIVE_URL).then(function (res) { return res.ok ? res.json() : {}; })
      .then(function (body) {
        if (!body.session || body.ended || A.liveStarted) return;
        A.liveStarted = true;
        open();
        start();
      }).catch(function () { /* no session, nothing to join */ });
  }
}());
