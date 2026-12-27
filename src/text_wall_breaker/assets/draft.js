// Keeps what the user entered in this tab, so that reloading the page does not lose it.
// `page` names the page: a reused tab loads another question under the same address, and
// that one must not start with these answers.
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
