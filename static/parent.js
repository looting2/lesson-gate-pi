// Parent dashboard: tabs, the per-subject Questions view, the Review inbox, and printing.
(function () {
  const tabs = document.querySelectorAll('.tab');
  const questions = document.getElementById('questions');
  const review = document.getElementById('review');
  const allowedTypes = questions ? JSON.parse(questions.dataset.subjectTypes || '{}') : {};
  const csrfToken = document.body.dataset.csrf || (questions && questions.dataset.csrf) || '';
  const remember = (key, value) => { try { sessionStorage.setItem(key, value); } catch (e) { /* ignore */ } };
  const recall = (key) => { try { return sessionStorage.getItem(key); } catch (e) { return null; } };
  const capital = (word) => word.charAt(0).toUpperCase() + word.slice(1);
  // Today's Claude chat, and the dock it slides into on the other pages (Ctrl/Cmd+J). A marker keeps its place on Today.
  const homeChat = document.getElementById('home-claude');
  const dock = document.getElementById('claude-dock');
  const chatPlace = document.createComment(' Claude chat ');
  if (homeChat) homeChat.before(chatPlace);

  // Show only what belongs to one subject inside one page ("all" shows everything except what is marked
  // data-not-all, like each subject's Claude manager). Used by Questions and by Review.
  function filterSubjects(page, subject) {
    const all = subject === 'all';
    page.querySelectorAll('[data-subjects]').forEach((node) => {
      node.hidden = all ? node.hasAttribute('data-not-all') : !node.dataset.subjects.split(' ').includes(subject);
    });
  }

  // Questions: one subject's page, with its own Claude manager and the right ways to add questions open.
  function filterQuestions(subject, keep = true) {
    if (keep) remember('lg-subject', subject);
    const all = subject === 'all';
    filterSubjects(questions, subject);
    questions.querySelectorAll('[data-open-for]').forEach((node) => {
      node.open = !all && node.dataset.openFor.split(' ').includes(subject);
    });
    questions.querySelectorAll('[data-subject-filter]').forEach((b) => {
      b.classList.toggle('active', b.dataset.subjectFilter === subject);
      b.setAttribute('aria-pressed', String(b.dataset.subjectFilter === subject));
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

  // Review: the chips show one subject's draft sets and suggestions. Not remembered: Review always opens on all,
  // unless the link names a subject (#review/math).
  function filterReview(subject) {
    if (![...review.querySelectorAll('[data-review-filter]')].some((b) => b.dataset.reviewFilter === subject)) subject = 'all';
    filterSubjects(review, subject);
    review.querySelectorAll('[data-review-filter]').forEach((b) => {
      b.classList.toggle('active', b.dataset.reviewFilter === subject);
      b.setAttribute('aria-pressed', String(b.dataset.reviewFilter === subject));
    });
    const waiting = [...review.querySelectorAll(':scope > [data-subjects]')];
    review.querySelector('.rv-none').hidden = !waiting.length || waiting.some((n) => !n.hidden);
    return subject;
  }

  // Old names for pages the redesign renames. An old name only counts once its new page exists, so links and
  // remembered tabs keep working through every stage.
  const ALIASES = {settings: 'kiosk', services: 'websites', skills: 'progress', reports: 'progress', history: 'activity',
    drafts: 'review'};
  // Sidebar pages that aren't built yet: until they are, their item opens the page that holds their content now.
  // (None left: Progress and Activity are real pages since the old Weekly report, Skills and History merged.)
  const STAND_INS = {};
  // The sidebar item that stands for a page with no item of its own (none left either).
  const NAV_OF = {};
  const isTab = (id) => [...tabs].some((t) => t.id === id);
  let current = {id: null, nav: null};

  // The page an address means: a page, an old name for one, or something on a page (then scrolled to).
  // Anything else is Today. (Today's chat is still Today's while it's in the dock.)
  function resolve(name) {
    if (isTab(name)) return {id: name, spot: null};
    if (isTab(ALIASES[name])) return {id: ALIASES[name], spot: document.getElementById(name)};
    const spot = name ? document.getElementById(name) : null;
    const page = spot && (spot.closest('.tab') || (dock.contains(spot) ? document.getElementById('today') : null));
    return page ? {id: page.id, spot} : {id: 'today', spot: null};
  }

  // The Questions subject whose page shows something: the one open now if it's there, else its first subject.
  function subjectShowing(node) {
    const holder = node.closest('[data-subjects]');
    if (!holder) return null;
    const list = holder.dataset.subjects.split(' ').filter(Boolean);
    const now = recall('lg-subject');
    if (list.includes(now)) return now;
    return list.includes('all') ? 'all' : list[0] || null;
  }

  // Bring something on the open page into view: open the sections folded around it, scroll to it and briefly
  // outline it. False when it can't be shown (hidden for this subject, say).
  function showSpot(node, flash) {
    for (let d = node.closest('details'); d; d = d.parentElement && d.parentElement.closest('details')) d.open = true;
    if (!node.getClientRects().length) return false;
    node.scrollIntoView({block: node.offsetHeight > 160 ? 'start' : 'center'});
    if (flash) {
      node.classList.remove('cmd-flash');
      void node.offsetWidth;  // restart the outline if it's still showing
      node.classList.add('cmd-flash');
      setTimeout(() => node.classList.remove('cmd-flash'), 1800);
    }
    return true;
  }

  // Where this page is, under the title: "Setup › Games", "Learning › Questions › Math". None on Today.
  const crumbs = document.getElementById('crumbs');
  function setCrumbs(nav, subject) {
    const item = document.querySelector('nav.tabs [data-tab="' + nav + '"]');
    crumbs.hidden = !item || nav === 'today';
    if (crumbs.hidden) return;
    let group = item.previousElementSibling;
    while (group && !group.classList.contains('nav-group')) group = group.previousElementSibling;
    const parts = group ? [{text: group.textContent.trim()}] : [];
    const label = item.querySelector('.nav-label').textContent;
    if (subject && subject !== 'all') {
      parts.push({text: label, tab: nav + '/all'}, {text: capital(subject)});
    } else {
      parts.push({text: label});
    }
    crumbs.querySelector('ol').replaceChildren(...parts.map((part, i) => {
      const li = document.createElement('li');
      if (part.tab) {
        const a = document.createElement('a');
        a.href = '#' + part.tab;
        a.dataset.tab = part.tab;
        a.textContent = part.text;
        li.append(a);
      } else {
        li.textContent = part.text;
      }
      if (i === parts.length - 1) li.setAttribute('aria-current', 'page');
      return li;
    }));
  }

  // Mark the sidebar (and the phone's bottom bar) item for this page, and name the page in the top bar.
  const pageDate = document.getElementById('page-date');
  const todayLabel = pageDate.textContent;
  function markNav(nav) {
    current.nav = nav;
    document.querySelectorAll('nav.tabs [data-tab], .bottombar [data-tab]').forEach((b) => {
      const on = b.dataset.tab === nav;
      b.classList.toggle('active', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    const item = document.querySelector('nav.tabs [data-tab="' + nav + '"] .nav-label');
    const name = item ? item.textContent : 'Today';
    document.getElementById('page-title').textContent = name;
    // beside the title: today's date on Today, a page's own line elsewhere (School: "Week of Mon Nov 30")
    const page = document.getElementById(nav);
    const subtitle = nav === 'today' ? todayLabel : (page && page.dataset.subtitle) || '';
    pageDate.textContent = subtitle;
    pageDate.hidden = !subtitle;
    document.title = name + ' · Lesson Gate';
  }

  function open(target) {
    let [name, subject] = (target || '').split('/');
    let nav = null;
    let page = null;  // the name the address shows and the tab remembered, when it isn't the page's own
    if (!isTab(name) && !isTab(ALIASES[name]) && STAND_INS[name]) {
      nav = page = name;  // a stand-in keeps its own name (#progress, not #reports), so a reload comes back to it
      name = STAND_INS[name];
    }
    const {id, spot} = resolve(name);  // resolved first, so only a real page (or sidebar item) is remembered
    if (id === 'questions' && spot && !subject) subject = subjectShowing(spot);  // e.g. #q12 opens on its subject
    // the chat goes back to its place on Today; and where the dock covers the screen (a phone), any page change
    // closes it, so the page chosen (from a link in the chat, Back, the bottom bar) is what shows
    if (id === 'today' || dock.getAttribute('aria-modal') === 'true') closeDock(false);
    nav = nav || NAV_OF[id] || id;
    page = page || id;
    remember('lg-tab', page);
    current.id = id;
    tabs.forEach((t) => { t.hidden = t.id !== id; });
    markNav(nav);
    closeDrawer();
    let address = page;
    if (id === 'questions') {
      // only a subject that has a chip counts: a stale or mistyped #questions/zzz shows all, and the subject
      // remembered from before stays as it was
      const known = (s) => s === 'all' || [...questions.querySelectorAll('[data-subject-filter]')].some((b) => b.dataset.subjectFilter === s);
      const odd = subject && !known(subject);
      if (!subject) subject = recall('lg-subject');
      if (odd || !known(subject)) subject = 'all';
      filterQuestions(subject, !odd);
      address = 'questions/' + subject;
    } else if (id === 'review') {
      subject = filterReview(subject || 'all');
      if (subject !== 'all') address = 'review/' + subject;
    }
    history.replaceState(null, '', '#' + address);
    setCrumbs(nav, subject);
    if (!(spot && showSpot(spot, true))) window.scrollTo(0, 0);
    // growing text boxes on the tab just shown can be measured now
    document.querySelectorAll('textarea[data-grow]').forEach((b) => b.dispatchEvent(new Event('input')));
  }

  // Phone and tablet: the sidebar slides in as a drawer.
  const shell = document.body;
  const menuButtons = document.querySelectorAll('.menu-btn, .more-btn');
  function closeDrawer() {
    if (!shell.classList.contains('drawer-open')) return;
    shell.classList.remove('drawer-open');
    document.querySelector('.scrim').hidden = true;
    menuButtons.forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
  function openDrawer() {
    shell.classList.add('drawer-open');
    document.querySelector('.scrim').hidden = false;
    menuButtons.forEach((b) => b.setAttribute('aria-expanded', 'true'));
    const first = document.querySelector('nav.tabs .active') || document.querySelector('nav.tabs a');
    if (first) first.focus();
  }
  menuButtons.forEach((b) => b.addEventListener('click', openDrawer));
  document.querySelector('.scrim').addEventListener('click', closeDrawer);
  document.querySelector('.drawer-close').addEventListener('click', closeDrawer);
  // The drawer is only a phone thing: turning the phone or widening the window closes it (and its dimming).
  const phoneWidth = window.matchMedia('(max-width: 759px)');
  phoneWidth.addEventListener('change', () => { if (!phoneWidth.matches) closeDrawer(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });

  // Any [data-tab] link or button opens its page. A plain click stays on this page (with a history entry, so Back
  // works); Ctrl/Cmd-click or a middle click still opens the link in a new tab.
  document.addEventListener('click', (e) => {
    const link = e.target.closest('[data-tab]');
    if (!link || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (link.tagName === 'A' && location.hash !== link.hash) history.pushState(null, '', link.hash);
    open(link.dataset.tab);
  });
  document.querySelectorAll('[data-open-questions]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.openQuestions)));
  document.querySelectorAll('[data-subject-filter]').forEach((b) =>
    b.addEventListener('click', () => open('questions/' + b.dataset.subjectFilter)));
  document.querySelectorAll('[data-review-filter]').forEach((b) =>
    b.addEventListener('click', () => open('review/' + b.dataset.reviewFilter)));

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
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken},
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
        if (subject === 'home') {  // the Today tab's Claude: drafts wait in Review
          panel.dataset.drafts = data.drafts;
          if (newDrafts > 0) {
            const note = add('done', '✓ New drafts are waiting in Review (' + Number(data.drafts) + ').');
            const link = document.createElement('a');
            link.href = '#review';
            link.dataset.tab = 'review';
            link.textContent = 'Open Review →';
            note.append(' ', link);
          }
          if (newSuggestions > 0) {
            add('done', '✓ A change to approve. Showing it now…');
            // come back to Today's "Suggested changes", wherever the page was
            setTimeout(() => { history.replaceState(null, '', '#home-suggestions'); location.reload(); }, 1500);
          }
        } else if (newDrafts > 0 || newSuggestions > 0) {
          // a subject manager's drafts and retire ideas wait in Review: go there (this subject's chip), and
          // bring the newest draft set into view
          const parts = [];
          if (newDrafts > 0) parts.push(newDrafts + ' new question' + (newDrafts === 1 ? '' : 's') + ' to review');
          if (newSuggestions > 0) parts.push('a suggestion to look at');
          add('done', '✓ Claude finished: ' + parts.join(' and ') + '. Opening Review…');
          remember('lg-scroll-review', newDrafts > 0 ? '1' : '');
          remember('lg-tab', 'review');
          setTimeout(() => { history.replaceState(null, '', '#review/' + subject); location.reload(); }, 1500);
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

  // Colours: Auto follows the device; Light or Dark sticks (a cookie, so the server draws the page in it).
  document.querySelectorAll('[data-theme-set]').forEach((b) => b.addEventListener('click', () => {
    const theme = b.dataset.themeSet;
    document.documentElement.dataset.theme = theme;
    document.cookie = 'lg_theme=' + theme + '; Max-Age=31536000; Path=/; SameSite=Lax';
    document.querySelectorAll('[data-theme-set]').forEach((x) => x.setAttribute('aria-pressed', String(x === b)));
  }));

  // Messages after a change float over the page: "done" ones fade after a few seconds of being seen (the clock
  // waits while the page is in the background, and while the pointer or focus is on the message); problems stay
  // until closed.
  document.querySelectorAll('.toasts .notice').forEach((note) => {
    const close = () => { note.classList.add('leaving'); setTimeout(() => note.remove(), 200); };
    note.querySelector('.toast-close').addEventListener('click', close);
    if (!note.classList.contains('flash')) return;
    let timer = null;
    let held = false;
    const start = () => {
      clearTimeout(timer);
      if (!held && document.visibilityState === 'visible') timer = setTimeout(close, 6000);
    };
    const hold = () => { held = true; clearTimeout(timer); };
    const release = () => { held = false; start(); };
    note.addEventListener('mouseenter', hold);
    note.addEventListener('mouseleave', release);
    note.addEventListener('focusin', hold);
    note.addEventListener('focusout', release);
    document.addEventListener('visibilitychange', start);
    start();
  });

  // Forms with data-confirm ask first, in a dialog. Yes sends the form again with the same button (so its
  // name/value, the scroll-restore and the busy-button code all still run).
  const confirmBox = document.getElementById('confirm');
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (!form.dataset || !form.dataset.confirm) return;
    if (form.dataset.confirmed) { delete form.dataset.confirmed; return; }
    e.preventDefault();
    e.stopPropagation();  // before any other submit code sees it
    const submitter = e.submitter && e.submitter.form === form ? e.submitter : null;
    const ok = document.getElementById('confirm-ok');
    document.getElementById('confirm-text').textContent = form.dataset.confirm;
    ok.textContent = (submitter && submitter.textContent.trim()) || 'OK';
    // a Remove/Discard/Start-grounded button makes OK red too
    ok.className = submitter && [...submitter.classList].some((c) => c.startsWith('danger')) ? 'danger' : '';
    confirmBox.returnValue = '';
    confirmBox.addEventListener('close', () => {
      if (confirmBox.returnValue !== 'ok') return;
      form.dataset.confirmed = '1';
      form.requestSubmit(submitter);
    }, {once: true});
    confirmBox.showModal();
  }, true);

  // Pictures that may be missing (game art not fetched yet) are hidden instead of showing a broken image.
  document.addEventListener('error', (e) => {
    if (e.target.matches && e.target.matches('img[data-hide-on-error]')) e.target.hidden = true;
  }, true);
  document.querySelectorAll('img[data-hide-on-error]').forEach((img) => {
    if (img.complete && !img.naturalWidth) img.hidden = true;  // failed before this script ran
  });

  // Claude everywhere: on Today the chat is on the page; anywhere else Ctrl/Cmd+J (or Ask Claude) slides the same
  // chat in from the right. It is one chat, moved, never drawn twice, and it goes back when Today opens.
  const dockButton = document.getElementById('open-dock');
  let dockFrom = null;
  // Where the dock covers the whole screen (a phone), it is a dialog: the page behind it is inert, so Tab and screen
  // readers stay in the chat until it's closed. Wider, it sits beside the page, which stays usable.
  const behindDock = [document.querySelector('.shell'), document.querySelector('.bottombar')].filter(Boolean);
  function dockCovers() {
    const covers = !dock.hidden && dock.getBoundingClientRect().width >= window.innerWidth - 1;
    behindDock.forEach((node) => { node.inert = covers; });
    if (covers) { dock.setAttribute('role', 'dialog'); dock.setAttribute('aria-modal', 'true'); }
    else { dock.removeAttribute('role'); dock.removeAttribute('aria-modal'); }
  }
  window.addEventListener('resize', dockCovers);
  function openClaude(text) {
    if (!homeChat) return;
    closeDrawer();
    if (current.id === 'today') {
      homeChat.scrollIntoView({block: 'start'});
    } else if (dock.hidden) {
      dockFrom = document.activeElement;
      dock.querySelector('.dock-body').append(homeChat);
      dock.hidden = false;
      void dock.offsetWidth;  // so it slides in
      dock.classList.add('open');
      document.body.classList.add('dock-open');
      dockButton.setAttribute('aria-expanded', 'true');
      dockCovers();
    }
    const form = homeChat.querySelector('.chat-form');
    const box = form.querySelector('textarea');
    const log = homeChat.querySelector('.chat-log');
    if (text) {
      box.value = text;
      form.requestSubmit();  // the chat's own submit code sends it
    }
    box.dispatchEvent(new Event('input'));
    log.scrollTop = log.scrollHeight;
    box.focus({preventScroll: current.id !== 'today'});
  }
  function closeDock(giveFocusBack) {
    if (!dock || dock.hidden) return;
    const hadFocus = dock.contains(document.activeElement);
    dock.classList.remove('open');
    dock.hidden = true;
    document.body.classList.remove('dock-open');
    dockCovers();
    dockButton.setAttribute('aria-expanded', 'false');
    chatPlace.after(homeChat);
    if (giveFocusBack && hadFocus) {
      const back = dockFrom && dockFrom !== document.body && document.contains(dockFrom) && dockFrom.getClientRects().length
        ? dockFrom : dockButton;
      back.focus({preventScroll: true});
    }
  }
  dockButton.addEventListener('click', () => { if (dock.hidden) openClaude(); else closeDock(true); });
  document.getElementById('close-dock').addEventListener('click', () => closeDock(true));

  // "Things moved": once, until it's closed (remembered in a cookie, for this browser).
  const moved = document.getElementById('things-moved');
  if (moved) {
    document.getElementById('moved-ok').addEventListener('click', () => {
      document.cookie = 'lg_moved=1; Max-Age=31536000; Path=/; SameSite=Lax';
      moved.remove();
      document.getElementById('page-title').focus();
    });
  }

  // Search (Ctrl/Cmd+K, / or the Search button): pages (old names too), the cards on them, a few one-tap actions,
  // and what's in his lists (games, websites, star goals, school dates, questions). It is read from this page when
  // it loads and never saved, so it only offers what the server drew. Every row is built with textContent.
  // Actions press the real button on its real form (requestSubmit), so the usual checks and "Are you sure?" apply.
  // One marked data-cmd-reveal (Grounded Mode, night mode now: hard to take back) only opens it, focused, with its
  // choices showing; nothing changes until the parent presses it there.
  const search = document.getElementById('cmdk');
  const searchBox = document.getElementById('cmdk-input');
  const results = document.getElementById('cmdk-list');
  const flat = (text) => (text || '').toLowerCase().replace(/\s+/g, ' ').trim();
  const pageLabel = (id) => {
    const label = document.querySelector('nav.tabs [data-tab="' + id + '"] .nav-label');
    return label ? label.textContent : '';
  };
  const pageOf = (node) => {
    const page = node.closest('section.tab');
    return page ? pageLabel(page.id) : 'Today';
  };
  const GROUPS = [['page', 'Pages'], ['card', 'On the pages'], ['action', 'Do it now'], ['item', 'Games, websites and more'],
    ['question', 'Questions']];
  const index = [];
  const add = (entry) => {
    entry.low = flat(entry.label);
    entry.hay = [entry.low, flat(entry.keys), flat(entry.where)].join(' ');
    index.push(entry);
  };
  function go(target) {
    if (location.hash !== '#' + target) history.pushState(null, '', '#' + target);
    open(target);
  }
  // Open the page something is on (its subject, for Questions), unfold it, scroll to it and put the focus there.
  function reveal(node) {
    const page = node.closest('section.tab') || (dock.contains(node) ? document.getElementById('today') : null);
    if (!page) return;
    go(page.id === 'questions' ? 'questions/' + (subjectShowing(node) || 'all') : page.id);
    if (!showSpot(node, true)) return;
    if (!node.matches('a, button, input, select, textarea, summary, [tabindex]')) node.setAttribute('tabindex', '-1');
    node.focus({preventScroll: true});
  }
  // After an action the focus goes somewhere useful, never to the page itself: the button when it can take it, else
  // the card it is on (Take a screenshot is disabled while it works), else the page title. A form's button gets it
  // before the form is sent, so "Are you sure?" gives it back there on Cancel.
  function focusNear(button) {
    if (button.getClientRects().length && !button.disabled) { button.focus({preventScroll: true}); return; }
    const card = button.getClientRects().length && button.closest('article, .card');
    const spot = card || document.getElementById('page-title');
    if (!spot.matches('a, button, input, select, textarea, summary, [tabindex]')) spot.setAttribute('tabindex', '-1');
    spot.focus({preventScroll: true});
  }
  function act(button) {
    if (button.disabled || !document.contains(button)) return;
    if (button.hasAttribute('data-cmd-reveal')) {
      reveal((button.form && button.form.querySelector('select')) || button);  // e.g. how long, for Grounded Mode
    } else if (button.form && button.type === 'submit') {
      focusNear(button);
      button.form.requestSubmit(button);
    } else {  // a button that isn't a form's (Take a screenshot, Print)
      reveal(button);
      button.click();
      focusNear(button);
    }
  }
  document.querySelectorAll('nav.tabs a[data-tab]').forEach((a) => {
    let group = a.previousElementSibling;
    while (group && !group.classList.contains('nav-group')) group = group.previousElementSibling;
    const setup = group && /setup|system/i.test(group.textContent);
    add({type: 'page', icon: a.querySelector('use').getAttribute('href'), label: pageLabel(a.dataset.tab),
      where: group ? group.textContent.trim() : '', keys: (a.dataset.keywords || '') + (setup ? ' settings' : ''),
      run: () => { go(a.dataset.tab); document.getElementById('page-title').focus({preventScroll: true}); }});
  });
  [['Settings', 'settings', 'its cards are on the Setup and System pages'], ['Services', 'services', ''],
    ['Skills', 'skills', ''], ['Weekly report', 'reports', ''], ['History', 'history', '']].forEach(([label, old, note]) => {
    add({type: 'page', icon: '#i-compass', label, where: 'Old name, now ' + pageLabel(ALIASES[old]) + (note ? ': ' + note : ''),
      keys: 'old name', run: () => { go(old); document.getElementById('page-title').focus({preventScroll: true}); }});
  });
  document.querySelectorAll('[data-cmd]').forEach((node) => {
    const kind = node.dataset.cmdKind;
    add({type: kind ? 'item' : 'card', icon: kind ? '#i-dot' : '#i-card', label: node.dataset.cmd,
      where: (kind ? kind + ' · ' : '') + pageOf(node), keys: node.dataset.keywords, node, run: () => reveal(node)});
  });
  document.querySelectorAll('[data-cmd-action]').forEach((button) => {
    const onlyShows = button.dataset.cmdReveal;
    add({type: 'action', icon: onlyShows ? '#i-card' : '#i-bolt', label: button.dataset.cmdAction,
      where: pageOf(button) + (onlyShows ? ' · ' + onlyShows : ''), keys: button.dataset.keywords, node: button,
      run: () => act(button)});
  });
  document.querySelectorAll('#questions .bank-item').forEach((item) => {
    const line = item.querySelector('p');
    if (!line) return;
    const copy = line.cloneNode(true);
    const status = copy.querySelector('.badge');
    copy.querySelectorAll('.badge, .error').forEach((n) => n.remove());
    const [prompt, answer] = copy.textContent.split('→');
    const holder = item.closest('[data-subjects]');
    const retired = status && status.textContent.trim() !== 'approved';
    add({type: 'question', icon: '#i-questions', label: prompt.replace(/\s+/g, ' ').trim(),
      where: (retired ? 'Retired question' : 'Question') + ' · ' + capital(holder ? holder.dataset.subjects : ''),
      keys: answer || '', node: item, run: () => reveal(item)});
  });

  const PER_GROUP = {page: 16, card: 8, action: 6, item: 8, question: 8};
  let shown = [];
  let picked = 0;
  // Pages, actions and cards come in the order of their best match (Enter takes the first row); when two match
  // equally well, this order wins, so an action named like the words typed comes before a card that only lists
  // them as other words ("unlock", "screenshot"). His games, goals and questions always come after those.
  const TIE_ORDER = ['page', 'action', 'card', 'item', 'question'];
  const RANKED = ['page', 'action', 'card'];
  function find(text) {
    const words = flat(text).split(' ').filter(Boolean);
    const phrase = words.join(' ');
    const live = (e) => !(e.node && (e.node.disabled || !document.contains(e.node)));
    if (!words.length) return index.filter((e) => (e.type === 'page' && e.where !== '' && !e.where.startsWith('Old')) || (e.type === 'action' && live(e)));
    const found = [];
    index.forEach((e, order) => {
      if ((e.type === 'item' || e.type === 'question') && phrase.length < 2) return;
      // one or two letters only match the start of a word in the name ("pi" is Kiosk & Pi, not tyPIng or a keyword);
      // in longer searches a short word matches the start of any word, and longer ones match anywhere
      const fits = phrase.length < 3 ? (' ' + e.low).includes(' ' + phrase)
        : words.every((w) => (w.length < 3 ? (' ' + e.hay).includes(' ' + w) : e.hay.includes(w)));
      if (!live(e) || !fits) return;
      const score = e.low === phrase ? 0 : e.low.startsWith(phrase) ? 1 : (' ' + e.low).includes(' ' + phrase) ? 2
        : e.low.includes(phrase) ? 3 : 4;
      found.push({e, score, order});
    });
    found.sort((a, b) => a.score - b.score || a.order - b.order);
    const best = (type) => RANKED.includes(type) ? Math.min(...found.filter((f) => f.e.type === type).map((f) => f.score), 99) : 100;
    const groups = [...GROUPS].sort((a, b) => best(a[0]) - best(b[0])
      || TIE_ORDER.indexOf(a[0]) - TIE_ORDER.indexOf(b[0]));
    const out = [];
    groups.forEach(([type]) => {
      const mine = found.filter((f) => f.e.type === type);
      mine.slice(0, PER_GROUP[type]).forEach((f) => out.push(f.e));
      if (mine.length > PER_GROUP[type]) out.push({type, more: mine.length - PER_GROUP[type]});
    });
    return out;
  }
  function icon(href) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', href);
    svg.append(use);
    return svg;
  }
  function choose(i) {
    picked = i;
    results.querySelectorAll('[role=option]').forEach((li) => li.setAttribute('aria-selected', String(li.dataset.i === String(i))));
    const li = results.querySelector('[data-i="' + i + '"]');
    if (li) { searchBox.setAttribute('aria-activedescendant', li.id); li.scrollIntoView({block: 'nearest'}); }
  }
  function list() {
    const text = searchBox.value.trim();
    const rows = find(text);
    shown = rows.filter((r) => !r.more);
    shown.push({type: 'claude', icon: '#i-claude', label: text ? 'Ask Claude: “' + text + '”' : 'Ask Claude',
      where: text ? 'Sends it to the Claude chat' : 'Opens the Claude chat · Ctrl J', run: () => openClaude(text)});
    const items = [];
    let group = null;
    let n = 0;
    const heading = (label) => {
      const li = document.createElement('li');
      li.className = 'group';
      li.setAttribute('role', 'presentation');
      li.textContent = label;
      items.push(li);
    };
    if (text && !rows.length) {
      const li = document.createElement('li');
      li.className = 'empty';
      li.setAttribute('role', 'presentation');
      li.textContent = 'Nothing on the dashboard matches. Try another word, or ask Claude:';
      items.push(li);
    }
    [...rows, shown[shown.length - 1]].forEach((row) => {
      if (row.more) {
        const li = document.createElement('li');
        li.className = 'more';
        li.setAttribute('role', 'presentation');
        li.textContent = row.more + ' more: type more of the name';
        items.push(li);
        return;
      }
      const type = row.type === 'claude' ? 'claude' : row.type;
      if (type !== group && type !== 'claude') heading(GROUPS.find((g) => g[0] === type)[1]);
      if (type === 'claude' && rows.length) {
        const sep = document.createElement('li');
        sep.className = 'sep';
        sep.setAttribute('role', 'presentation');
        items.push(sep);
      }
      group = type;
      const i = n++;
      const li = document.createElement('li');
      li.setAttribute('role', 'option');
      li.id = 'cmdk-o' + i;
      li.dataset.i = String(i);
      li.className = 'cmd-' + type;
      const main = document.createElement('span');
      main.className = 'cmd-text';
      const label = document.createElement('span');
      label.className = 'cmd-label';
      label.textContent = row.label;
      main.append(label);
      if (row.where) {
        const where = document.createElement('small');
        where.textContent = row.where;
        main.append(where);
      }
      li.append(icon(row.icon), main);
      li.addEventListener('mousemove', () => { if (picked !== i) choose(i); });
      li.addEventListener('click', () => run(i));
      items.push(li);
    });
    results.replaceChildren(...items);
    choose(Math.min(picked, shown.length - 1));
  }
  function run(i) {
    const row = shown[i];
    if (!row) return;
    search.close();
    row.run();
  }
  function showSearch() {
    searchBox.value = '';
    picked = 0;
    list();
    closeDrawer();
    search.showModal();
    searchBox.focus();
  }
  document.getElementById('open-search').addEventListener('click', showSearch);
  document.addEventListener('keydown', (e) => {
    if (document.getElementById('confirm').open) return;  // "Are you sure?" is answered first (Escape is its Cancel)
    const key = e.key.toLowerCase();
    const typing = e.target.closest && e.target.closest('input, textarea, select, [contenteditable]');
    if ((e.ctrlKey || e.metaKey) && !e.altKey && key === 'k') {
      e.preventDefault();
      if (search.open) search.close(); else showSearch();
    } else if (e.key === '/' && !typing && !search.open && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      showSearch();
    } else if ((e.ctrlKey || e.metaKey) && !e.altKey && key === 'j') {
      e.preventDefault();
      if (search.open) search.close();
      if (dock.hidden) openClaude(); else closeDock(true);
    } else if (e.key === 'Escape' && !dock.hidden && !search.open) {
      closeDock(true);
    }
  });
  searchBox.addEventListener('input', () => { picked = 0; list(); });
  searchBox.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      choose((picked + (e.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length);
    } else if (e.key === 'Home' && e.ctrlKey) {
      e.preventDefault(); choose(0);
    } else if (e.key === 'End' && e.ctrlKey) {
      e.preventDefault(); choose(shown.length - 1);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      run(picked);
    }
  });
  search.addEventListener('click', (e) => { if (e.target === search) search.close(); });  // outside the box

  // Phone alerts: show only the settings for the way they're sent (without JavaScript both stay visible).
  const alertsForm = document.getElementById('alerts-form');
  if (alertsForm) {
    const showMethod = () => {
      const chosen = alertsForm.querySelector('input[name="method"]:checked');
      alertsForm.querySelectorAll('fieldset[data-method]').forEach((f) => {
        f.hidden = Boolean(chosen) && f.dataset.method !== chosen.value;
      });
    };
    alertsForm.querySelectorAll('input[name="method"]').forEach((r) => r.addEventListener('change', showMethod));
    showMethod();
  }

  // Activity: a search box and chips over the server-drawn log. Only the newest 50 lines show at first ("Show more"
  // adds 100 at a time); a search or a chip looks through all of them. A day heading hides when none of its lines show.
  const activityPage = document.getElementById('activity');
  const activitySearch = document.getElementById('activity-search');
  if (activityPage && activitySearch) {
    const rows = [...activityPage.querySelectorAll('.a-row')];
    const days = [...activityPage.querySelectorAll('.a-day')];
    const more = document.getElementById('activity-more');
    let kind = 'all';
    let limit = 50;
    const filterActivity = () => {
      const words = activitySearch.value.trim().toLowerCase();
      const filtered = Boolean(words) || kind !== 'all';
      let matches = 0;
      rows.forEach((row) => {
        const fits = (kind === 'all' || row.dataset.kind === kind) && (!words || row.textContent.toLowerCase().includes(words));
        if (fits) matches += 1;
        row.hidden = !fits || (!filtered && matches > limit);
      });
      days.forEach((day) => { day.hidden = !day.querySelector('.a-row:not([hidden])'); });
      more.parentElement.hidden = filtered || rows.length <= limit;
      activityPage.querySelector('.a-none').hidden = matches > 0;
    };
    activityPage.querySelectorAll('[data-activity-filter]').forEach((b) => b.addEventListener('click', () => {
      kind = b.dataset.activityFilter;
      activityPage.querySelectorAll('[data-activity-filter]').forEach((x) => {
        x.classList.toggle('active', x === b);
        x.setAttribute('aria-pressed', String(x === b));
      });
      filterActivity();
    }));
    activitySearch.addEventListener('input', filterActivity);
    more.addEventListener('click', () => { limit += 100; filterActivity(); });
    activityPage.querySelector('.a-reset').addEventListener('click', () => {
      activitySearch.value = '';
      activityPage.querySelector('[data-activity-filter="all"]').click();
    });
    filterActivity();
  }

  const printButton = document.getElementById('print-report');
  if (printButton) printButton.addEventListener('click', () => window.print());
  open(location.hash.slice(1) || recall('lg-tab') || 'today');
  // A plain link to #page (or #questions/math) switches pages too. open() itself only replaces the address,
  // which doesn't come back here.
  window.addEventListener('hashchange', () => open(location.hash.slice(1)));

  // After a button that reloads the page (Retire, Delete, Approve, Save...), come back to the same place,
  // with the same sections open, instead of the top of the page. The question it was on (or the one next to
  // it, after a delete) is put back at the same height on the screen, even as pictures above it load.
  // A section with data-remember is known by that (a picture panel's title changes once it has a picture); others by
  // their class, subject and title.
  const detailsKey = (d) => d.dataset.remember ? 'id|' + d.dataset.remember : [d.className, d.dataset.subjects || '',
    (d.querySelector('summary') || {}).textContent || ''].join('|').replace(/\d+/g, '#').replace(/\s+/g, ' ');
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (event.defaultPrevented || (form.getAttribute('method') || '').toLowerCase() !== 'post' || form.classList.contains('claude-form')) return;
    const openState = {};
    document.querySelectorAll('details').forEach((d) => { openState[detailsKey(d)] = d.open; });
    const item = form.closest('[data-anchor]');
    const anchors = item ? [item, item.nextElementSibling, item.previousElementSibling]
      .filter((n) => n && n.dataset && n.dataset.anchor)
      .map((n) => ({id: n.dataset.anchor, top: n.getBoundingClientRect().top})) : [];
    remember('lg-return', JSON.stringify({at: Date.now(), section: current.id, nav: current.nav, address: location.hash,
      y: window.scrollY, open: openState, anchors}));
  });
  let back = null;
  try { back = JSON.parse(recall('lg-return') || 'null'); } catch (e) { back = null; }
  remember('lg-return', '');
  if (back && Date.now() - back.at < 60000 && back.section === current.id) {
    // the same page: keep the sidebar item and address it was opened from (e.g. #review/math, not #review)
    if (back.address && (back.nav !== current.nav || back.address !== location.hash)) open(back.address.slice(1));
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
    // the first (newest) draft set that is actually on screen, on the page that is open
    const page = document.getElementById(current.id);
    const fresh = page && [...page.querySelectorAll('.review-card')].find((card) => card.offsetParent !== null);
    if (fresh) {
      fresh.classList.add('fresh');
      fresh.scrollIntoView({block: 'start', behavior: 'smooth'});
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
