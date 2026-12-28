// Keeps what the user entered in this tab, so that reloading the page does not lose it.
// `page` is the page's generation: a reused tab loads another question under the same address,
// and that one must not start with these answers. The browser keeps each port apart by itself,
// so the address, which holds the token, stays out of the storage.
window.twbDraft = function (page) {
  var KEY = 'twb-draft';
  return {
    load: function () {
      try {
        var kept = JSON.parse(sessionStorage.getItem(KEY));
        return kept && kept.page === page ? kept.data : null;
      } catch (e) { return null; }
    },
    save: function (data) {
      try { sessionStorage.setItem(KEY, JSON.stringify({ page: page, data: data })); }
      catch (e) { /* storage refused: a reload starts empty */ }
    },
    clear: function () {
      try { sessionStorage.removeItem(KEY); } catch (e) { /* nothing was kept */ }
    }
  };
};

// What keeps a pick on a later version of the page, whose options the agent replaced: an
// option is the same if its id is, and one whose id is only its position (data-numbered)
// only if its label is the same too. The rule of advice.still_offered on the server.
window.twbPicks = {
  // What to keep beside the picked ids.
  note: function () {
    var all = {};
    document.querySelectorAll('input[data-option-id]').forEach(function (i) {
      all[i.dataset.optionId] = { label: i.dataset.label, numbered: 'numbered' in i.dataset };
    });
    return all;
  },
  // The `ids` picked under `note` whose options this page still has.
  still: function (ids, note) {
    var now = window.twbPicks.note();
    return ids.filter(function (id) {
      var was = note[id], is = now[id];
      return !!was && !!is && (!(was.numbered || is.numbered) || was.label === is.label);
    });
  }
};
