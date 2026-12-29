// The answered state of a page (sent, acknowledged or stopped): a recap head that says
// so in large type. On the wizard it heads a recap of every answer, and each row opens
// its question read-only, so the page stays browsable once nothing on it can change.
// The page script calls window.twbAnswered once it has frozen.
(function () {
  var ICONS = { sent: '✓', stopped: '✋' };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(cls, text, label) {
    var b = el('button', cls, text);
    b.type = 'button';
    if (label) b.setAttribute('aria-label', label);
    return b;
  }
  function clock() {
    return new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  // `o`: kind ('sent' | 'stopped'), title, summary, hint (what happens to
  // the tab next), before (the node the recap goes in front of). The wizard adds `rows`
  // ([{question, answer, missing}], `missing` saying why a row has no answer) and go(i),
  // which shows question i; the returned handle's moved(i) tells the recap it did.
  window.twbAnswered = function (o) {
    var main = document.querySelector('main');
    main.classList.add('twb-answered', 'twb-answered-' + o.kind);

    var head = el('div', 'twb-answered-head');
    head.setAttribute('role', 'status');
    var icon = el('div', 'twb-answered-icon', ICONS[o.kind]);
    icon.setAttribute('aria-hidden', 'true');
    var text = el('div', 'twb-answered-text');
    text.appendChild(el('div', 'twb-answered-title', o.title));
    text.appendChild(el('div', 'twb-answered-sub',
      [o.summary, clock(), o.hint].filter(Boolean).join(' · ')));
    head.appendChild(icon);
    head.appendChild(text);

    if (!o.rows) {
      o.before.parentNode.insertBefore(head, o.before);
      // The button just pressed is at the end of the page, often a screen away.
      head.scrollIntoView({ block: 'nearest' });
      return null;
    }

    var count = o.rows.length;
    var current = 0;
    var recap = el('section', 'twb-recap');
    recap.appendChild(head);
    var list = el('ol', 'twb-recap-list');
    var rowButtons = o.rows.map(function (row, i) {
      var item = el('li', row.answer ? '' : 'twb-recap-missing');
      var b = button('', null);
      b.appendChild(el('span', 'twb-recap-n', String(i + 1)));
      b.appendChild(el('span', 'twb-recap-q', row.question));
      b.appendChild(el('span', 'twb-recap-a', row.answer || row.missing));
      var chev = el('span', 'twb-recap-chev', '›');
      chev.setAttribute('aria-hidden', 'true');
      b.appendChild(chev);
      b.addEventListener('click', function (e) { open(i, e.detail === 0); });
      item.appendChild(b);
      list.appendChild(item);
      return b;
    });
    recap.appendChild(list);

    var strip = el('div', 'twb-recap-strip');
    var back = button('twb-recap-back', '‹ All answers');
    back.addEventListener('click', function (e) { showRecap(e.detail === 0); });
    var nav = el('span', 'twb-recap-nav');
    var prev = button('', '‹', 'Previous question');
    var pos = el('span', 'twb-recap-pos');
    var next = button('', '›', 'Next question');
    prev.addEventListener('click', function () { o.go(current - 1); });
    next.addEventListener('click', function () { o.go(current + 1); });
    nav.appendChild(prev);
    nav.appendChild(pos);
    nav.appendChild(next);
    strip.appendChild(back);
    strip.appendChild(el('span', 'twb-recap-msg', ICONS[o.kind] + ' ' + o.title + ' · read-only'));
    strip.appendChild(nav);

    o.before.parentNode.insertBefore(recap, o.before);
    o.before.parentNode.insertBefore(strip, o.before);

    // Focus follows only a keyboard press (click detail 0): the element it was on is gone.
    function open(i, keyboard) {
      main.classList.remove('twb-recap-on');
      o.go(i);
      if (keyboard) back.focus();
    }
    function showRecap(keyboard) {
      main.classList.add('twb-recap-on');
      if (keyboard) rowButtons[current].focus();
    }
    main.classList.add('twb-recap-on');
    return {
      moved: function (i) {
        current = i;
        pos.textContent = (i + 1) + ' / ' + count;
        prev.disabled = i === 0;
        next.disabled = i === count - 1;
      }
    };
  };
}());
