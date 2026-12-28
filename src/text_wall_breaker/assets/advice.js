// Shows the advice guests sent beside the operator's own answer: their name on the options
// they chose, their text in a row below the free-text box. Showing it touches nothing the
// operator has entered; only Take over in that row does. assets/share.js fetches the advice
// and hands it over. Everything in it comes from a guest, so it is set as text, never as
// markup.
window.twbAdvice = (function () {
  var main = document.querySelector('main');
  var steps = document.querySelectorAll('.twb-step');
  // How many pieces are on the page; null until the server answered once.
  var shown = null;
  var unseen = 0;
  // The tab's title and icon from before advice changed them; null while unchanged.
  var before = null;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  var said = el('span', 'twb-advice-said');
  said.setAttribute('role', 'status');
  main.appendChild(said);

  // A page with one question has no step elements.
  function stepRoot(q) { return steps.length ? steps[q] : document.getElementById('twb-form'); }

  function chip(root, id, text) {
    var at = '[data-option-id="' + CSS.escape(id) + '"]';
    var input = root.querySelector('input' + at);
    var row = input ? input.closest('.twb-option')
      : root.querySelector('.twb-rank-item' + at + ', .twb-tier-chip' + at);
    var label = row && row.querySelector('.twb-option-label');
    // Beside the label, not in it: the page reads an option's name from the label.
    if (label) label.after(el('span', 'twb-advice-chip', text));
  }

  function box(root) {
    var found = root.querySelector('.twb-advice');
    if (found) return found;
    var made = el('div', 'twb-advice');
    var text = root.querySelector('.twb-free-text');
    if (text) text.after(made);
    else root.insertBefore(made, root.querySelector('.twb-actions'));
    return made;
  }

  // Enters a guest's answer to one question as the operator's own: it replaces the picks or
  // the ranking where the guest gave one, and adds the text as a paragraph of its own. The
  // events are those of the operator's own input, which the page script follows.
  function enter(root, answer) {
    function option(id) { return root.querySelector('[data-option-id="' + CSS.escape(id) + '"]'); }
    function move(into, id) {
      var item = option(id);
      if (item) into.appendChild(item);
    }
    if (answer.selected && answer.selected.length) {
      var changed = [];
      root.querySelectorAll('input[data-option-id]').forEach(function (input) {
        var on = answer.selected.indexOf(input.dataset.optionId) >= 0;
        if (input.checked === on) return;
        input.checked = on;
        changed.push(input);
      });
      changed.forEach(function (input) {
        input.dispatchEvent(new Event('change', { bubbles: true }));
      });
    }
    var rank = root.querySelector('.twb-rank');
    if (rank && answer.order) {
      answer.order.forEach(function (id) { move(rank, id); });
      rank.appendChild(rank.querySelector('.twb-rank-cut'));
      answer.excluded.forEach(function (id) { move(rank, id); });
    }
    if (answer.tiers) {
      root.querySelectorAll('.twb-tier').forEach(function (tier) {
        var name = tier.dataset.tier;
        var into = tier.querySelector('.twb-tier-items');
        (name ? answer.tiers[name] || [] : answer.unsorted).forEach(function (id) { move(into, id); });
      });
    }
    var text = root.querySelector('textarea');
    if (text && answer.free_text) {
      var mine = text.value.trimEnd();
      text.value = mine ? mine + '\n\n' + answer.free_text : answer.free_text;
      text.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  function takenMark() { return el('span', 'twb-advice-taken', '\u2713 taken over'); }

  // Says which of a guest's picks have no option any more, which Take over leaves out.
  function goneNote(labels, taken) {
    var note = el('div', 'twb-advice-gone');
    note.setAttribute('role', 'status');
    note.textContent = (taken ? 'Skipped, no longer offered: ' : 'No longer offered: ') +
      labels.map(function (label) { return '\u201c' + label + '\u201d'; }).join(', ');
    return note;
  }

  function takeButton(root, answer, index, q, onTaken) {
    var take = el('button', 'twb-advice-take', 'Take over');
    take.type = 'button';
    take.addEventListener('click', function () {
      var page = window.twbAsk;
      if (page.isFrozen()) return;
      enter(root, answer);
      page.changed();
      api.onTake(index, q);
      onTaken();
      var mark = takenMark();
      take.replaceWith(mark);
      // Focus would fall back to the body with the button gone.
      mark.tabIndex = -1;
      mark.focus();
    });
    return take;
  }

  function add(advice, index) {
    advice.answers.forEach(function (answer, q) {
      if (!Object.keys(answer).length) return;
      var root = stepRoot(q);
      var name = advice.name;
      (answer.selected || []).forEach(function (id) { chip(root, id, name); });
      (answer.order || []).forEach(function (id, i) { chip(root, id, name + ': ' + (i + 1)); });
      (answer.excluded || []).forEach(function (id) { chip(root, id, name + ': left out'); });
      Object.keys(answer.tiers || {}).forEach(function (tier) {
        answer.tiers[tier].forEach(function (id) { chip(root, id, name + ': ' + tier); });
      });
      var item = el('div', 'twb-advice-item');
      item.dataset.advice = index;
      item.dataset.question = q;
      item.appendChild(el('span', 'twb-advice-name', name));
      item.appendChild(el('div', 'twb-advice-text', answer.free_text));
      var lost = advice.gone[q];
      var gone = lost.length ? goneNote(lost, false) : null;
      item.appendChild(advice.taken.indexOf(q) >= 0
        ? takenMark() : takeButton(root, answer, index, q, function () {
          if (gone) gone.replaceWith(goneNote(lost, true));
        }));
      if (gone) item.appendChild(gone);
      box(root).appendChild(item);
    });
  }

  function announce(name, count) {
    var link = document.getElementById('twb-icon');
    if (!before) before = { title: document.title, icon: link.href };
    unseen += count;
    document.title = '(' + unseen + ') ' + name + ' sent advice';
    window.twbStage('advice');
    before.shown = link.href;
    said.textContent = name + ' sent advice';
  }

  function seen() {
    if (!before) return;
    var link = document.getElementById('twb-icon');
    document.title = before.title;
    // Unless the page has moved on to another stage meanwhile.
    if (link.href === before.shown) link.href = before.icon;
    before = null;
    unseen = 0;
  }
  window.addEventListener('focus', seen);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') seen();
  });
  // A page that never lost focus gets none back, so using it counts as returning too.
  document.addEventListener('pointerdown', seen, true);
  document.addEventListener('keydown', seen, true);

  var api = {
    // Set by assets/share.js, which tells the server what was taken over.
    onTake: null,
    // `list` is all advice of the ask, oldest first; it only grows.
    show: function (list) {
      var fresh = list.slice(shown || 0);
      fresh.forEach(function (advice, i) { add(advice, (shown || 0) + i); });
      // What was there when the page loaded is not news.
      if (shown !== null && fresh.length) announce(fresh[fresh.length - 1].name, fresh.length);
      shown = list.length;
    }
  };
  return api;
}());
