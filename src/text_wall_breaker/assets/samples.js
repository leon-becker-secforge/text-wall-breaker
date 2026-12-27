(function () {
  // Options with a sample (page.py's _render_options): as many columns as fit without
  // cutting a line of any sample, three at most. Measured, not guessed from line lengths:
  // it depends on the window, the font and the scrollbars. One column is the stylesheet's
  // default, so a sample too wide for the page scrolls inside its own card.
  var MAX_COLUMNS = 3;
  var MIN_COLUMN_PX = 260;
  function fits(boxes) {
    return boxes.every(function (box) { return box.scrollWidth <= box.clientWidth; });
  }
  function wire(list) {
    var samples = list.querySelectorAll('.twb-option-sample');
    var boxes = Array.prototype.slice.call(list.querySelectorAll(
      '.twb-option-sample :is(pre.code-block, .twb-diff, .table-wrap)'));
    var most = Math.min(MAX_COLUMNS, samples.length);
    var width = 0;
    // Also fires when a wizard step is first shown; a hidden list has no width to measure.
    new ResizeObserver(function () {
      if (list.clientWidth === 0 || list.clientWidth === width) return;
      width = list.clientWidth;
      for (var n = most; n > 1; n--) {
        list.style.setProperty('--twb-sample-columns', n);
        if (width / n >= MIN_COLUMN_PX && fits(boxes)) return;
      }
      list.style.setProperty('--twb-sample-columns', 1);
    }).observe(list);
  }
  Array.prototype.forEach.call(document.querySelectorAll('.twb-options-samples'), wire);
})();
