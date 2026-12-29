// Enlarges an image of the page, by a click or from the keyboard. Not one in review's
// rendered file, where a click on a block comments on it.
(function () {
  var lightbox = document.getElementById('twb-lightbox');
  var shown = document.getElementById('twb-lightbox-img');
  var opener = null;
  function open(img) {
    opener = img;
    shown.src = img.src;
    shown.alt = img.alt;
    lightbox.hidden = false;
  }
  function close() {
    lightbox.hidden = true;
    shown.src = '';
    if (opener) opener.focus({ preventScroll: true });
    opener = null;
  }
  document.querySelectorAll('main img').forEach(function (img) {
    if (img.closest('.twb-rendered')) return;
    img.tabIndex = 0;
    img.setAttribute('role', 'button');
    img.setAttribute('aria-label', 'Enlarge image' + (img.alt ? ': ' + img.alt : ''));
    img.addEventListener('click', function (event) {
      event.stopPropagation();
      open(img);
    });
    img.addEventListener('keydown', function (event) {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      event.stopPropagation();
      open(img);
    });
  });
  lightbox.addEventListener('click', close);
  document.addEventListener('keydown', function (event) {
    if (lightbox.hidden || event.key !== 'Escape') return;
    // First, and alone: on a review page Escape also drops the open comment.
    event.stopImmediatePropagation();
    close();
  }, true);
}());
