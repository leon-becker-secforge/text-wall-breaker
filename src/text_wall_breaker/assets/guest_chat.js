// The guest's chat in a shared live ask: the thread of the question on screen, and a box
// whose messages wait for the operator (ADR 0011). Runs after guest.js; the server side is
// share.Share and live_ask.LiveAsk. The panel appears once a live session has started.
(function () {
  var A = window.twbAsk;
  var G = window.__TWB_GUEST__;
  var main = document.querySelector('main');
  if (!A || !main) return;
  var URL_CHAT = location.pathname + '/chat';
  var KEY_NAME = 'twb-guest-key';
  var STATES = {
    waiting: 'waiting for the operator\u2026',
    passed: '\u2713 passed on',
    dismissed: 'not passed on'
  };

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  // Tells the server which messages are this guest's own.
  var key = null;
  try { key = sessionStorage.getItem(KEY_NAME); } catch (e) { /* a new one per load */ }
  if (!key) {
    // Not randomUUID: a page served over plain HTTP does not have it.
    key = Array.from(crypto.getRandomValues(new Uint8Array(16)), function (b) {
      return b.toString(16).padStart(2, '0');
    }).join('');
    try { sessionStorage.setItem(KEY_NAME, key); } catch (e) { /* lost on a reload */ }
  }

  var panel = el('aside', 'twb-live-panel twb-guest-chat');
  panel.id = 'twb-live-panel';
  panel.hidden = true;
  panel.setAttribute('aria-label', 'Chat with the agent');
  var head = el('div', 'twb-live-head');
  head.appendChild(el('span', 'twb-live-title', 'Chat with the agent'));
  var stepLabel = el('span', 'twb-live-step');
  head.appendChild(stepLabel);
  var subject = el('div', 'twb-live-subject');
  var list = el('div', 'twb-live-list');
  list.setAttribute('role', 'log');
  list.setAttribute('aria-live', 'polite');
  var note = el('div', 'twb-guest-chat-note');
  note.setAttribute('role', 'alert');
  note.hidden = true;
  var inRow = el('div', 'twb-live-in');
  var prompt = el('span', 'twb-live-prompt', '\u203a');
  prompt.setAttribute('aria-hidden', 'true');
  var box = el('textarea');
  box.rows = 1;
  box.maxLength = G.textMax;
  box.placeholder = 'Write in the chat\u2026';
  box.setAttribute('aria-label', 'Chat message');
  var sendBtn = el('button', 'twb-live-send', '\u2192');
  sendBtn.type = 'button';
  sendBtn.setAttribute('aria-label', 'Send message');
  sendBtn.title = 'Send (Enter)';
  [prompt, box, sendBtn].forEach(function (n) { inRow.appendChild(n); });
  var hint = el('div', 'twb-live-hint',
    'The operator reads your message first and decides whether the agent gets it.');
  [head, subject, list, note, inRow, hint].forEach(function (n) { panel.appendChild(n); });
  main.appendChild(panel);

  var chat = [];
  var sending = false;
  var drawn = '';
  var scopes = document.querySelectorAll('.twb-step');

  function say(text) {
    note.textContent = text;
    note.hidden = !text;
  }
  function message(m) {
    var mine = m.from === 'guest';
    var wrap = el('div', 'twb-live-msg ' + (m.from === 'agent' ? 'ag' : 'op'));
    wrap.appendChild(el('div', 'twb-live-who',
      mine ? 'You' : m.from === 'agent' ? 'Agent' : 'Operator'));
    var bubble = el('div', 'twb-live-bubble');
    var text = el('div', 'twb-live-text' + (m.html !== undefined ? ' md' : ''));
    // The server renders the agent's Markdown; everything else is set as text.
    if (m.html !== undefined) text.innerHTML = m.html; else text.textContent = m.text;
    bubble.appendChild(text);
    wrap.appendChild(bubble);
    if (mine) {
      wrap.appendChild(el('div', 'twb-live-state', STATES[m.state]));
    }
    return wrap;
  }
  function redraw() {
    var q = A.currentStep();
    var now = JSON.stringify([q, chat]);
    if (now === drawn) return;
    drawn = now;
    stepLabel.textContent = A.stepCount > 1 ? (q + 1) + ' of ' + A.stepCount : '';
    var question = (scopes[q] || document).querySelector('.twb-question');
    var lead = question && (question.querySelector('strong, b, p, h1, h2, h3') || question);
    subject.textContent = lead ? lead.textContent.replace(/\s+/g, ' ').trim() : '';
    var stick = list.scrollTop + list.clientHeight >= list.scrollHeight - 8;
    list.textContent = '';
    chat.filter(function (m) { return m.q === q; })
      .forEach(function (m) { list.appendChild(message(m)); });
    if (stick) list.scrollTop = list.scrollHeight;
  }
  // What was typed stays with its question, also over a reload.
  var DRAFTS_KEY = 'twb-guest-chat';
  var drafts = {};
  try {
    var kept = JSON.parse(sessionStorage.getItem(DRAFTS_KEY));
    if (kept && kept.page === A.generation) drafts = kept.texts;
  } catch (e) { /* starts empty */ }
  var shown = A.currentStep();
  box.value = drafts[shown] || '';
  function unsent() {
    var all = [];
    for (var q = 0; q < A.stepCount; q++) all.push(q === shown ? box.value : drafts[q] || '');
    return all;
  }
  function keep() {
    try {
      sessionStorage.setItem(DRAFTS_KEY, JSON.stringify({ page: A.generation, texts: unsent() }));
    } catch (e) { /* lost on a reload */ }
  }
  A.onStep = function () {
    drafts[shown] = box.value;
    shown = A.currentStep();
    box.value = drafts[shown] || '';
    redraw();
    sync();
  };

  function sync() {
    sendBtn.disabled = sending || !box.value.trim();
  }
  // What was typed and not sent, by question: guest.js keeps it for copying once the
  // share has closed, which also hides this panel.
  window.twbGuestChat = { unsent: unsent };

  async function fetchChat() {
    var res = await fetch(URL_CHAT + '?guest=' + key);
    if (!res.ok) throw new Error(res.status);
    var body = await res.json();
    chat = body.chat;
    if (body.live || chat.length) panel.hidden = false;
  }
  var timer = null;
  async function poll() {
    clearTimeout(timer);
    // Gone once the guest's advice has arrived.
    if (!panel.isConnected) return;
    // A share that closed or cannot be reached is guest.js's to say.
    try { await fetchChat(); } catch (e) { /* asked again below */ }
    redraw();
    clearTimeout(timer);
    timer = setTimeout(poll, 1000);
  }

  async function send() {
    var text = box.value.trim();
    if (!text || sending) return;
    var name = document.getElementById('twb-guest-name');
    if (!name.value.trim()) {
      say('Enter your name first.');
      name.focus();
      return;
    }
    sending = true;
    sync();
    var reply = null;
    var error = '';
    try {
      reply = await fetch(URL_CHAT, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: JSON.stringify({ guest: key, name: name.value, q: A.currentStep(), text: text })
      });
      if (!reply.ok) error = (await reply.json()).error;
    } catch (e) { reply = null; }
    sending = false;
    if (reply && reply.ok) {
      box.value = '';
      keep();
      say('');
    } else say('Your message was not sent. ' + (error || 'Try again.'));
    sync();
    poll();
  }
  sendBtn.addEventListener('click', function () { send(); box.focus(); });
  box.addEventListener('input', function () { keep(); sync(); });
  // Enter sends, Shift+Enter breaks the line; no key reaches the page's own shortcuts.
  box.addEventListener('keydown', function (e) {
    e.stopPropagation();
    if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
    e.preventDefault();
    send();
  });

  sync();
  poll();
}());
