// Parent dashboard: tabs, the per-subject Questions view, and printing.
(function () {
  const tabs = document.querySelectorAll('.tab');
  const questions = document.getElementById('questions');
  const allowedTypes = questions ? JSON.parse(questions.dataset.subjectTypes || '{}') : {};
  const remember = (key, value) => { try { sessionStorage.setItem(key, value); } catch (e) { /* ignore */ } };
  const recall = (key) => { try { return sessionStorage.getItem(key); } catch (e) { return null; } };

  // Show only what belongs to one subject ("all" shows everything).
  function filterQuestions(subject) {
    remember('lg-subject', subject);
    const all = subject === 'all';
    questions.querySelectorAll('[data-subjects]').forEach((node) => {
      node.hidden = !all && !node.dataset.subjects.split(' ').includes(subject);
    });
    questions.querySelectorAll('[data-open-for]').forEach((node) => {
      node.open = !all && node.dataset.openFor.split(' ').includes(subject);
    });
    questions.querySelectorAll('[data-subject-filter]').forEach((b) => {
      b.classList.toggle('active', b.dataset.subjectFilter === subject);
    });
    questions.querySelectorAll('.subject-field').forEach((label) => {
      const select = label.querySelector('select');
      const has = [...select.options].some((o) => o.value === subject);
      if (!all && has) select.value = subject;
      label.hidden = !all && has;
    });
    const typeSelect = questions.querySelector('select[name="qtype"]');
    if (typeSelect) {
      const ok = all ? null : allowedTypes[subject] || [];
      [...typeSelect.options].forEach((o) => { o.hidden = ok !== null && !ok.includes(o.value); });
      if (ok && !ok.includes(typeSelect.value)) typeSelect.value = ok[0];
    }
    const title = document.getElementById('questions-title');
    title.textContent = all ? 'All questions' : subject.charAt(0).toUpperCase() + subject.slice(1) + ' questions';
  }

  function open(target) {
    let [id, subject] = target.split('/');
    if (!document.getElementById(id)) id = 'today';
    tabs.forEach((t) => { t.hidden = t.id !== id; });
    const navId = id === 'questions' ? 'missions' : id;  // Questions lives under Missions
    document.querySelectorAll('nav.tabs [data-tab]').forEach((b) => {
      b.classList.toggle('secondary', b.dataset.tab !== navId);
    });
    if (id === 'questions') {
      subject = subject || recall('lg-subject') || 'all';
      filterQuestions(subject);
      history.replaceState(null, '', '#questions/' + subject);
    } else {
      history.replaceState(null, '', '#' + id);
    }
    window.scrollTo(0, 0);
  }

  document.querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => open(b.dataset.tab)));
  document.querySelectorAll('[data-open-questions]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.openQuestions)));
  document.querySelectorAll('[data-subject-filter]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.subjectFilter)));
  const printButton = document.getElementById('print-report');
  if (printButton) printButton.addEventListener('click', () => window.print());
  open(location.hash.slice(1) || 'today');
})();
