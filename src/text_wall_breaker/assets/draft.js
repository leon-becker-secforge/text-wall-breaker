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
