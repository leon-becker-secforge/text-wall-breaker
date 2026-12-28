// The share button of an ask page and its popover: the operator opens the ask to one guest
// on the local network and stops it again (ADR 0011). Runs after the page script and works
// through its window.twbAsk hooks; the server side is share.Share. The share itself lives
// in the server, so a reload of the page asks for its state again.
(function () {
  var A = window.twbAsk;
  var main = document.querySelector('main');
  if (!A || !main) return;
  var ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/>' +
    '<circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/>' +
    '<path d="M8.6 13.5l6.8 4M15.4 6.5l-6.8 4"/></svg>';

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function button(text, cls, onClick) {
    var b = el('button', cls, text);
    b.type = 'button';
    b.addEventListener('click', onClick);
    return b;
  }
  function row() {
    var r = el('div', 'twb-share-row');
    for (var i = 0; i < arguments.length; i++) r.appendChild(arguments[i]);
    return r;
  }

  var btn = el('button');
  btn.type = 'button';
  btn.id = 'twb-share-btn';
  btn.title = 'Share';
  btn.setAttribute('aria-label', btn.title);
  btn.setAttribute('aria-expanded', 'false');
  btn.setAttribute('aria-controls', 'twb-share');
  btn.innerHTML = ICON;

  var box = el('div');
  box.id = 'twb-share';
  box.hidden = true;
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-label', 'Share');
  // The page's Ctrl/Cmd+Enter shortcut skips events from inside this marker.
  box.setAttribute('data-twb-no-shortcuts', '');

  // The server's last answer; null until the first one, or once it gave none.
  var state = null;
  // Counts the operator's requests: a reply overtaken by a later one is dropped.
  var latest = 0;
  // Tells this page load's requests from a reload's: one that arrives after this load's
  // goodbye must not keep the share open.
  var pageLoad = newLoad();
  var watching = null;
  // The address last asked for: a redraw after a failed start keeps it chosen.
  var asked = null;

  function newLoad() { return Math.random().toString(36).slice(2); }

  function message(data) {
    return JSON.stringify({
      kind: 'share', data: Object.assign({ page: pageLoad }, data), generation: A.generation
    });
  }

  async function fetchShare(data) {
    try {
      var res = await fetch(A.submitUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: message(data)
      });
      return res.ok ? await res.json() : null;
    } catch (e) { return null; }
  }

  function take(reply) {
    state = reply;
    btn.classList.toggle('twb-shared', !!(state && state.link));
    if (A.onShare) A.onShare(!!(state && state.link));
    if (state) window.twbAdvice.show(state.advice);
  }

  async function request(data) {
    var mine = ++latest;
    clearTimeout(watching);
    var reply = await fetchShare(data);
    if (mine !== latest) return;
    take(reply);
    if (!box.hidden) draw();
    watch();
  }

  // Advice can arrive only while a share is open.
  function watch() {
    clearTimeout(watching);
    if (state && state.link) watching = setTimeout(poll, 1000);
  }

  async function poll() {
    var mine = latest;
    var reply = await fetchShare({ action: 'state' });
    if (mine !== latest) return;
    if (reply) {
      var changed = reply.link !== state.link;
      take(reply);
      // Redrawn only then, so that the dialog keeps the operator's focus and selection.
      if (changed && !box.hidden) draw();
    } else if (A.isFrozen()) return;
    watch();
  }

  function heading(title, text) {
    box.appendChild(el('strong', '', title));
    if (text) box.appendChild(el('p', '', text));
  }
  function close() {
    show(false);
    btn.focus();
  }

  function drawOpen() {
    heading('This question is shared',
      'Send this link to one person. It closes with their advice.');
    var link = el('input', 'twb-share-link');
    link.readOnly = true;
    link.value = state.link;
    link.setAttribute('aria-label', 'Link');
    var copy = button('Copy', 'primary', function () {
      link.select();
      function done() { copy.textContent = 'Copied'; }
      // A click is the operator asking, so writing to the clipboard is not a surprise here.
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(link.value).then(done, function () {
          if (document.execCommand('copy')) done();
        });
      } else if (document.execCommand('copy')) done();
    });
    box.appendChild(row(link, copy));
    box.appendChild(row(
      button('Stop sharing', 'warn', function () { request({ action: 'stop' }); }),
      button('Close', '', close)));
  }

  function drawOffer() {
    if (!state.addresses.length) {
      heading('Sharing is not possible here', 'This computer has no private network address, ' +
        'so nobody nearby could open a link. Connect to a network or a VPN and try again.');
      box.appendChild(row(button('Close', '', close)));
      return;
    }
    heading('Share this question', 'One person on your network can open it and send you ' +
      'advice. You decide what you take over.');
    var listed = state.addresses.map(function (entry) { return entry.address; });
    var wanted = listed.indexOf(asked) >= 0 ? asked : state.preselected;
    state.addresses.forEach(function (entry) {
      var label = el('label', 'twb-share-address');
      var radio = el('input');
      radio.type = 'radio';
      radio.name = 'twb-share-address';
      radio.value = entry.address;
      radio.checked = entry.address === wanted;
      radio.addEventListener('change', function () { confirm.disabled = false; });
      label.appendChild(radio);
      label.appendChild(el('code', '', entry.address));
      if (entry.interface) label.appendChild(el('span', 'twb-share-interface', entry.interface));
      box.appendChild(label);
    });
    if (state.error) box.appendChild(el('div', 'twb-share-note twb-share-error', state.error));
    box.appendChild(el('div', 'twb-share-note', 'The connection is not encrypted.' +
      (A.liveStarted ? ' Your guest sees the whole chat with the agent.' : '')));
    var confirm = button('Share', 'primary', function () {
      var chosen = box.querySelector('input[name="twb-share-address"]:checked');
      if (!chosen) return;
      confirm.disabled = true;
      asked = chosen.value;
      // The guest sees what is entered now, not what is entered later.
      request({ action: 'start', address: asked, step: A.currentStep(), entries: A.collect() });
    });
    confirm.disabled = !box.querySelector('input[name="twb-share-address"]:checked');
    box.appendChild(row(button('Cancel', '', close), confirm));
  }

  function draw() {
    box.textContent = '';
    if (!state) {
      heading('Sharing is not possible now', 'Claude Code is not waiting on this page.');
      box.appendChild(row(button('Close', '', close)));
    } else if (state.link) drawOpen();
    else drawOffer();
  }

  function show(open) {
    box.hidden = !open;
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open) return;
    box.textContent = '';
    request({ action: 'state' });
  }

  // Past request(): its reply changes nothing here, and must not overtake another request.
  window.twbAdvice.onTake = function (advice, question) {
    fetchShare({ action: 'take', advice: advice, question: question });
  };

  btn.addEventListener('click', function () { show(box.hidden); });
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && !box.hidden) close();
  });
  document.addEventListener('mousedown', function (event) {
    if (!box.hidden && !box.contains(event.target) && !btn.contains(event.target)) show(false);
  });

  // Closing the tab ends the share, but not the ask. A reload says goodbye too: the
  // reloaded page asks for the state at once, which the server takes as still here.
  addEventListener('pagehide', function () {
    clearTimeout(watching);
    navigator.sendBeacon(A.submitUrl, message({ action: 'goodbye' }));
  });
  addEventListener('pageshow', function (event) {
    if (!event.persisted) return;
    pageLoad = newLoad();
    request({ action: 'state' });
  });

  main.appendChild(btn);
  main.appendChild(box);
  request({ action: 'state' });
}());
