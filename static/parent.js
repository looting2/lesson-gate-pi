// Parent dashboard: tab switching and printing.
(function () {
  const tabs = document.querySelectorAll('.tab');
  function open(id) {
    if (!document.getElementById(id)) id = 'today';
    tabs.forEach((t) => { t.hidden = t.id !== id; });
    document.querySelectorAll('[data-tab]').forEach((b) => {
      b.classList.toggle('secondary', b.dataset.tab !== id);
    });
    history.replaceState(null, '', '#' + id);
  }
  document.querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => open(b.dataset.tab)));
  const printButton = document.getElementById('print-report');
  if (printButton) printButton.addEventListener('click', () => window.print());
  open(location.hash.slice(1) || 'today');
})();
