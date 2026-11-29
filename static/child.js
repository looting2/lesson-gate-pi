// Child dashboard behavior. Scoring is always done by the server.
(function () {
  const status = document.getElementById('status');

  function show(message, kind) {
    status.textContent = message;
    status.className = 'status ' + (kind || '');
  }

  async function post(url, body) {
    const options = {method: 'POST'};
    if (body !== undefined) {
      options.headers = {'Content-Type': 'application/json'};
      options.body = JSON.stringify(body);
    }
    const response = await fetch(url, options);
    let data = {};
    try { data = await response.json(); } catch (e) { /* ignore */ }
    return {ok: response.ok, data};
  }

  const form = document.getElementById('mission-form');
  if (form) {
    const submit = async () => {
      const answer = document.getElementById('answer').value;
      show('Checking...');
      try {
        const {data} = await post('/answer/' + form.dataset.kind, {answer});
        const hint = data.hint ? ' Hint: ' + data.hint : '';
        show((data.message || 'Something went wrong.') + (data.ok ? '' : hint), data.ok ? 'good' : 'try');
        if (data.ok) setTimeout(() => window.location.replace('/'), 900);
      } catch (e) {
        show('Could not reach Lesson Gate. Ask a parent for help.', 'try');
      }
    };
    document.getElementById('submit').addEventListener('click', submit);
    const input = document.getElementById('answer');
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && input.tagName === 'INPUT') { e.preventDefault(); submit(); }
    });
  }

  document.querySelectorAll('[data-game-id]').forEach((button) => {
    button.addEventListener('click', async () => {
      document.querySelectorAll('[data-game-id]').forEach((b) => { b.disabled = true; });
      show('Starting your game...');
      try {
        const {ok, data} = await post('/play/' + button.dataset.gameId);
        show(data.message || data.detail || (ok ? 'Starting...' : 'Could not start the game.'), ok ? 'good' : 'try');
      } catch (e) {
        show('Could not start the game. Ask a parent for help.', 'try');
      }
      setTimeout(() => document.querySelectorAll('[data-game-id]').forEach((b) => { b.disabled = false; }), 4000);
    });
  });
})();
