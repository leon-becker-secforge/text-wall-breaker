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
  var notice = el('div', 'twb-guest-box');
  notice.id = 'twb-guest-notice';
  notice.setAttribute('role', 'alert');
  notice.hidden = true;
  actions.before(notice);
  form.querySelectorAll('textarea').forEach(function (t) { t.maxLength = G.textMax; });

  var sending = false;
  var closed = false;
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
    sendBtn.disabled = !!missing || sending || closed;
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

  function setClosed(now) {
    if (arrived) return;
    closed = now;
    notice.hidden = !now;
    if (now) {
      message(notice, 'This share has closed',
        'Your advice was not sent. Ask for a new link if it is still needed.');
    }
    sync();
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

  async function send() {
    sync();
    if (sendBtn.disabled) return;
    sending = true;
    sync();
    var reply = null;
    var error = '';
    try {
      reply = await fetch(location.pathname + '/advice', {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain' },
        body: JSON.stringify({ name: nameIn.value, answers: answers() })
      });
      if (reply.status === 400) error = (await reply.json()).error;
    } catch (e) { reply = null; }
    sending = false;
    if (reply && reply.ok) done();
    else if (!reply || reply.status === 403 || reply.status === 409) setClosed(true);
    else {
      notice.hidden = false;
      message(notice, 'Your advice was not sent', error || 'Try again.');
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

  // Tells a guest who has not sent anything that the share has closed, for instance with
  // another guest's advice.
  async function watch() {
    var open = false;
    try {
      open = (await fetch(location.pathname + '/open')).ok;
    } catch (e) { /* nothing listens any more */ }
    if (arrived) return;
    if (!sending && open === closed) setClosed(!open);
    setTimeout(watch, 2000);
  }
  setTimeout(watch, 2000);
  sync();
}());
