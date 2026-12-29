// Turns a deck's slides: Back, Next, the arrow keys, and a click on a segment for any slide.
// Acknowledge is the primary button only on the last slide, before that it is Next.
(function () {
  var slides = Array.prototype.slice.call(document.querySelectorAll('.deck-slide'));
  var segments = Array.prototype.slice.call(document.querySelectorAll('.twb-seg'));
  var label = document.getElementById('twb-deck-progress-label');
  var back = document.getElementById('twb-back');
  var next = document.getElementById('twb-next');
  var ack = document.getElementById('twb-ack');
  var index = 0;
  function show(target) {
    if (target < 0 || target >= slides.length) return;
    slides[index].classList.remove('is-active');
    segments[index].classList.remove('twb-seg-cur');
    segments[index].removeAttribute('aria-current');
    index = target;
    slides[index].classList.add('is-active');
    segments[index].classList.add('twb-seg-cur', 'twb-seg-done');
    segments[index].setAttribute('aria-current', 'step');
    label.textContent = 'Slide ' + (index + 1) + ' of ' + slides.length;
    if (!next) return;
    var last = index === slides.length - 1;
    var pressed = document.activeElement;
    back.disabled = index === 0;
    next.disabled = last;
    // A disabled button that keeps the focus swallows the arrow keys. The segment takes it,
    // not another button: a second Enter would turn back, or acknowledge unread.
    if (pressed && pressed.disabled) segments[index].focus({ preventScroll: true });
    if (ack) ack.classList.toggle('twb-later', !last);
  }
  segments.forEach(function (segment, i) {
    segment.addEventListener('click', function () { show(i); });
  });
  if (next) {
    back.addEventListener('click', function () { show(index - 1); });
    next.addEventListener('click', function () { show(index + 1); });
  }
  document.addEventListener('keydown', function (event) {
    if (event.target.matches('input, textarea, [contenteditable]')) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === 'ArrowRight') show(index + 1);
    if (event.key === 'ArrowLeft') show(index - 1);
  });
}());
