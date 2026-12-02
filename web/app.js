const agentSelect = document.querySelector('#agent-select');
const connectionStatus = document.querySelector('#connection-status');
const worldMap = document.querySelector('#world-map');
const toast = document.querySelector('#toast');
let currentState = null;
let toastTimer = null;

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Request failed (${response.status})`);
  return result;
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 4200);
}

function renderState(state) {
  currentState = state;
  const world = state.world;
  document.querySelector('#world-version').textContent = `v${world.version}`;
  document.querySelector('#world-place').textContent = state.place.name;
  document.querySelector('#place-name').textContent = state.place.name;
  document.querySelector('#place-description').textContent = state.place.description;
  worldMap.textContent = state.ascii;
  document.querySelector('#agent-name').textContent = state.viewer.agent_id;
  document.querySelector('#agent-role').textContent = state.viewer.role.toLowerCase();
  document.querySelector('#agent-avatar').textContent = state.viewer.agent_id.slice(0, 1).toUpperCase();

  const options = state.agents;
  const previous = state.viewer.agent_id;
  agentSelect.replaceChildren();
  for (const agent of options) {
    const option = document.createElement('option');
    option.value = agent.agent_id;
    option.textContent = `${agent.name} · ${agent.role.toLowerCase()}`;
    agentSelect.append(option);
  }
  if (options.some((agent) => agent.agent_id === previous)) agentSelect.value = previous;
  const selectedAgent = options.find((agent) => agent.agent_id === previous);
  document.querySelector('#turn-input').placeholder = `Ask ${selectedAgent?.name || 'the agent'} to check the supply chest…`;

  const inventory = document.querySelector('#inventory-list');
  inventory.replaceChildren();
  document.querySelector('#inventory-count').textContent = String(state.inventory.length);
  if (state.inventory.length === 0) {
    const empty = document.createElement('li');
    empty.className = 'empty-state';
    empty.textContent = 'Nothing carried yet.';
    inventory.append(empty);
  } else {
    for (const item of state.inventory) {
      const li = document.createElement('li');
      const name = document.createElement('span');
      name.textContent = item.name;
      const quantity = document.createElement('small');
      quantity.textContent = `× ${item.quantity}`;
      li.append(name, quantity);
      inventory.append(li);
    }
  }

  const events = document.querySelector('#event-list');
  events.replaceChildren();
  document.querySelector('#event-count').textContent = `${state.events.length} EVENTS`;
  if (state.events.length === 0) {
    const empty = document.createElement('li');
    empty.className = 'empty-state';
    empty.textContent = 'The night is just beginning.';
    events.append(empty);
  }
  for (const event of [...state.events].reverse()) {
    const li = document.createElement('li');
    const time = document.createElement('span');
    time.className = 'event-time';
    time.textContent = new Date(event.created_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const kind = document.createElement('span');
    kind.className = 'event-kind';
    kind.textContent = event.kind.replaceAll('_', ' ');
    const summary = document.createElement('span');
    summary.textContent = event.summary;
    li.append(time, kind, summary);
    events.append(li);
  }

  const wake = state.wakes?.find((item) => item.owner_id === state.viewer.agent_id && item.state === 'PENDING');
  document.querySelector('#next-wake').textContent = wake
    ? `${new Date(wake.due_at).toLocaleString()} · ${wake.purpose.toLowerCase()}`
    : 'No wake scheduled';
}

async function refresh() {
  try {
    const status = await request('/api/status');
    const state = await request(`/api/state?viewer=${encodeURIComponent(agentSelect.value || 'rhea')}`);
    renderState(state);
    connectionStatus.textContent = `World online · ${status.model}`;
    document.querySelector('.pulse').classList.add('ready');
    const modelNote = document.querySelector('#model-note');
    modelNote.textContent = status.llm_configured
      ? `GLM connected · ${status.model}`
      : 'Set GLM_API_KEY before starting the server to enable agent turns.';
    modelNote.classList.toggle('ready', status.llm_configured);
  } catch (error) {
    connectionStatus.textContent = 'World connection unavailable';
    showToast(error.message);
  }
}

agentSelect.addEventListener('change', refresh);

document.querySelectorAll('.dpad button').forEach((button) => {
  button.addEventListener('click', async () => {
    if (!currentState) return;
    const selected = currentState.entities.find((item) => item.entity_id === currentState.viewer.agent_id);
    if (!selected) return showToast('The selected agent is not in this view.');
    const action = {
      type: 'MOVE',
      x: selected.x + Number(button.dataset.dx),
      y: selected.y + Number(button.dataset.dy),
    };
    try {
      const result = await request('/api/actions', {
        method: 'POST',
        body: JSON.stringify({
          actor_id: currentState.viewer.agent_id,
          expected_version: currentState.world.version,
          idempotency_key: crypto.randomUUID(),
          action,
        }),
      });
      renderState(result.state);
      connectionStatus.textContent = `World updated · v${result.state.world.version}`;
    } catch (error) {
      showToast(error.message);
      await refresh();
    }
  });
});

document.querySelector('#turn-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = document.querySelector('#turn-input');
  const button = document.querySelector('#turn-submit');
  const reply = document.querySelector('#agent-reply');
  button.disabled = true;
  button.firstElementChild.textContent = 'Listening to the world…';
  reply.hidden = true;
  try {
    const result = await request('/api/agent-turn', {
      method: 'POST',
      body: JSON.stringify({ agent_id: currentState.viewer.agent_id, input: input.value }),
    });
    reply.textContent = `${result.speech}\n\n${result.accepted ? 'World action: ' + result.outcome : 'No action accepted: ' + result.outcome}`;
    reply.hidden = false;
    input.value = '';
    renderState(result.state);
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
    button.firstElementChild.textContent = 'Run agent turn';
  }
});

document.querySelector('#queue-demo-wakes').addEventListener('click', async () => {
  const status = document.querySelector('#wake-step-status');
  try {
    const result = await request('/api/scheduler/queue-demo', {
      method: 'POST',
      body: JSON.stringify({}),
    });
    status.textContent = `Queued ${result.queued.length} persisted participant wakes. Click Run to spend model calls.`;
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  }
});

document.querySelector('#run-due-wakes').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  const status = document.querySelector('#wake-step-status');
  button.disabled = true;
  try {
    const result = await request('/api/scheduler/run-due', {
      method: 'POST',
      body: JSON.stringify({ limit: 2 }),
    });
    status.textContent = result.results.length
      ? result.results.map((item) => item.state === 'SUCCEEDED'
        ? `${item.agent_id}: turn completed · action ${item.accepted ? 'accepted' : 'rejected'} — ${item.outcome}`
        : `${item.agent_id}: ${item.state}${item.failure_code ? ` (${item.failure_code})` : ''}`).join(' · ')
      : 'No due wakes. Queue both agents or wait until a scheduled wake is due.';
    await refresh();
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

refresh();
