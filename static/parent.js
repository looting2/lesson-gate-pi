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
    remember('lg-tab', id);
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
    // growing text boxes on the tab just shown can be measured now
    document.querySelectorAll('textarea[data-grow]').forEach((b) => b.dispatchEvent(new Event('input')));
  }

  document.querySelectorAll('[data-tab]').forEach((b) => b.addEventListener('click', () => open(b.dataset.tab)));
  document.querySelectorAll('[data-open-questions]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.openQuestions)));
  document.querySelectorAll('[data-subject-filter]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.subjectFilter)));
  // Claude manager chat, one per subject. The reply comes from the Pi, which runs Claude with tools.
  document.querySelectorAll('[data-manager]').forEach((panel) => {
    const subject = panel.dataset.manager;
    const log = panel.querySelector('.chat-log');
    const form = panel.querySelector('.chat-form');
    const box = form.querySelector('textarea');
    const send = form.querySelector('button[type="submit"]');
    const add = (role, text) => {
      const div = document.createElement('div');
      div.className = 'msg ' + role;
      div.textContent = text;
      log.appendChild(div);
      log.scrollTop = log.scrollHeight;
      return div;
    };
    log.scrollTop = log.scrollHeight;
    async function ask(text) {
      if (!text.trim()) return;
      add('user', text);
      box.value = ''; box.dispatchEvent(new Event('input'));  // shrink back
      send.disabled = true;
      const waiting = add('assistant pending', 'Thinking…');
      try {
        const response = await fetch('/parent/manager/' + subject, {
          method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': questions.dataset.csrf},
          body: JSON.stringify({message: text}),
        });
        const data = await response.json();
        waiting.remove();
        if (!response.ok) { add('assistant error', data.detail || 'Something went wrong.'); return; }
        if (data.activity && data.activity.length) add('activity', data.activity.join(' · '));
        add('assistant', data.reply);
        panel.querySelectorAll('.spend').forEach((s) => { s.textContent = '$' + Number(data.spend).toFixed(2); });
        const newDrafts = Number(data.drafts || 0) - Number(panel.dataset.drafts || 0);
        const newSuggestions = Number(data.suggestions || 0) - Number(panel.dataset.suggestions || 0);
        if (subject === 'home') {  // the Today tab's Claude: drafts wait on the subjects' Questions pages
          panel.dataset.drafts = data.drafts;
          if (newDrafts > 0) add('done', '✓ ' + newDrafts + ' new question' + (newDrafts === 1 ? '' : 's') +
            ' to review: Missions > a subject\'s Questions button.');
          if (newSuggestions > 0) {
            add('done', '✓ A change to approve. Showing it now…');
            setTimeout(() => location.reload(), 1500);
          }
        } else if (newDrafts > 0 || newSuggestions > 0) {
          const parts = [];
          if (newDrafts > 0) parts.push(newDrafts + ' new question' + (newDrafts === 1 ? '' : 's') + ' to review');
          if (newSuggestions > 0) parts.push('a suggestion to look at');
          add('done', '✓ Claude finished: ' + parts.join(' and ') + '. Showing them now…');
          remember('lg-scroll-review', newDrafts > 0 ? '1' : '');
          setTimeout(() => location.reload(), 1500);
        }
      } catch (e) {
        waiting.remove();
        add('assistant error', 'Could not reach Lesson Gate.');
      } finally {
        send.disabled = false;
      }
    }
    form.addEventListener('submit', (e) => { e.preventDefault(); ask(box.value); });
    box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); ask(box.value); } });
    panel.querySelectorAll('[data-ask]').forEach((b) => b.addEventListener('click', () => ask(b.dataset.ask)));
    panel.querySelectorAll('[data-fill]').forEach((b) => b.addEventListener('click', () => { box.value = b.dataset.fill; box.focus(); }));
  });

  // Screenshot of the Pi's monitor, fetched fresh each time and never stored on the Pi.
  const shotButton = document.getElementById('take-screenshot');
  if (shotButton) {
    const img = document.getElementById('screen-image');
    const save = document.getElementById('screen-save');
    const status = document.getElementById('screen-status');
    let lastUrl = null;
    shotButton.addEventListener('click', async () => {
      shotButton.disabled = true;
      status.textContent = 'Taking a screenshot…';
      try {
        const response = await fetch('/parent/screen.png?t=' + Date.now(), {cache: 'no-store'});
        if (!response.ok) {
          let detail = 'The screenshot failed.';
          try { detail = (await response.json()).detail || detail; } catch (e) { /* ignore */ }
          status.textContent = detail;
          return;
        }
        if (lastUrl) URL.revokeObjectURL(lastUrl);
        lastUrl = URL.createObjectURL(await response.blob());
        const when = new Date();
        img.src = lastUrl;
        img.hidden = false;
        save.href = lastUrl;
        save.download = 'lesson-gate-screen-' + when.toISOString().slice(0, 16).replace(':', '') + '.png';
        save.hidden = false;
        status.textContent = 'Taken at ' + when.toLocaleTimeString() + '.';
      } catch (e) {
        status.textContent = 'Could not reach Lesson Gate.';
      } finally {
        shotButton.disabled = false;
      }
    });
  }

  // Gaming PC: show that the test is running, and bring the result into view afterwards.
  document.querySelectorAll('.pc-test-form').forEach((form) => form.addEventListener('submit', () => {
    const button = form.querySelector('button');
    button.disabled = true;
    button.textContent = 'Testing… (up to 10 seconds)';
  }));
  const testResult = document.getElementById('pc-test-result');
  if (testResult) testResult.scrollIntoView({block: 'center'});

  // Claude forms can take up to a minute: show that Claude is working, with a timer.
  document.querySelectorAll('.claude-form').forEach((form) => form.addEventListener('submit', () => {
    const optional = form.dataset.claudeIf;
    if (optional && !form.querySelector(`[name="${optional}"]`).checked) return;  // e.g. spelling without Claude
    const button = form.querySelector('button:not([type="button"])');
    const started = Date.now();
    button.disabled = true;
    const tick = () => { button.textContent = 'Claude is working… ' + Math.round((Date.now() - started) / 1000) + 's'; };
    tick();
    setInterval(tick, 1000);
    const note = document.createElement('p');
    note.className = 'hintline';
    note.textContent = 'This can take up to a minute. The page will update by itself when Claude is done.';
    button.after(note);
  }));

  const sample = document.getElementById('voice-sample');
  if (sample) sample.addEventListener('click', () => {
    // Play what is selected right now, even if it hasn't been saved yet.
    const form = sample.closest('article').querySelector('form[action="/parent/voice"]');
    const query = new URLSearchParams({voice: form.voice.value, speed: form.speed.value, t: Date.now()});
    new Audio('/parent/voice/sample.wav?' + query).play().catch(() => { sample.textContent = 'No voice available'; });
  });

  // "Write one yourself": show an example of the picture details for the chosen picture type.
  document.querySelectorAll('.picture-fields').forEach((box) => {
    const select = box.querySelector('[name="picture_type"]');
    const input = box.querySelector('[name="picture_text"]');
    const example = box.querySelector('.picture-example');
    const examples = JSON.parse(input.dataset.examples || '{}');
    const update = () => {
      example.textContent = select.value ? 'Example: ' + examples[select.value] : '';
      input.placeholder = select.value ? examples[select.value] : '';
    };
    select.addEventListener('change', update);
    update();
  });

  const printButton = document.getElementById('print-report');
  if (printButton) printButton.addEventListener('click', () => window.print());
  open(location.hash.slice(1) || recall('lg-tab') || 'today');

  // After a button that reloads the page (Retire, Delete, Approve, Save...), come back to the same place,
  // with the same sections open, instead of the top of the page. The question it was on (or the one next to
  // it, after a delete) is put back at the same height on the screen, even as pictures above it load.
  const detailsKey = (d) => [d.className, d.dataset.subjects || '',
    (d.querySelector('summary') || {}).textContent || ''].join('|').replace(/\d+/g, '#').replace(/\s+/g, ' ');
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (event.defaultPrevented || (form.method || '').toLowerCase() !== 'post' || form.classList.contains('claude-form')) return;
    const openState = {};
    document.querySelectorAll('details').forEach((d) => { openState[detailsKey(d)] = d.open; });
    const item = form.closest('[data-anchor]');
    const anchors = item ? [item, item.nextElementSibling, item.previousElementSibling]
      .filter((n) => n && n.dataset && n.dataset.anchor)
      .map((n) => ({id: n.dataset.anchor, top: n.getBoundingClientRect().top})) : [];
    remember('lg-return', JSON.stringify({at: Date.now(), tab: location.hash, y: window.scrollY, open: openState, anchors}));
  });
  let back = null;
  try { back = JSON.parse(recall('lg-return') || 'null'); } catch (e) { back = null; }
  remember('lg-return', '');
  if (back && Date.now() - back.at < 60000 && back.tab.split('/')[0] === location.hash.split('/')[0]) {
    document.querySelectorAll('details').forEach((d) => {
      const key = detailsKey(d);
      if (key in back.open) d.open = back.open[key];
    });
    const place = () => {
      for (const a of back.anchors || []) {
        const node = document.querySelector('[data-anchor="' + a.id + '"]');
        if (node && node.offsetParent !== null) {
          window.scrollBy(0, node.getBoundingClientRect().top - a.top);
          return;
        }
      }
      window.scrollTo(0, back.y);
    };
    place();
    window.addEventListener('load', place, {once: true});  // again once every picture above has loaded
  }

  // After Claude finishes (form or chat), scroll to the newest draft set and highlight it.
  if (document.body.dataset.scrollReview || recall('lg-scroll-review') === '1') {
    remember('lg-scroll-review', '');
    const review = [...document.querySelectorAll('.review-card')].find((card) => !card.hidden);
    if (review) {
      review.classList.add('fresh');
      review.scrollIntoView({block: 'start', behavior: 'smooth'});
    }
  }
})();

// Updates card: while an update runs, check every few seconds and reload when it's done. Lesson Gate restarts
// in the middle, so failed checks are expected for a moment.
(() => {
  const card = document.querySelector('[data-update-busy]');
  if (!card) return;
  let wasBusy = true;
  setInterval(async () => {
    try {
      const reply = await fetch('/parent/update/status', {cache: 'no-store'});
      if (!reply.ok) return;
      const data = await reply.json();
      if (wasBusy && !data.busy) window.location.reload();
      wasBusy = data.busy;
    } catch (e) { /* Lesson Gate is restarting */ }
  }, 4000);
})();

// Text boxes marked data-grow get taller as you type or paste (up to most of the window), so a whole
// newsletter stays readable.
// A box on a hidden tab can't be measured, so it is left at its normal size until it is shown or used.
document.querySelectorAll('textarea[data-grow]').forEach((box) => {
  const fit = () => {
    if (!box.offsetParent) return;
    box.style.height = 'auto';  // its rows size, so it never gets smaller than that
    box.style.height = Math.min(box.scrollHeight + 2, Math.round(window.innerHeight * 0.6)) + 'px';
  };
  box.addEventListener('input', fit);
  box.addEventListener('focus', fit);
  fit();
});
