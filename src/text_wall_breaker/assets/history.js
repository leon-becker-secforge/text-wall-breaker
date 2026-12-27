(function () {
  var SETUP = window.__TWB_HISTORY__;
  var STEP = 150;
  var THEME_KEY = 'no-text-wall:theme';
  var asks = [], hits = [], shown = 0, words = [], onlyCall = null;

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ---- talking to the command ----

  function problem(error) {
    $('hist-problem').textContent = error instanceof TypeError
      ? 'This page has lost its connection. Run text-wall-breaker history again.'
      : error.message;
    $('hist-problem').hidden = false;
  }
  function checked(response) {
    if (response.ok) return response;
    return response.json().then(function (body) { throw new Error(body.error); });
  }
  function get(path) { return fetch(path + 't=' + SETUP.token).then(checked); }
  function post(kind, value) {
    var body = JSON.stringify({ kind: kind, value: value });
    return fetch(SETUP.submitUrl, { method: 'POST', body: body }).then(checked);
  }
  setInterval(function () { post('heartbeat').catch(problem); }, 5000);
  addEventListener('pagehide', function () {
    navigator.sendBeacon(SETUP.submitUrl, JSON.stringify({ kind: 'goodbye' }));
  });

  // ---- the list ----

  function marked(node, text) {
    if (!words.length) { node.textContent = text; return node; }
    var pattern = words.map(function (w) { return w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); });
    text.split(new RegExp('(' + pattern.join('|') + ')', 'ig')).forEach(function (part, i) {
      node.appendChild(i % 2 ? el('mark', '', part) : document.createTextNode(part));
    });
    return node;
  }
  function answerCell(question) {
    var cell = el('div', 'hist-clip');
    if (question.brief) cell.appendChild(marked(el('span', 'hist-brief'), question.brief));
    if (question.text) {
      if (question.brief) cell.appendChild(document.createTextNode(' \u00b7 '));
      cell.appendChild(marked(el('span', 'hist-said'), '\u201c' + question.text + '\u201d'));
    }
    if (!question.brief && !question.text) {
      cell.appendChild(el('span', 'hist-none', question.skipped ? 'skipped' : 'no answer'));
    }
    return cell;
  }
  function date(time) {
    var options = { day: 'numeric', month: 'short', year: 'numeric' };
    return new Date(time).toLocaleDateString('en-GB', options);
  }
  function actions(ask, index) {
    var box = el('div', 'hist-actions'), count = ask.questions.length;
    box.appendChild(el('span', 'hist-meta', new Date(ask.time).toLocaleString('en-GB') +
      (count > 1 ? ', question ' + (index + 1) + ' of ' + count : '')));
    if (count > 1 && onlyCall !== ask.id) {
      var whole = el('button', '', 'Show the whole call');
      whole.type = 'button';
      whole.addEventListener('click', function () { onlyCall = ask.id; filter(); scrollTo(0, 0); });
      box.appendChild(whole);
    }
    var what = count > 1 ? 'all ' + count + ' questions of this call' : 'this question';
    var remove = el('button', '', 'Delete ' + what);
    remove.type = 'button';
    remove.addEventListener('click', function (event) {
      // The second half of a double click is no confirmation.
      if (event.detail > 1) return;
      if (!remove.classList.contains('hist-sure')) {
        remove.classList.add('hist-sure');
        remove.textContent = 'Really delete ' + what + '?';
        return;
      }
      post('delete', ask.id).then(function () {
        asks = asks.filter(function (other) { return other !== ask; });
        if (onlyCall === ask.id) onlyCall = null;
        fillChoices();
        filter();
      }).catch(problem);
    });
    box.appendChild(remove);
    return box;
  }
  function item(ask, index) {
    var question = ask.questions[index], box = el('div', 'hist-item'), detail = null;
    var row = el('button', 'hist-row');
    row.type = 'button';
    row.setAttribute('aria-expanded', 'false');
    row.appendChild(marked(el('div', 'hist-clip'), question.title));
    row.appendChild(answerCell(question));
    row.appendChild(el('div', 'hist-meta', ask.project));
    row.appendChild(el('div', 'hist-meta', date(ask.time)));
    row.addEventListener('click', function () {
      if (detail) {
        detail.remove();
        detail = null;
        row.setAttribute('aria-expanded', 'false');
        return;
      }
      var opened = detail = el('div', 'hist-detail');
      row.setAttribute('aria-expanded', 'true');
      box.appendChild(opened);
      get('/detail?id=' + encodeURIComponent(ask.id) + '&question=' + index + '&')
        .then(function (response) { return response.text(); })
        .then(function (markup) {
          opened.innerHTML = markup;
          opened.appendChild(actions(ask, index));
        }).catch(problem);
    });
    box.appendChild(row);
    return box;
  }
  function more() {
    var batch = document.createDocumentFragment();
    hits.slice(shown, shown + STEP).forEach(function (hit) {
      batch.appendChild(item(hit.ask, hit.index));
    });
    $('hist-list').appendChild(batch);
    shown += STEP;
    $('hist-more').hidden = shown >= hits.length;
  }
  function counted(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
  function filter() {
    var project = $('hist-project').value, outcome = $('hist-outcome').value, calls = 0;
    words = $('hist-find').value.toLowerCase().split(/\s+/).filter(Boolean);
    hits = [];
    asks.forEach(function (ask) {
      if (onlyCall ? ask.id !== onlyCall
        : (project && '=' + ask.project !== project) || (outcome && '=' + ask.outcome !== outcome)) return;
      var before = hits.length;
      ask.questions.forEach(function (question, index) {
        var text = question.find + '\n' + ask.agent.toLowerCase();
        if (onlyCall || words.every(function (word) { return text.indexOf(word) >= 0; })) {
          hits.push({ ask: ask, index: index });
        }
      });
      if (hits.length > before) calls += 1;
    });
    $('hist-call').hidden = !onlyCall;
    $('hist-count').textContent = counted(hits.length, 'question') + ' in ' + counted(calls, 'call');
    $('hist-list').textContent = '';
    if (!hits.length) {
      $('hist-list').appendChild(el('p', 'hist-none', asks.length ? 'Nothing matches.'
        : 'Nothing recorded yet. Every new ask appears here; text-wall-breaker history import ' +
          'adds the ones in Claude Code\u2019s transcripts.'));
    }
    shown = 0;
    more();
  }
  function choices(select, key) {
    var counts = {}, chosen = select.value;
    while (select.options.length > 1) select.remove(1);
    asks.forEach(function (ask) { counts[ask[key]] = (counts[ask[key]] || 0) + 1; });
    Object.keys(counts).sort(function (a, b) { return counts[b] - counts[a]; })
      .forEach(function (name) {
        var option = el('option', '', (name || '(no name)') + ' (' + counts[name] + ')');
        // Marked, so that an empty name differs from the first entry, which stands for all.
        option.value = '=' + name;
        select.appendChild(option);
      });
    select.value = chosen;
    if (select.selectedIndex < 0) select.selectedIndex = 0;
  }
  function fillChoices() {
    choices($('hist-project'), 'project');
    choices($('hist-outcome'), 'outcome');
  }

  ['hist-find', 'hist-project', 'hist-outcome'].forEach(function (id) {
    $(id).addEventListener('input', function () { onlyCall = null; filter(); });
  });
  $('hist-all').addEventListener('click', function () { onlyCall = null; filter(); });
  $('hist-more').addEventListener('click', more);
  $('twb-theme').addEventListener('click', function () {
    var root = document.documentElement;
    var dark = root.dataset.theme ? root.dataset.theme === 'dark'
      : matchMedia('(prefers-color-scheme: dark)').matches;
    root.dataset.theme = dark ? 'light' : 'dark';
    try { localStorage.setItem(THEME_KEY, root.dataset.theme); } catch (e) { /* still applied */ }
    post('theme', root.dataset.theme).catch(problem);
  });
  get('/asks?').then(function (response) { return response.json(); }).then(function (loaded) {
    asks = loaded;
    fillChoices();
    filter();
  }).catch(problem);
}());
