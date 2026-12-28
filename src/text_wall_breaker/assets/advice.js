// Shows the advice guests sent beside the operator's own answer: their name on the options
// they chose, their text in a row below the free-text box. It only adds, and touches nothing
// the operator has entered. assets/share.js fetches the advice and hands it over. Everything
// in it comes from a guest, so it is set as text, never as markup.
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

  return {
    // `list` is all advice of the ask, oldest first; it only grows.
    show: function (list) {
      var fresh = list.slice(shown || 0);
      fresh.forEach(function (advice, i) { add(advice, (shown || 0) + i); });
      // What was there when the page loaded is not news.
      if (shown !== null && fresh.length) announce(fresh[fresh.length - 1].name, fresh.length);
      shown = list.length;
    }
  };
}());
