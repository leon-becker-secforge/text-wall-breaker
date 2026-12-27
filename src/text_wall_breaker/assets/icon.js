// The tab icon: a brick wall that shows where the page stands, so the tab bar says it
// without switching to the tab. __ICONS__ maps each stage to its picture (page.py).
window.twbStage = function (stage) {
  document.getElementById('twb-icon').href = __ICONS__[stage];
};
