// The guest's side of a shared ask: the name, Send advice, and what the page says once the
// advice arrived or the share closed (ADR 0011). Runs after the page script and works
// through its window.twbAsk hooks; the server side is share.Share.
(function () {
  var A = window.twbAsk;
  var G = window.__TWB_GUEST__;
  var main = document.querySelector('main');
  var form = document.getElementById('twb-form');
  if (!A || !form) return;
  var NAME_KEY = 'twb-guest-name';
  // Set where advice could not go out before the page reloaded for a new version.
  var UNSENT_KEY = 'twb-guest-unsent';

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }
  function message(box, title, text) {
    box.textContent = '';
    box.appendChild(el('strong', '', title));
    box.appendChild(el('p', '', text));
  }

  var intro = el('div', 'twb-guest-intro', 'You are asked for advice. Answer what you can ' +
    'and leave the rest empty; the person who sent you the link decides.');
  main.querySelector('.twb-header, .twb-progress, .twb-question').before(intro);

  var nameIn = el('input');
  nameIn.id = 'twb-guest-name';
  nameIn.placeholder = 'Your name';
  nameIn.setAttribute('aria-label', 'Your name');
  nameIn.maxLength = G.nameMax;
  nameIn.size = 14;
  try { nameIn.value = sessionStorage.getItem(NAME_KEY) || ''; } catch (e) { /* starts empty */ }
  var sendBtn = el('button', '', 'Send advice');
  sendBtn.type = 'button';
  sendBtn.id = 'twb-advise';
  var actions = form.querySelector('.twb-actions');
  actions.prepend(nameIn);
  actions.querySelector('.twb-actions-end').appendChild(sendBtn);
  form.querySelectorAll('.twb-free-text').forEach(function (label) {
    label.firstChild.nodeValue = 'Your advice in words';
  });
  var notice = el('div', 'twb-guest-box');
  notice.id = 'twb-guest-notice';
  notice.setAttribute('role', 'alert');
  notice.hidden = true;
  actions.before(notice);
  form.querySelectorAll('textarea').forEach(function (t) { t.maxLength = G.textMax; });

  var SAYS = {
    settled: ['The question is settled',
      'The answer went out before your advice did, so there is nothing left to do.'],
    closed: ['This share has closed',
      'Your advice was not sent. Ask for a new link if it is still needed.']
  };
  // The share holds the question whether it is open for a few seconds; this long without a
  // reply, the line is dead even though the browser has not noticed.
  var SILENCE_MS = 10000;
  var RETRY_MS = 2000;

  var sending = false;
  // The box that stands in place of the questions while the share is closed.
  var end = null;
  // Why the share says it closed, which is final; null while it has said nothing.
  var reason = null;
  var arrived = false;

  function answers() {
    var all = A.collect();
    return all.answers || [all];
  }
  // As the server counts it: a ranking only where it is not as it started.
  function entered(answer, q) {
    if (answer.free_text) return true;
    if (answer.tiers) return Object.values(answer.tiers).some(function (ids) { return ids.length; });
    if (answer.order) {
      return answer.excluded.length > 0 || answer.order.join('\n') !== G.orders[q].join('\n');
    }
    return answer.selected.length > 0;
  }
  function sync() {
    var missing = !nameIn.value.trim() ? 'Enter your name first'
      : !answers().some(entered) ? 'Answer something first' : '';
    sendBtn.disabled = !!missing || sending || !!end;
    sendBtn.title = missing;
  }
  // Capture, then read once the page's own handlers ran: they stop a click on an option
  // from bubbling, and a rank question changes by clicks and drags without an input event.
  ['input', 'change', 'click', 'dragend'].forEach(function (type) {
    form.addEventListener(type, function () { setTimeout(sync); }, true);
  });
  nameIn.addEventListener('input', function () {
    try { sessionStorage.setItem(NAME_KEY, nameIn.value); } catch (e) { /* lost on a reload */ }
  });

  // Each text the guest wrote, under the first line of its question: the answers' text
  // boxes, then what was typed in the chat and not sent.
  function written() {
    var steps = main.querySelectorAll('.twb-step');
    var typed = Array.prototype.map.call(form.querySelectorAll('textarea'), function (area) {
      return [area.closest('.twb-step') || main, area.value];
    });
    var unsent = window.twbGuestChat ? window.twbGuestChat.unsent() : [];
    return typed.concat(unsent.map(function (text, q) { return [steps[q] || main, text]; }))
      .map(function (each) {
        var text = (each[1] || '').trim();
        if (!text) return '';
        var question = each[0].querySelector('.twb-question');
        var lead = question && question.firstElementChild;
        return (lead ? lead.textContent.trim() + '\n' : '') + text;
      }).filter(Boolean).join('\n\n');
  }

  function copyButton(area) {
    var copy = el('button', '', 'Copy');
    copy.type = 'button';
    copy.addEventListener('click', function () {
      area.select();
      function copied() { copy.textContent = 'Copied'; }
      // A share is plain http, where navigator.clipboard is missing on a network address.
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(area.value).then(copied, function () {
          if (document.execCommand('copy')) copied();
        });
      } else if (document.execCommand('copy')) copied();
    });
    return copy;
  }

  function reopen() {
    if (!end) return;
    end.remove();
    end = null;
    main.classList.remove('twb-share-ended');
    window.twbStage('waiting');
    sync();
  }

  function setClosed() {
    if (arrived) return;
    reopen();
    var says = SAYS[reason || 'closed'];
    end = el('div', 'twb-guest-box');
    end.id = 'twb-guest-end';
    end.setAttribute('role', 'status');
    message(end, says[0], says[1]);
    var text = written();
    if (text) {
      var area = el('textarea');
      area.readOnly = true;
      area.rows = 6;
      area.value = text;
      area.setAttribute('aria-label', 'What you wrote');
      end.appendChild(el('p', '', 'What you wrote:'));
      end.appendChild(area);
      end.appendChild(copyButton(area));
    }
    notice.hidden = true;
    form.before(end);
    main.classList.add('twb-share-ended');
    window.twbStage('expired');
  }

  function done() {
    arrived = true;
    var box = el('div', 'twb-guest-box twb-guest-arrived');
    box.setAttribute('role', 'status');
    message(box, 'Your advice has arrived. Thank you!',
      'The link is closed now. You can close this page.');
    main.querySelectorAll('.twb-progress, #twb-live-panel').forEach(function (n) { n.remove(); });
    intro.remove();
    form.replaceWith(box);
  }

  // The agent replaced the question or its options: the page loads again, and keeps what
  // the guest entered. `unsent` says that the guest had pressed Send.
  var leaving = false;
  function follow(unsent) {
    if (unsent) {
      try { sessionStorage.setItem(UNSENT_KEY, '1'); } catch (e) { /* reloads without a word */ }
    }
    if (leaving) return;
    leaving = true;
    location.reload();
  }
  function sayNotSent(text) {
    notice.hidden = false;
    message(notice, 'Your advice was not sent', text);
  }

  async function send() {
    sync();
    if (sendBtn.disabled) return;
    // The page stays usable until the new one arrives.
    if (leaving) { follow(true); return; }
    sending = true;
    sync();
    var reply = null;
    var error = '';
    try {
      reply = await fetch(location.pathname + '/advice', {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: JSON.stringify({ name: nameIn.value, version: G.version, answers: answers() })
      });
      if (reply.status === 400) error = (await reply.json()).error;
    } catch (e) { reply = null; }
    sending = false;
    if (reply && reply.ok) done();
    else if (!reply || reply.status === 403 || reply.status === 409) setClosed();
    else if (reply.status === 412) follow(true);
    else {
      sayNotSent(error || 'Try again.');
      sync();
    }
  }
  sendBtn.addEventListener('click', send);
  nameIn.addEventListener('keydown', function (event) {
    if (event.key !== 'Enter' || event.ctrlKey || event.metaKey) return;
    // Not the form's own submission.
    event.preventDefault();
    send();
  });

  // "open", "changed", why the share closed, or null if it cannot be reached.
  async function ask() {
    try {
      var reply = await fetch(location.pathname + '/open?v=' + G.version,
        { signal: AbortSignal.timeout(SILENCE_MS) });
      if (reply.status === 204) return 'open';
      return reply.status === 200 ? await reply.text() : null;
    } catch (e) { return null; }
  }
  function pause(ms) { return new Promise(function (done) { setTimeout(done, ms); }); }

  // Tells a guest who has not sent anything that the share has closed. The share answers as
  // it closes, so the next question follows at once, without a timer a background tab would
  // delay.
  async function watch() {
    while (!arrived) {
      var asked = Date.now();
      var heard = await ask();
      if (arrived) return;
      // Not while advice is on its way: its reply says whether it arrived.
      if (heard === 'changed' && !sending) { follow(false); return; }
      if (heard === 'settled' || heard === 'closed') reason = heard;
      // The reply to advice on its way decides first: it may say that it arrived.
      if (!sending && heard !== 'changed') {
        if (heard === 'open') reopen();
        // Once only: a redraw on every retry would drop a selection in the kept text.
        else if (!end || reason) setClosed();
        if (reason) return;
      }
      // A share that answers "open" without holding the question must not be asked in a
      // tight loop.
      if (heard !== 'open') await pause(RETRY_MS);
      else if (Date.now() - asked < 1000) await pause(1000);
    }
  }
  try {
    if (sessionStorage.getItem(UNSENT_KEY)) {
      sessionStorage.removeItem(UNSENT_KEY);
      sayNotSent('The question changed while you were sending. Check your answer and send it again.');
    }
  } catch (e) { /* nothing was kept */ }
  watch();
  sync();
}());
