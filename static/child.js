// Child dashboard behavior. Questions and scoring come from the server; the browser
// only displays a question and sends back what the child chose.
(function () {
  const status = document.getElementById('status');
  const show = (message, kind) => { status.textContent = message; status.className = 'status ' + (kind || ''); };

  // body undefined -> GET; null -> POST with no body; object -> POST as JSON.
  async function api(url, body) {
    const options = {method: body === undefined ? 'GET' : 'POST'};
    if (body) {
      options.headers = {'Content-Type': 'application/json'};
      options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    let data = {};
    try { data = await response.json(); } catch (e) { /* ignore */ }
    return {ok: response.ok, status: response.status, data};
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  // ---- reward screens ---------------------------------------------------
  document.querySelectorAll('[data-game-id]').forEach((button) => {
    button.addEventListener('click', async () => {
      const buttons = document.querySelectorAll('[data-game-id]');
      buttons.forEach((b) => { b.disabled = true; });
      show('Starting your game...');
      try {
        const {ok, data} = await api('/play/' + button.dataset.gameId, null);
        show(data.message || data.detail || (ok ? 'Starting...' : 'Could not start the game.'), ok ? 'good' : 'try');
      } catch (e) {
        show('Could not start the game. Ask a parent for help.', 'try');
      }
      setTimeout(() => buttons.forEach((b) => { b.disabled = false; }), 4000);
    });
  });

  // ---- Star goals --------------------------------------------------------------
  document.querySelectorAll('[data-goal-id]').forEach((button) => {
    button.addEventListener('click', async () => {
      const {ok, data} = await api('/goal/choose', {id: Number(button.dataset.goalId)});
      if (ok) { window.location.href = '/'; } else { show(data.detail || 'Could not pick that goal.', 'try'); }
    });
  });
  document.querySelectorAll('[data-goal-ask]').forEach((button) => {
    button.addEventListener('click', async () => {
      button.disabled = true;
      const {ok, data} = await api('/goal/ask', null);
      show(data.message || data.detail || 'Asked!', ok ? 'good' : 'try');
      if (ok) setTimeout(() => window.location.reload(), 2500);
    });
  });

  // ---- Word of the day and the word quiz -----------------------------------------
  document.querySelectorAll('[data-hear-word]').forEach((button) => {
    button.addEventListener('click', () => {
      new Audio('/word/speak?t=' + Date.now()).play().catch(() => show('Sound is not available.', 'try'));
    });
  });
  const wordQuiz = document.getElementById('word-quiz');
  async function nextWord() {
    const {ok, data} = await api('/word/quiz');
    wordQuiz.textContent = '';
    if (!ok) { wordQuiz.appendChild(el('p', 'lead', 'The word quiz is not open right now.')); return; }
    if (data.done) {
      wordQuiz.appendChild(el('p', 'lead', `All done! You got ${data.right} of ${data.total} right.`));
      return;
    }
    wordQuiz.appendChild(el('p', 'word-quiz-count', `Word ${data.number} of ${data.total}`));
    wordQuiz.appendChild(el('p', 'word', data.word));
    wordQuiz.appendChild(el('p', 'lead', `What does "${data.word}" mean?`));
    const list = el('div', 'word-choices');
    data.choices.forEach((choice) => {
      const b = el('button', 'choice word-choice', choice);
      b.type = 'button';
      b.addEventListener('click', async () => {
        list.querySelectorAll('button').forEach((x) => { x.disabled = true; });
        const answer = await api('/word/quiz', {word: data.word, choice});
        if (!answer.ok) { show('Something went wrong. Try again.', 'try'); nextWord(); return; }
        b.classList.add(answer.data.right ? 'right' : 'wrong');
        show(answer.data.right ? 'Yes! That\'s right. ⭐' :
          `Good try! "${data.word}" means ${answer.data.meaning}.`, answer.data.right ? 'good' : 'try');
        const next = el('button', 'word-next', 'Next');
        next.type = 'button';
        next.addEventListener('click', () => { show(''); nextWord(); });
        wordQuiz.appendChild(next);
      });
      list.appendChild(b);
    });
    wordQuiz.appendChild(list);
  }
  if (wordQuiz) nextWord().catch(() => show('Could not load the quiz.', 'try'));

  // ---- Nintendo Switch: move some reward time to the Switch -------------------
  document.querySelectorAll('[data-switch-minutes]').forEach((button) => {
    button.addEventListener('click', async () => {
      const buttons = document.querySelectorAll('[data-switch-minutes]');
      buttons.forEach((b) => { b.disabled = true; });
      show('Sending time to your Switch...', 'good');
      try {
        const {ok, data} = await api('/switch/grant', {minutes: Number(button.dataset.switchMinutes)});
        show(data.message || data.detail || (ok ? 'Done!' : 'That did not work.'), ok ? 'good' : 'try');
        if (ok) { setTimeout(() => { window.location.href = '/'; }, 4000); return; }
      } catch (e) {
        show('Could not reach the Switch. Ask a parent for help.', 'try');
      }
      setTimeout(() => buttons.forEach((b) => { b.disabled = false; }), 3000);
    });
  });

  // ---- "Ask a parent for 15 more minutes" (time's up screen) ----------------
  document.querySelectorAll('[data-ask-time]').forEach((button) => {
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        const {data} = await api('/request-time', null);
        show(data.message || data.detail || 'Asked!', 'good');
      } catch (e) {
        show('Could not ask right now.', 'try');
      }
    });
  });

  // ---- refresh when a parent changes something (unlock, lock, time, services) ----
  // During a question only an unlock/lock change reloads, so small changes never cost a half-typed answer.
  const initialState = document.body.dataset.state;
  const initiallyUnlocked = document.body.dataset.unlocked === '1';
  const initiallyNight = document.body.dataset.night === '1';
  const initialRoutine = document.body.dataset.routine || '';
  if (initialState) {
    setInterval(async () => {
      try {
        const {data} = await api('/child/state');
        const onQuestion = !!document.getElementById('round');
        if (data.unlocked !== initiallyUnlocked || (data.night === true) !== initiallyNight ||
            (data.routine || '') !== initialRoutine ||
            (!onQuestion && data.key && data.key !== initialState)) {
          window.location.reload();
        }
      } catch (e) { /* Lesson Gate restarting; try again */ }
    }, 10000);
  }

  // ---- rounds -----------------------------------------------------------
  const round = document.getElementById('round');
  if (!round) return;
  const kind = round.dataset.kind;
  const practice = round.dataset.practice === '1';  // a finished mission, again just for practice
  const roundUrl = (path, query) => '/round/' + kind + path +
    ((query || practice) ? '?' + [query, practice ? 'practice=1' : ''].filter(Boolean).join('&') : '');
  const dots = document.getElementById('dots');
  const prompt = document.getElementById('q-prompt');
  const body = document.getElementById('q-body');
  let current = null;
  let busy = false;
  let keyHandler = null;

  function drawDots(position, total, results) {
    dots.replaceChildren();
    for (let i = 0; i < total; i++) {
      const r = results[i];
      const cls = r ? 'dot ' + r : (i === position ? 'dot now' : 'dot');
      dots.appendChild(el('span', cls));
    }
  }

  function clearKeys() {
    if (keyHandler) document.removeEventListener('keydown', keyHandler);
    keyHandler = null;
  }

  async function load() {
    clearKeys();
    busy = false;
    const {data, status: code} = await api(roundUrl(''));
    if (code === 409 || data.state === 'complete') { window.location.replace('/'); return; }
    if (data.state === 'empty') {
      prompt.textContent = 'No questions yet. Ask a parent to add some.';
      body.replaceChildren();
      return;
    }
    current = data.question;
    showPassage(data.passage);
    drawDots(data.position, data.total, data.results);
    prompt.textContent = current.prompt;
    show('');
    render();
  }

  // Reading and science: the passage or Learn card stays on screen above every question.
  function showPassage(passage) {
    const box = document.getElementById('passage');
    if (!box) return;
    box.hidden = !passage;
    if (!passage) return;
    document.getElementById('passage-title').textContent = passage.title;
    let picture = document.getElementById('passage-picture');
    if (passage.has_image) {  // the story's own illustration (from its page, or added by a parent)
      if (!picture) {
        picture = el('img', 'q-visual q-photo');
        picture.id = 'passage-picture';
        picture.alt = 'Picture for the story';
        picture.title = 'Tap to make it bigger';
        picture.addEventListener('click', () => picture.classList.toggle('zoomed'));
        document.getElementById('passage-title').after(picture);
      }
      picture.src = roundUrl('/passage-image', 't=' + encodeURIComponent(passage.title));
    } else if (picture) {
      picture.remove();
    }
    const bodyBox = document.getElementById('passage-body');
    // Each word in its own span, so "Read to me" can light up the word being read.
    const words = [];
    bodyBox.replaceChildren(...passage.body.split(/\n\s*\n/).map((para) => {
      const p = el('p');
      para.trim().split(/(\s+)/).forEach((part) => {
        if (!part) return;
        if (/^\s+$/.test(part)) { p.appendChild(document.createTextNode(' ')); return; }
        const span = el('span', 'w', part);
        words.push(span);
        p.appendChild(span);
      });
      return p;
    }));
    document.getElementById('passage-credit').textContent = passage.credit ? 'From: ' + passage.credit : '';
    const read = document.getElementById('read-to-me');
    read.hidden = !passage.can_speak;
    // The voice doesn't say when each word is spoken, so the time is shared out by word length, with a little
    // extra after commas and full stops: close enough to follow along.
    const weight = (w) => w.textContent.length + 2 + (/[.!?]["')\u201d]*$/.test(w.textContent) ? 6 : /[,;:]$/.test(w.textContent) ? 3 : 0);
    const ends = [];
    words.reduce((sum, w) => { ends.push(sum + weight(w)); return sum + weight(w); }, 0);
    const total = ends.length ? ends[ends.length - 1] : 1;
    let audio = null;
    const clear = () => words.forEach((w) => w.classList.remove('reading'));
    read.onclick = () => {
      if (audio) { audio.pause(); audio = null; clear(); return; }  // a second tap stops it
      audio = new Audio(roundUrl('/speak-passage', 't=' + Date.now()));
      let current = -1;
      audio.addEventListener('timeupdate', () => {
        if (!audio || !audio.duration || !isFinite(audio.duration)) return;
        const point = (audio.currentTime / audio.duration) * total;
        const index = Math.min(words.length - 1, ends.findIndex((end) => end > point));
        if (index !== current && index >= 0) {
          if (current >= 0) words[current].classList.remove('reading');
          words[index].classList.add('reading');
          current = index;
        }
      });
      audio.addEventListener('ended', () => { clear(); audio = null; });
      audio.play().catch(() => { show('Sound is not available.', 'try'); audio = null; });
    };
  }

  function render() {
    clearKeys();
    body.replaceChildren();
    if (current.has_visual) {
      const picture = el('img', 'q-visual');
      picture.alt = 'Picture for this question';
      picture.src = roundUrl('/visual.svg', 'q=' + current.id);
      body.appendChild(picture);
    }
    if (current.has_image) {  // a picture a parent added (a diagram, map or photo)
      const photo = el('img', 'q-visual q-photo');
      photo.alt = 'Picture for this question';
      photo.src = roundUrl('/image', 'q=' + current.id);
      photo.title = 'Tap to make it bigger';
      photo.addEventListener('click', () => photo.classList.toggle('zoomed'));
      body.appendChild(photo);
    }
    ({entry: buildEntry, choice: buildChoice, letters: buildLetters, order: buildOrder, sort: buildSort,
      set_clock: buildSetClock, shade_fraction: buildShadeFraction})[current.qtype]();
  }

  async function submit(value) {
    if (busy) return;
    busy = true;
    show('Checking...');
    try {
      const {data} = await api(roundUrl('/answer'), {question_id: current.id, answer: value});
      if (data.total) drawDots(data.position, data.total, data.results || []);
      const extra = data.revealed ? ' Answer: ' + data.revealed : (data.hint ? ' Hint: ' + data.hint : (data.explanation ? ' ' + data.explanation : ''));
      show((data.message || 'Something went wrong.') + extra, data.correct ? 'good' : 'try');
      if (data.complete) { setTimeout(() => window.location.replace('/'), 1800); return; }
      if (data.advance || data.round_failed) { setTimeout(load, data.revealed ? 3200 : 1400); return; }
      busy = false;
      if (['letters', 'order', 'sort', 'shade_fraction'].includes(current.qtype)) render();  // fresh try
    } catch (e) {
      show('Could not reach Lesson Gate. Ask a parent for help.', 'try');
      busy = false;
    }
  }

  // ---- question widgets -------------------------------------------------
  function buildEntry() {
    const long = kind === 'typing';
    const input = el(long ? 'textarea' : 'input');
    if (long) { input.rows = 3; } else { input.type = 'text'; input.autocomplete = 'off'; }
    if (long) liveTyping(input);
    input.setAttribute('aria-label', 'Your answer');
    const button = el('button', 'submit', 'Check My Work');
    button.type = 'button';
    button.addEventListener('click', () => submit(input.value));
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !long) { e.preventDefault(); submit(input.value); } });
    body.append(input, button);
    input.focus();
  }

  // Typing: colour each letter as it is typed, block paste, optionally force fixing mistakes.
  // This is display only; the server still scores the submission.
  function liveTyping(input) {
    const target = Array.from(current.prompt);
    const box = el('div', 'typing-target');
    const spans = target.map((ch) => box.appendChild(el('span', '', ch)));
    prompt.replaceChildren(box);
    const paint = () => {
      const typed = Array.from(input.value);
      spans.forEach((span, i) => {
        span.className = i < typed.length ? (typed[i] === target[i] ? 'ok' : 'bad') : (i === typed.length ? 'cur' : '');
      });
    };
    input.addEventListener('input', () => {
      if (current.strict) {
        const typed = Array.from(input.value);
        let keep = 0;
        while (keep < typed.length && typed[keep] === target[keep]) keep++;
        if (keep < typed.length) {
          input.value = typed.slice(0, keep).join('');
          input.classList.add('shake');
          setTimeout(() => input.classList.remove('shake'), 300);
        }
      }
      paint();
    });
    ['paste', 'drop', 'contextmenu'].forEach((name) => input.addEventListener(name, (e) => e.preventDefault()));
    paint();
  }

  function buildChoice() {
    const grid = el('div', 'choices');
    current.choices.forEach((text) => {
      const b = el('button', 'choice', text);
      b.type = 'button';
      b.addEventListener('click', () => submit(text));
      grid.appendChild(b);
    });
    body.appendChild(grid);
  }

  function buildLetters() {
    const tiles = current.tiles.map((ch, index) => ({ch, index, used: false}));
    const placed = [];
    const slots = el('div', 'slots');
    const pool = el('div', 'tiles-row');
    const draw = () => {
      slots.replaceChildren();
      placed.forEach((t) => {
        const b = el('button', 'letter placed', t.ch);
        b.type = 'button';
        b.addEventListener('click', () => { t.used = false; placed.splice(placed.indexOf(t), 1); draw(); });
        slots.appendChild(b);
      });
      if (!placed.length) slots.appendChild(el('span', 'hintline', 'Tap the letters in order'));
      pool.replaceChildren();
      tiles.forEach((t) => {
        const b = el('button', 'letter', t.ch);
        b.type = 'button';
        b.disabled = t.used;
        b.addEventListener('click', () => { t.used = true; placed.push(t); draw(); });
        pool.appendChild(b);
      });
    };
    const check = el('button', 'submit', 'Check My Work');
    check.type = 'button';
    check.addEventListener('click', () => { if (placed.length) submit(placed.map((t) => t.ch).join('')); });
    const row = el('div', 'row-actions');
    if (current.can_speak) {
      const hear = el('button', 'secondary', 'Hear the word');
      hear.type = 'button';
      hear.addEventListener('click', () => { new Audio(roundUrl('/speak', 't=' + Date.now())).play().catch(() => show('Sound is not available.', 'try')); });
      row.appendChild(hear);
    }
    row.appendChild(check);
    body.append(slots, pool, row);
    draw();
    keyHandler = (e) => {
      if (busy) return;
      if (e.key === 'Backspace' && placed.length) { placed.pop().used = false; draw(); return; }
      if (e.key === 'Enter' && placed.length) { submit(placed.map((t) => t.ch).join('')); return; }
      if (e.key.length === 1) {
        const t = tiles.find((x) => !x.used && x.ch.toLowerCase() === e.key.toLowerCase());
        if (t) { t.used = true; placed.push(t); draw(); }
      }
    };
    document.addEventListener('keydown', keyHandler);
  }

  function buildOrder() {
    const items = current.items.map((text) => ({text, used: false}));
    const chosen = [];
    const seq = el('div', 'slots');
    const pool = el('div', 'tiles-row');
    const draw = () => {
      seq.replaceChildren();
      chosen.forEach((t, i) => {
        const b = el('button', 'chip placed', (i + 1) + '. ' + t.text);
        b.type = 'button';
        b.addEventListener('click', () => { t.used = false; chosen.splice(chosen.indexOf(t), 1); draw(); });
        seq.appendChild(b);
      });
      if (!chosen.length) seq.appendChild(el('span', 'hintline', 'Tap the items in the right order'));
      pool.replaceChildren();
      items.forEach((t) => {
        const b = el('button', 'chip', t.text);
        b.type = 'button';
        b.disabled = t.used;
        b.addEventListener('click', () => { t.used = true; chosen.push(t); draw(); });
        pool.appendChild(b);
      });
    };
    const check = el('button', 'submit', 'Check My Work');
    check.type = 'button';
    check.addEventListener('click', () => { if (chosen.length === items.length) submit(chosen.map((t) => t.text)); else show('Place every item first.', 'try'); });
    body.append(seq, pool, check);
    draw();
  }

  // Sort: click an item, then the group it belongs to. Click a placed item to take it back.
  function buildSort() {
    const items = current.sort_items.map((text) => ({text, group: null}));
    let picked = null;
    const pool = el('div', 'tiles-row');
    const boxes = el('div', 'sort-boxes');
    const draw = () => {
      pool.replaceChildren();
      items.filter((t) => t.group === null).forEach((t) => {
        const b = el('button', 'chip' + (picked === t ? ' picked' : ''), t.text);
        b.type = 'button';
        b.addEventListener('click', () => { picked = picked === t ? null : t; draw(); });
        pool.appendChild(b);
      });
      if (!items.some((t) => t.group === null)) pool.appendChild(el('span', 'hintline', 'All sorted! Check your work.'));
      boxes.replaceChildren();
      current.groups.forEach((name, g) => {
        const box = el('div', 'sort-box' + (picked ? ' ready' : ''));
        const head = el('button', 'sort-head', name);
        head.type = 'button';
        head.addEventListener('click', () => { if (picked) { picked.group = g; picked = null; draw(); } });
        box.appendChild(head);
        items.filter((t) => t.group === g).forEach((t) => {
          const b = el('button', 'chip placed', t.text);
          b.type = 'button';
          b.addEventListener('click', () => { t.group = null; draw(); });
          box.appendChild(b);
        });
        boxes.appendChild(box);
      });
    };
    const check = el('button', 'submit', 'Check My Work');
    check.type = 'button';
    check.addEventListener('click', () => {
      if (items.some((t) => t.group === null)) { show('Put every item in a group first.', 'try'); return; }
      submit(items.map((t) => [t.text, t.group]));
    });
    body.append(pool, boxes, check);
    draw();
  }

  // ---- curriculum pictures he can work with --------------------------------
  const SVG = 'http://www.w3.org/2000/svg';
  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    return node;
  }

  // Set the clock: drag either hand (or use the buttons). Minutes snap to 5; no digital read-out,
  // so he has to read the clock face.
  function buildSetClock() {
    let hour = 12, minute = 0;
    const size = 260, c = size / 2, r = size / 2 - 14;
    const svg = svgEl('svg', {width: size, height: size, viewBox: `0 0 ${size} ${size}`, class: 'clock-set', role: 'img',
                              'aria-label': 'A clock you can set'});
    svg.appendChild(svgEl('circle', {cx: c, cy: c, r, fill: '#f8fafc', stroke: '#172554', 'stroke-width': 5}));
    for (let i = 0; i < 60; i++) {
      const a = i * 6 * Math.PI / 180, inner = r - (i % 5 === 0 ? 14 : 7);
      svg.appendChild(svgEl('line', {x1: c + inner * Math.sin(a), y1: c - inner * Math.cos(a), x2: c + (r - 2) * Math.sin(a),
        y2: c - (r - 2) * Math.cos(a), stroke: '#172554', 'stroke-width': i % 5 === 0 ? 3 : 1.5}));
    }
    for (let n = 1; n <= 12; n++) {
      const a = n * 30 * Math.PI / 180;
      const t = svgEl('text', {x: c + (r - 34) * Math.sin(a), y: c - (r - 34) * Math.cos(a) + 8, 'text-anchor': 'middle',
        'font-size': 22, 'font-weight': 700, fill: '#172554', 'font-family': 'system-ui, sans-serif'});
      t.textContent = n;
      svg.appendChild(t);
    }
    const hourHand = svgEl('line', {x1: c, y1: c, stroke: '#172554', 'stroke-width': 10, 'stroke-linecap': 'round'});
    const minuteHand = svgEl('line', {x1: c, y1: c, stroke: '#2563eb', 'stroke-width': 6, 'stroke-linecap': 'round'});
    svg.append(hourHand, minuteHand, svgEl('circle', {cx: c, cy: c, r: 8, fill: '#172554'}));
    const draw = () => {
      const ha = ((hour % 12) + minute / 60) * 30 * Math.PI / 180, ma = minute * 6 * Math.PI / 180;
      hourHand.setAttribute('x2', c + r * 0.5 * Math.sin(ha)); hourHand.setAttribute('y2', c - r * 0.5 * Math.cos(ha));
      minuteHand.setAttribute('x2', c + r * 0.8 * Math.sin(ma)); minuteHand.setAttribute('y2', c - r * 0.8 * Math.cos(ma));
    };
    const angleAt = (event) => {
      const box = svg.getBoundingClientRect();
      const x = (event.clientX - box.left) * size / box.width - c, y = (event.clientY - box.top) * size / box.height - c;
      return (Math.atan2(x, -y) * 180 / Math.PI + 360) % 360;
    };
    let dragging = null;
    svg.addEventListener('pointerdown', (e) => {
      const a = angleAt(e);
      const gap = (target) => Math.min(Math.abs(a - target), 360 - Math.abs(a - target));
      dragging = gap(minute * 6) <= gap(((hour % 12) + minute / 60) * 30) ? 'minute' : 'hour';
      svg.setPointerCapture(e.pointerId);
      move(e);
    });
    const move = (e) => {
      if (!dragging) return;
      const a = angleAt(e);
      if (dragging === 'minute') minute = Math.round(a / 30) * 5 % 60;
      else hour = (Math.round(a / 30 - minute / 60) + 12) % 12 || 12;
      draw();
    };
    svg.addEventListener('pointermove', move);
    svg.addEventListener('pointerup', () => { dragging = null; });
    const buttons = el('div', 'row-actions');
    [['Hour −', () => { hour = (hour + 10) % 12 + 1; }], ['Hour +', () => { hour = hour % 12 + 1; }],
     ['Minutes −5', () => { minute = (minute + 55) % 60; }], ['Minutes +5', () => { minute = (minute + 5) % 60; }]]
      .forEach(([label, action]) => {
        const b = el('button', 'secondary', label);
        b.type = 'button';
        b.addEventListener('click', () => { action(); draw(); });
        buttons.appendChild(b);
      });
    const check = el('button', 'submit', 'Check My Work');
    check.type = 'button';
    check.addEventListener('click', () => submit(hour + ':' + String(minute).padStart(2, '0')));
    body.append(svg, buttons, check);
    draw();
  }

  // Shade the fraction: click parts of the bar or circle to shade or unshade them.
  function buildShadeFraction() {
    const parts = current.parts, shaded = new Set();
    const svg = current.shape === 'circle'
      ? svgEl('svg', {width: 240, height: 240, viewBox: '0 0 240 240', class: 'shade-pic'})
      : svgEl('svg', {width: 440, height: 120, viewBox: '0 0 440 120', class: 'shade-pic'});
    const pieces = [];
    for (let i = 0; i < parts; i++) {
      let piece;
      if (current.shape === 'circle') {
        const c = 120, r = 105, a0 = 2 * Math.PI * i / parts, a1 = 2 * Math.PI * (i + 1) / parts;
        piece = svgEl('path', {d: `M${c},${c} L${c + r * Math.sin(a0)},${c - r * Math.cos(a0)} A${r},${r} 0 0 1 ` +
                                  `${c + r * Math.sin(a1)},${c - r * Math.cos(a1)} Z`});
      } else {
        const w = 420 / parts;
        piece = svgEl('rect', {x: 10 + i * w, y: 20, width: w, height: 80});
      }
      piece.setAttribute('stroke', '#172554');
      piece.setAttribute('stroke-width', 3);
      piece.setAttribute('class', 'shade-part');
      piece.addEventListener('click', () => { shaded.has(i) ? shaded.delete(i) : shaded.add(i); paint(); });
      pieces.push(piece);
      svg.appendChild(piece);
    }
    const paint = () => pieces.forEach((p, i) => p.setAttribute('fill', shaded.has(i) ? '#60a5fa' : '#ffffff'));
    const check = el('button', 'submit', 'Check My Work');
    check.type = 'button';
    check.addEventListener('click', () => submit(String(shaded.size)));
    body.append(svg, el('p', 'hintline', 'Click the parts to shade them.'), check);
    paint();
  }

  load().catch(() => show('Could not reach Lesson Gate. Ask a parent for help.', 'try'));
})();
