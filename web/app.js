const $ = (selector) => document.querySelector(selector);
const agentSelect = $('#agent-select');
const connectionStatus = $('#connection-status');
const worldCanvas = $('#world-canvas');
const worldMap = $('#world-map');
const toast = $('#toast');
const canvasContext = worldCanvas.getContext('2d');
const TILE = 48;
const MOTION_MS = 420;
const entityTracks = new Map();
const speechTracks = new Map();
const emotionTracks = new Map();
const effects = new Map();
const turnDrafts = new Map();
const pendingMessages = new Map();

let currentState = null;
let mapRows = [];
let toastTimer = null;
let lastFrameTime = 0;
let liveViewer = null;
let liveController = null;
let eventCursor = 0;
let followSelected = false;
let refreshNumber = 0;
let viewerGeneration = 0;
let staticGround = null;
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
let drag = null;
let camera = { x: 0, y: 0, targetX: 0, targetY: 0, zoom: 1, targetZoom: 1 };
let cameraInitialized = false;
let sceneTime = { phase: 'night', hour: 22, label: 'AFTER THE LAST TRAIN' };

function makeIdempotencyKey(prefix) {
  const id = globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `${prefix}-${id}`;
}

async function request(path, options = {}) {
  const response = await fetch(worldPath(path), {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  });
  let result;
  try {
    result = await response.json();
  } catch {
    result = {};
  }
  if (!response.ok) {
    const error = new Error(result.error || `Request failed (${response.status})`);
    error.status = response.status;
    error.applicationError = typeof result.error === 'string';
    throw error;
  }
  return result;
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove('show'), 4200);
}

function cellAt(x, y) {
  return mapRows[y]?.[x] || '#';
}

function selectedId() {
  return currentState?.viewer?.agent_id || agentSelect.value || initialViewer;
}

function updateTracks(previous, next) {
  const now = performance.now();
  const oldById = new Map(worldEntities(previous).map((entity) => [entity.entity_id, entity]));
  const nextPlace = next.place?.place_id;
  for (const entity of worldEntities(next)) {
    const before = oldById.get(entity.entity_id);
    if (before && previous.place?.place_id === nextPlace && (before.x !== entity.x || before.y !== entity.y)) {
      entityTracks.set(entity.entity_id, {
        fromX: before.x,
        fromY: before.y,
        toX: entity.x,
        toY: entity.y,
        start: now,
        facing: directionFromDelta(entity.x - before.x, entity.y - before.y),
      });
    }
  }

  const previousAgents = new Map((previous?.agents || []).map((agent) => [agent.agent_id, agent]));
  for (const agent of next.agents || []) {
    const previousAgent = previousAgents.get(agent.agent_id);
    const speech = speechText(agent.speech);
    if (speech && (speech !== speechText(previousAgent?.speech) || agent.speech?.event_seq !== previousAgent?.speech?.event_seq)) {
      speechTracks.set(agent.agent_id, { text: speech, started: now });
    }
    const emotion = String(agent.emotion?.state || '');
    if (emotion && emotion !== String(previousAgent?.emotion?.state || '')) {
      emotionTracks.set(agent.agent_id, { emotion, started: now });
    }
  }
  if (previous) {
    const known = new Set((previous.events || []).map(e => e.event_id));
    for (const event of next.events || []) {
      if (!event.event_id || known.has(event.event_id)) continue;
      if (event.kind === 'AGENT_TURN' && event.payload?.speech) {
        speechTracks.set(event.actor_id, {text:event.payload.speech, started:now});
      }
      if (['MOVE','TAKE','OPEN','CLOSE','TRAVERSE','DROP','PUT'].includes(event.kind)) {
        recordEffect(event.actor_id, event.kind === 'TAKE' ? 'PICKED UP' : event.kind, event.kind === 'TAKE' ? 'item' : 'action');
      }
    }
  }
}

function directionFromDelta(dx, dy) {
  if (Math.abs(dx) > Math.abs(dy)) return dx > 0 ? 'EAST' : 'WEST';
  if (dy !== 0) return dy > 0 ? 'SOUTH' : 'NORTH';
  return 'SOUTH';
}

function speechText(speech) {
  if (typeof speech === 'string') return speech;
  return typeof speech?.text === 'string' ? speech.text : '';
}

function renderState(state) {
  const previous = currentState;
  if (state.viewer?.agent_id !== (agentSelect.value || initialViewer)) return;
  if (previous?.viewer?.agent_id === state.viewer?.agent_id && previous.world.version > state.world.version) return;
  if (previous?.place?.place_id !== state.place?.place_id || previous?.viewer?.agent_id !== state.viewer?.agent_id) {
    cameraInitialized = false;
    entityTracks.clear(); emotionTracks.clear(); speechTracks.clear(); effects.clear();
    eventCursor = 0;
  }
  currentState = state;
  updateTracks(previous?.viewer?.agent_id === state.viewer?.agent_id ? previous : null, state);
  mapRows = parseMapRows(state);
  $('#canvas-fallback').hidden = Boolean(mapRows.length);
  const world = state.world || {};
  const place = state.place || {};
  const viewer = state.viewer || {};
  const agents = workspaceRoster.length ? workspaceRoster : visibleAgents(state);
  const selected = visibleAgents(state).find(agent => agent.agent_id === viewer.agent_id);

  $('#world-version').textContent = `v${world.version ?? '—'}`;
  $('#world-place').textContent = place.name || place.place_id || 'Unknown place';
  $('#place-name').textContent = place.name || place.place_id || 'Unknown place';
  $('#place-description').textContent = place.description || 'A quiet place under a watchful sky.';
  $('#scene-location-name').textContent = String(place.name || place.place_id || 'UNKNOWN PLACE').toUpperCase();
  renderPlaceTrail(state.places || [], place);
  document.dispatchEvent(new CustomEvent('worldsnapshot', {detail: state}));
  worldMap.textContent = state.ascii || 'ASP/1.0 projection is not available for this snapshot.';
  $('#agent-name').textContent = selected?.name || viewer.agent_id || 'Unknown agent';
  $('#agent-role').textContent = `${String(selected?.role || viewer.role || 'agent').toLowerCase()} · ${selected?.place_id || place.place_id || 'unknown place'}`;
  $('#agent-avatar').textContent = String(selected?.name || viewer.agent_id || '?').slice(0, 1).toUpperCase();
  $('#follow-label').textContent = followSelected ? `FOLLOWING ${String(viewer.agent_id || 'AGENT').toUpperCase()}` : 'CAMERA FREE';
  $('#follow-toggle').setAttribute('aria-pressed', String(followSelected));
  $('#state-timestamp').textContent = `SNAPSHOT IN SYNC · v${world.version ?? '—'}`;
  $('#memory-viewer').textContent = String(viewer.agent_id || 'AGENT').toUpperCase();
  $('#turn-input').placeholder = `Ask ${selected?.name || 'the agent'} to check the supply chest…`;

  if (agentSelect.options.length !== agents.length || [...agentSelect.options].some((option, index) => option.value !== agents[index]?.agent_id)) {
    agentSelect.replaceChildren();
    for (const agent of agents) {
      const option = document.createElement('option');
      option.value = agent.agent_id;
      option.textContent = `${agent.name || agent.agent_id} · ${String(agent.role || 'agent').toLowerCase()}`;
      agentSelect.append(option);
    }
  }
  if (agents.some((agent) => agent.agent_id === viewer.agent_id)) agentSelect.value = viewer.agent_id;

  renderAgentStatus(selected, state);
  renderCharacterSheet($('#field-sheet'), state);
  renderInventory(state.inventory || []);
  renderCommons(state);
  renderEvents(state.events || []);
  renderWakes(state.wakes || [], viewer.agent_id);
  renderSimulation(state.simulation, state.clock);
  renderClock(state.clock || { sim_utc: /^sim_time=(.+)$/m.exec(state.ascii || '')?.[1] });
  $('#conversation-mode').closest('label').hidden = !state.simulation;
  $('#memories-tab').hidden = !state.simulation;
  updateCursorFromState(state);

  const selectedEntity = worldEntities(state).find((entity) => entity.entity_id === viewer.agent_id);
  if (!cameraInitialized && !$('#page-town').hidden) {
    const width = Number(place.width) || mapRows[0]?.length || 12;
    const height = Number(place.height) || mapRows.length || 8;
    camera.x = camera.targetX = width * TILE / 2;
    camera.y = camera.targetY = height * TILE / 2;
    const bounds = worldCanvas.getBoundingClientRect();
    camera.zoom = camera.targetZoom = Math.max(.48, Math.min(1.6, bounds.width / (width * TILE + 56), bounds.height / (height * TILE + 85)));
    $('#zoom-label').textContent = `${Math.round(camera.zoom * 100)}%`;
    cameraInitialized = true;
  }
  if (followSelected && selectedEntity) {
    camera.targetX = (selectedEntity.x + .5) * TILE;
    camera.targetY = (selectedEntity.y + .55) * TILE;
  }
  if ($('#memory-panel').hidden) $('#memories-tab').classList.remove('active');
  if (liveViewer !== viewer.agent_id) startLiveUpdates(viewer.agent_id || initialViewer);
}

function renderCommons(state) {
  const tab = $('#commons-view').value;
  const effects = state?.place?.effects;
  $('#commons-supplies').textContent = effects ? effects.kits_available + ' KITS · ' + effects.lit_lanterns + ' LIT' : '';
  const rows = communityRecords(state, tab);
  const ledger = $('#commons-ledger');
  const top = ledger.scrollTop;
  ledger.replaceChildren(...rows.map(([title, detail]) => {
    const li = document.createElement('li'), small = document.createElement('small');
    li.append(document.createTextNode(title)); small.textContent = detail; li.append(small);
    return li;
  }));
  if (!rows.length) {
    const li = document.createElement('li'); li.className = 'empty-state';
    li.textContent = {groups:'No groups have formed here yet.', notices:'This board has no posts yet.',
      fixtures:'No agent-built signs or lanterns here yet.', ties:'No visible ties yet.'}[tab];
    ledger.append(li);
  }
  ledger.scrollTop = top;
}
$('#commons-view').onchange = () => renderCommons(currentState);

function renderPlaceTrail(places, currentPlace) {
  const trail = $('#place-trail');
  trail.replaceChildren();
  const ancestors = [];
  const visited = new Set();
  let place = places.find((item) => item.place_id === currentPlace.place_id);
  while (place && !visited.has(place.place_id)) {
    visited.add(place.place_id);
    ancestors.unshift(place);
    place = places.find((item) => item.place_id === place.parent_place_id);
  }
  for (const item of ancestors) {
    const label = document.createElement('span');
    label.textContent = item.name || item.place_id;
    trail.append(label);
  }
  trail.hidden = ancestors.length < 2;
}

function renderAgentStatus(agent, state) {
  const emotion = agent?.emotion;
  const mood = String(emotion?.state || '').replaceAll('_', ' ');
  $('#agent-mood-text').textContent = mood ? mood.toUpperCase() : 'QUIETLY OBSERVING';
  const moodGlyphs = { HAPPY: '✧', SAD: '☾', ANXIOUS: '!', CURIOUS: '⌕', ANGRY: '✹', CALM: '◌', NEUTRAL: '☾' };
  $('#agent-mood .mood-glyph').textContent = moodGlyphs[String(emotion?.state || '').toUpperCase()] || '☾';

  const vitals = agent?.body;
  const vitalsNode = $('#agent-vitals');
  vitalsNode.replaceChildren();
  if (!vitals || typeof vitals !== 'object') {
    vitalsNode.hidden = true;
  } else {
    vitalsNode.hidden = false;
    vitalsNode.style.display = 'grid';
    for (const key of ['energy', 'hydration', 'satiety', 'hygiene', 'social']) {
      if (typeof vitals[key] !== 'number') continue;
      const value = Math.max(0, Math.min(100, vitals[key]));
      const item = document.createElement('div');
      item.className = 'vital';
      const name = document.createElement('span');
      name.textContent = key.toUpperCase();
      const percentage = document.createElement('strong');
      percentage.textContent = `${Math.round(value)}%`;
      const track = document.createElement('span');
      track.className = 'vital-track';
      const fill = document.createElement('i');
      fill.style.width = `${value}%`;
      track.append(fill);
      item.append(name, percentage, track);
      vitalsNode.append(item);
    }
  }
  const status = state.simulation?.status;
  $('#simulation-state').textContent = status ? String(status).toUpperCase() : 'MANUAL';
}

function renderCharacterSheet(root, state) {
  const id = state.viewer.agent_id;
  const sheet = state.agents.find(a => a.agent_id === id)?.rpg;
  if (!sheet) { root.textContent = 'No resident character sheet.'; return; }
  if (!root.querySelector('[data-wallet]')) root.replaceChildren($('#rpg-template').content.cloneNode(true));
  const get = s => root.querySelector(s), {attributes, wallet, quests} = sheet;
  get('[data-wallet]').textContent = `${wallet.balance} ${wallet.currency}`;
  get('[data-level]').textContent = `Level ${attributes.level} · ${attributes.xp} XP`;
  get('.rpg-stats').replaceChildren(...['craft','charisma','perception','endurance','luck'].map(key => {
    const cell = document.createElement('div'), label = document.createElement('dt'), value = document.createElement('dd');
    label.textContent = key; value.textContent = attributes[key]; cell.append(label, value); return cell;
  }));
  const account = value => value?.replace(/^resident:/, '') || 'Mint';
  const line = (title, detail) => {
    const li = document.createElement('li'), small = document.createElement('small');
    small.textContent = detail; li.append(document.createTextNode(title), small); return li;
  };
  get('[data-count]').textContent = quests.length;
  get('.rpg-journal ul').replaceChildren(...quests.map(q => {
    const unreported = q.earned > q.progress ? ` · ${q.earned - q.progress} ready to report` : '';
    return line(`${q.title} · ${q.status}`,
      `${q.objective.toLowerCase().replaceAll('_',' ')} ${q.progress}/${q.goal}${unreported} · ${q.place_id} · ${account(q.issuer)} → ${q.assignee || 'unassigned'} · ${q.reward} crowns + ${q.xp_reward} XP`);
  }));
  if (!quests.length) get('.rpg-journal ul').append(line('No quests yet.', ''));
  const ledger = state.economy?.ledger || [];
  get('.rpg-ledger ul').replaceChildren(...ledger.map(e => {
    const incoming = e.credit === 'resident:' + id;
    return line(`${incoming ? '+' : '−'}${e.amount} · ${e.reason}`,
      `#${e.entry_id} · ${account(e.debit)} → ${account(e.credit)}`);
  }));
  if (!ledger.length) get('.rpg-ledger ul').append(line('No wallet entries.', ''));
}

function renderInventory(items) {
  const list = $('#inventory-list');
  list.replaceChildren();
  $('#inventory-count').textContent = String(items.reduce((sum, item) => sum + (Number(item.quantity) || 1), 0));
  if (!items.length) {
    const empty = document.createElement('li');
    empty.className = 'empty-state';
    empty.textContent = 'Nothing carried yet.';
    list.append(empty);
    return;
  }
  for (const item of items) {
    const row = document.createElement('li');
    const name = document.createElement('span');
    name.textContent = item.name || item.entity_id || 'Unknown item';
    const quantity = document.createElement('small');
    quantity.textContent = `× ${item.quantity ?? 1}` + (item.unit_value ? ` · ${item.unit_value} cr/ea` : '');
    row.append(name, quantity);
    list.append(row);
  }
}

function renderEvents(events) {
  const list = $('#event-list');
  list.replaceChildren();
  $('#event-count').textContent = `${events.length} EVENT${events.length === 1 ? '' : 'S'}`;
  if (!events.length) {
    const empty = document.createElement('li');
    empty.className = 'empty-state';
    empty.textContent = 'The night is just beginning.';
    list.append(empty);
    return;
  }
  for (const event of [...events].reverse()) {
    const row = document.createElement('li');
    const time = document.createElement('span');
    time.className = 'event-time';
    const date = Date.parse(event.created_at || '');
    time.textContent = Number.isFinite(date) ? new Date(date).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : `#${event.event_seq ?? '—'}`;
    const kind = document.createElement('span');
    kind.className = 'event-kind';
    kind.textContent = String(event.kind || 'WORLD EVENT').replaceAll('_', ' ');
    const summary = document.createElement('span');
    summary.textContent = event.summary || event.payload?.outcome || event.payload?.speech || event.actor_id || 'The world shifted.';
    row.append(time, kind, summary);
    list.append(row);
  }
}

function renderWakes(wakes, ownerId) {
  const wake = wakes.find((item) => item.owner_id === ownerId && item.state === 'PENDING');
  $('#next-wake').textContent = wake
    ? `${formatDate(wake.due_at)} · ${String(wake.purpose || 'wake').toLowerCase()}`
    : 'No wake scheduled';
}

let runStatusTimer = null;
function renderSimulation(simulation, clock) {
  const enabled = Boolean(simulation && typeof simulation === 'object');
  $('#simulation-controls').hidden = !enabled;
  $('#run-due-wakes').hidden = enabled;
  $('#wake-controls .control-note').textContent = enabled
    ? 'Queue participants, then step or start a bounded run.'
    : 'No background model calls. Each turn runs only when you choose.';
  if (!enabled) return;
  const budget = Number(simulation.model_call_budget);
  const used = Number(simulation.model_calls_used || 0);
  const remaining = Number.isFinite(Number(simulation.budget_remaining)) ? Number(simulation.budget_remaining) : Math.max(0, budget - used);
  const daemon = simulation.mode === 'daemon';
  $('#budget-status').textContent = daemon
    ? `Persistent loop · ${used} calls admitted · manage in Evolver & Ops`
    : `${String(simulation.status || (clock?.paused ? 'PAUSED' : 'RUNNING')).toLowerCase()} · ${remaining} of ${budget || 0} model calls remaining`;
  $('#simulation-state').textContent = String(simulation.status || 'PAUSED').toUpperCase();
  const running = String(simulation.status || '').toUpperCase() === 'RUNNING';
  $('#simulation-start').disabled = running || (daemon && simulation.status === 'PAUSED') || simulation.in_flight;
  $('#simulation-pause').disabled = !running || daemon;
  $('#simulation-step').disabled = running;
  // Budget exhaustion and provider failures need not emit a visible world event.
  if (running && !runStatusTimer) {
    const checkRun = async () => {
      if (currentState?.simulation?.status === 'RUNNING') {
        await refresh();
        if (currentState?.simulation?.status === 'RUNNING') {
          runStatusTimer = setTimeout(checkRun, 2500);
          return;
        }
      }
      runStatusTimer = null;
    };
    runStatusTimer = setTimeout(checkRun, 2500);
  }
}

function formatDate(value) {
  const date = Date.parse(value || '');
  return Number.isFinite(date) ? new Date(date).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : 'soon';
}

function updateCursorFromState(state) {
  const eventSeqs = (state.events || []).map((event) => Number(event.event_seq)).filter(Number.isFinite);
  const cursor = Number(state.event_cursor);
  if (Number.isFinite(cursor)) eventCursor = Math.max(eventCursor, cursor);
  else if (eventSeqs.length) eventCursor = Math.max(eventCursor, ...eventSeqs);
}

function renderClock(clock) {
  const timestamp = clock?.sim_utc || clock?.real_utc;
  const date = timestamp ? new Date(timestamp) : new Date();
  const hour = Number.isNaN(date.getTime()) ? 22 : date.getHours();
  const phase = hour >= 7 && hour < 17 ? 'day' : hour >= 17 && hour < 20 ? 'dusk' : hour >= 4 && hour < 7 ? 'dawn' : 'night';
  const phaseLabel = { day: 'DAYLIGHT', dusk: 'LAST LIGHT', dawn: 'BLUE HOUR', night: 'BLUE HOUR' }[phase];
  const label = timestamp
    ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }).toUpperCase()
    : 'AFTER THE LAST TRAIN';
  sceneTime = { phase, hour, label };
  $('#scene-clock').textContent = label;
  $('#cycle-label').textContent = phaseLabel;
}

async function refresh() {
  const number = ++refreshNumber;
  const viewerId = agentSelect.value || currentState?.viewer?.agent_id || initialViewer;
  const statusResult = await Promise.allSettled([request('/api/status'), request(`/api/state?viewer=${encodeURIComponent(viewerId)}`)]);
  if (number !== refreshNumber || viewerId !== (agentSelect.value || initialViewer)) return;
  const status = statusResult[0].status === 'fulfilled' ? statusResult[0].value : null;
  if (statusResult[1].status === 'rejected') {
    connectionStatus.textContent = 'World connection unavailable';
    showToast(statusResult[1].reason.message);
    return;
  }
  const state = statusResult[1].value;
  renderState(state);
  if (status) {
    connectionStatus.textContent = `World online · ${status.model || 'simulation ready'}`;
    $('.pulse').classList.add('ready');
    const note = $('#model-note');
    note.textContent = status.llm_configured
      ? `GLM connected · ${status.model || 'agent cognition ready'}`
      : 'Set GLM_API_KEY before starting the server to enable agent turns.';
    note.classList.toggle('ready', Boolean(status.llm_configured));
  } else {
    connectionStatus.textContent = 'World online · model status unavailable';
  }
}

function updateFromPacket(packet) {
  const packetEvents = packet.events || [];
  const nextCursor = Number(packet.next_cursor);
  if (Number.isFinite(nextCursor)) eventCursor = Math.max(eventCursor, nextCursor);
  if (packetEvents.length || (Number.isFinite(Number(packet.world_version)) && Number(packet.world_version) !== Number(currentState?.world?.version))) {
    refresh();
  }
}

function startLiveUpdates(viewer) {
  if (liveViewer === viewer && liveController) return;
  liveController?.abort();
  liveViewer = viewer;
  liveController = new AbortController();
  const controller = liveController;
  if (currentState?.event_cursor != null) void connectStream(viewer, controller);
  else void pollSnapshots(controller);
}

async function pollSnapshots(controller) {
  while (!controller.signal.aborted) {
    await new Promise(resolve => setTimeout(resolve, 5000));
    if (!controller.signal.aborted && !document.hidden) await refresh();
  }
}

async function connectStream(viewer, controller) {
  try {
    const response = await fetch(worldPath(`/api/stream?viewer=${encodeURIComponent(viewer)}&after_seq=${eventCursor}`), {
      headers: { Accept: 'text/event-stream' },
      signal: controller.signal,
    });
    if (!response.ok || !response.headers.get('content-type')?.includes('text/event-stream') || !response.body) {
      throw new Error('Streaming updates are not available');
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (!controller.signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() || '';
      for (const frame of frames) {
        const data = frame.split(/\r?\n/).filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trim()).join('\n');
        if (!data) continue;
        if (controller.signal.aborted || liveViewer !== viewer) return;
        try { updateFromPacket(JSON.parse(data)); } catch { /* Ignore an incomplete server event. */ }
      }
    }
  } catch (error) {
    if (controller.signal.aborted) return;
  }
  if (!controller.signal.aborted) void pollUpdates(viewer, controller);
}

async function pollUpdates(viewer, controller) {
  while (!controller.signal.aborted && liveViewer === viewer) {
    try {
      const packet = await request(`/api/updates?viewer=${encodeURIComponent(viewer)}&after_seq=${eventCursor}&wait_ms=5000`, {signal: controller.signal});
      if (controller.signal.aborted) return;
      updateFromPacket(packet);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error.status === 404 || error.status === 405) return pollSnapshots(controller);
      await new Promise((resolve) => setTimeout(resolve, 4500));
    }
  }
}

function recordEffect(entityId, text, kind = 'action') {
  effects.set(entityId, { text, kind, started: performance.now() });
}

async function moveSelected(dx, dy) {
  if (!currentState) return;
  const generation = viewerGeneration;
  const actor = worldEntities(currentState).find((entity) => entity.entity_id === selectedId());
  if (!actor) return showToast('The selected agent is not visible in this place.');
  const direction = directionFromDelta(dx, dy);
  try {
    const result = await request('/api/actions', {
      method: 'POST',
      body: JSON.stringify({
        actor_id: selectedId(),
        expected_version: currentState.world.version,
        idempotency_key: makeIdempotencyKey('ui-move'),
        action: { type: 'MOVE', x: actor.x + dx, y: actor.y + dy },
      }),
    });
    if (generation !== viewerGeneration) return;
    renderState(result.state);
    recordEffect(selectedId(), `MOVE ${direction}`, 'move');
    connectionStatus.textContent = `World updated · v${result.state.world.version}`;
  } catch (error) {
    showToast(error.message);
    await refresh();
  }
}

function selectEntityAt(clientX, clientY) {
  const rect = worldCanvas.getBoundingClientRect();
  const screenX = clientX - rect.left;
  const screenY = clientY - rect.top;
  const worldX = (screenX - rect.width / 2) / camera.zoom + camera.x;
  const worldY = (screenY - rect.height / 2) / camera.zoom + camera.y;
  const entity = [...worldEntities(currentState)].filter(item => item.kind !== 'ITEM' || !isContained(item, currentState)).sort((a,b) => Number(b.kind === 'AGENT') - Number(a.kind === 'AGENT')).find((item) =>
    Math.abs((item.x + .5) * TILE - worldX) < TILE * .45 && Math.abs((item.y + .5) * TILE - worldY) < TILE * .48,
  );
  if (!entity) return;
  if (entity.kind === 'AGENT') {
    agentSelect.value = entity.entity_id;
    followSelected = true;
    switchViewer();
  } else {
    const label = entity.name || entity.entity_id;
    if (entity.state?.builder) {
      $('#commons-view').value = 'fixtures'; renderCommons(currentState);
    }
    const items = visibleContents(entity, currentState).map(item => `${item.name || item.entity_id} ×${item.quantity ?? 1}`);
    showToast([label, entity.description, entity.kind === 'LANTERN' ? entity.state.public_state : '',
      items.length ? `Inside: ${items.join(', ')}` : ''].filter(Boolean).join(' · '));
    if (entity.kind === 'ITEM') recordEffect(entity.entity_id, 'ITEM NEARBY', 'item');
  }
}

function setupSceneInteractions() {
  worldCanvas.addEventListener('pointerdown', (event) => {
    worldCanvas.setPointerCapture(event.pointerId);
    drag = { x: event.clientX, y: event.clientY, cameraX: camera.x, cameraY: camera.y, moved: false };
  });
  worldCanvas.addEventListener('pointermove', (event) => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
    if (!drag.moved) return;
    worldCanvas.classList.add('dragging');
    followSelected = false;
    $('#follow-label').textContent = 'CAMERA FREE';
    $('#follow-toggle').setAttribute('aria-pressed', 'false');
    camera.targetX = drag.cameraX - dx / camera.zoom;
    camera.targetY = drag.cameraY - dy / camera.zoom;
  });
  worldCanvas.addEventListener('pointerup', (event) => {
    if (!drag) return;
    const wasDrag = drag.moved;
    drag = null;
    worldCanvas.classList.remove('dragging');
    if (!wasDrag) selectEntityAt(event.clientX, event.clientY);
  });
  worldCanvas.addEventListener('pointercancel', () => { drag = null; worldCanvas.classList.remove('dragging'); });
  worldCanvas.addEventListener('wheel', (event) => {
    event.preventDefault();
    setZoom(camera.targetZoom * (event.deltaY < 0 ? 1.12 : .89));
  }, { passive: false });

  $('#zoom-in').addEventListener('click', () => setZoom(camera.targetZoom * 1.18));
  $('#zoom-out').addEventListener('click', () => setZoom(camera.targetZoom / 1.18));
  $('#camera-reset').addEventListener('click', centerCamera);
  $('#follow-toggle').addEventListener('click', () => {
    followSelected = !followSelected;
    $('#follow-toggle').setAttribute('aria-pressed', String(followSelected));
    if (followSelected) centerCamera();
    else $('#follow-label').textContent = 'CAMERA FREE';
  });

  document.querySelectorAll('[data-dx]').forEach((button) => button.addEventListener('click', () => {
    moveSelected(Number(button.dataset.dx), Number(button.dataset.dy));
  }));
  document.addEventListener('keydown', (event) => {
    if ($('#page-town').hidden || event.altKey || event.ctrlKey || event.metaKey || event.repeat) return;
    // Arrow keys belong to the raw projection and form controls while reading/editing.
    const focus = document.activeElement;
    const mapFocused = focus === worldCanvas || focus?.matches('[data-dx]');
    if (!mapFocused && !(worldMap.hidden && focus === document.body)) return;
    const directions = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };
    if (directions[event.key]) {
      event.preventDefault();
      moveSelected(...directions[event.key]);
    }
  });

  $('#raw-toggle').addEventListener('click', (event) => {
    const open = worldMap.hidden;
    worldMap.hidden = !open;
    event.currentTarget.setAttribute('aria-expanded', String(open));
    event.currentTarget.innerHTML = open ? 'HIDE RAW ASP/1.0 <span>↗</span>' : 'VIEW RAW ASP/1.0 <span>↗</span>';
  });
}

function setZoom(value) {
  camera.targetZoom = Math.max(.4, Math.min(2.4, value));
  $('#zoom-label').textContent = `${Math.round(camera.targetZoom * 100)}%`;
}

function centerCamera() {
  const agent = worldEntities(currentState).find((entity) => entity.entity_id === selectedId());
  if (agent) {
    followSelected = true;
    camera.targetX = (agent.x + .5) * TILE;
    camera.targetY = (agent.y + .55) * TILE;
  } else {
    const width = Number(currentState?.place?.width) || mapRows[0]?.length || 12;
    const height = Number(currentState?.place?.height) || mapRows.length || 8;
    camera.targetX = width * TILE / 2;
    camera.targetY = height * TILE / 2;
  }
  $('#follow-label').textContent = followSelected ? `FOLLOWING ${selectedId().toUpperCase()}` : 'CAMERA FREE';
  $('#follow-toggle').setAttribute('aria-pressed', String(followSelected));
}

function resizeCanvas() {
  const rect = worldCanvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const width = Math.round(rect.width * ratio);
  const height = Math.round(rect.height * ratio);
  if (worldCanvas.width !== width || worldCanvas.height !== height) {
    worldCanvas.width = width;
    worldCanvas.height = height;
  }
  canvasContext.setTransform(ratio, 0, 0, ratio, 0, 0);
}

async function submitTurn(event) {
  event.preventDefault();
  if (!currentState) return;
  const input = $('#turn-input');
  const author = selectedId();
  const submitted = input.value;
  const acknowledgeSubmission = () => {
    if (turnDrafts.get(author) === submitted) turnDrafts.delete(author);
    if (agentSelect.value === author && input.value === submitted) input.value = '';
  };
  const button = $('#turn-submit');
  const reply = $('#agent-reply');
  const messageMode = $('#conversation-mode').checked;
  const generation = viewerGeneration;
  emotionTracks.set(selectedId(), {emotion: 'THINKING…', started: performance.now()});
  button.disabled = true;
  button.firstElementChild.textContent = messageMode ? 'Sending message…' : 'Listening to the world…';
  reply.hidden = true;
  reply.classList.remove('error');
  try {
    let result;
    if (messageMode) {
      let pending = pendingMessages.get(author);
      if (pending?.text !== submitted) {
        pending = {text: submitted, key: makeIdempotencyKey('ui-message')};
        pendingMessages.set(author, pending);
      }
      result = await request(`/api/conversations/${encodeURIComponent(selectedId())}/messages`, {
        method: 'POST',
        body: JSON.stringify({
          viewer: selectedId(),
          text: input.value,
          idempotency_key: pending.key,
        }),
      });
      pendingMessages.delete(author);
      result = result.turn;
    } else {
      result = await request('/api/agent-turn', {
        method: 'POST',
        body: JSON.stringify({ agent_id: selectedId(), input: input.value, idempotency_key: makeIdempotencyKey('ui-turn') }),
      });
    }
    acknowledgeSubmission();
    if (generation !== viewerGeneration) return;
    const outcome = result.accepted ? `World action: ${result.outcome}` : `No action accepted: ${result.outcome}`;
    reply.textContent = `${result.speech || 'The agent returned no speech.'}\n\n${outcome}`;
    if (result.speech) speechTracks.set(selectedId(), { text: result.speech, started: performance.now() });
    const action = result.proposed_action || result.action_event?.action || {};
    const kind = String(action.type || '').toUpperCase();
    recordEffect(selectedId(), result.accepted ? (kind === 'TAKE' ? 'PICKED UP ✦' : kind === 'MOVE' ? 'MOVED' : 'ACTION') : 'ACTION REJECTED', kind === 'TAKE' ? 'item' : 'action');
    reply.hidden = false;
    if (result.state) renderState(result.state);
    else await refresh();
  } catch (error) {
    // A JSON model failure from the conversation endpoint is terminal: the
    // user message was appended before the attempt. Do not retry that turn or
    // leave the persisted message in the composer as an unsent draft.
    const terminalMessage = messageMode && error.status === 503 && error.applicationError;
    if (terminalMessage) {
      pendingMessages.delete(author);
      acknowledgeSubmission();
    }
    if (generation !== viewerGeneration) return;
    reply.textContent = terminalMessage
      ? `Message saved, but no reply was produced: ${error.message} Send a new message for a new attempt.`
      : error.status === 404 && messageMode
      ? 'Conversation messages are not enabled by this server yet. Turn off “Send a message” to run a direct agent turn.'
      : error.message;
    reply.classList.add('error');
    reply.hidden = false;
  } finally {
    button.disabled = false;
    button.firstElementChild.textContent = 'Run agent turn';
  }
}

async function runSimulation(path, body) {
  const status = $('#wake-step-status');
  status.textContent = 'Working…';
  try {
    const result = await request(path, {
      method: 'POST',
      body: JSON.stringify({ ...body, idempotency_key: makeIdempotencyKey('ui-simulation') }),
    });
    if (result.simulation) $('#budget-status').textContent = `${String(result.simulation.status).toLowerCase()} · ${result.simulation.budget_remaining ?? '—'} calls remaining`;
    if (result.state) renderState(result.state);
    else await refresh();
    const results = result.results || [];
    status.textContent = results.length
      ? results.map((item) => `${item.agent_id || 'Agent'}: ${item.state || (item.accepted ? 'accepted' : 'completed')}${item.outcome ? ` · ${item.outcome}` : ''}`).join(' · ')
      : path.endsWith('/start') ? `Started a bounded run with a budget of ${body.model_call_budget} calls.`
      : path.endsWith('/step') ? 'No due wakes in this step.' : 'Pause command acknowledged.';
  } catch (error) {
    status.textContent = error.message;
  }
}

function switchViewer() {
  followSelected = true;
  if (currentState?.viewer?.agent_id !== agentSelect.value) {
    viewerGeneration++;
    liveController?.abort();
    liveViewer = null;
    currentState = null;
    eventCursor = 0;
    worldMap.textContent = 'Loading observation…';
    $('#agent-reply').textContent = '';
    $('#agent-reply').hidden = true;
    $('#turn-input').value = turnDrafts.get(agentSelect.value) || '';
    $('#wake-step-status').textContent = '';
    $('#memory-list').replaceChildren();
    $('#memory-status').textContent = 'Memory is context, not world state.';
    $('#agent-vitals').replaceChildren();
    $('#agent-mood-text').textContent = 'LOADING';
    $('#agent-name').textContent = agentSelect.value;
    $('#memory-viewer').textContent = agentSelect.value.toUpperCase();
    $('#next-wake').textContent = 'Loading…';
    renderInventory([]);
    renderEvents([]);
  }
  void refresh();
}

function setupWorldControls() {
  $('#turn-input').addEventListener('input', event => {
    turnDrafts.set(agentSelect.value || initialViewer, event.target.value);
  });
  agentSelect.addEventListener('change', switchViewer);
  $('#inspector-toggle').addEventListener('click', event => {
    const body = $('#inspector-body');
    body.hidden = !body.hidden;
    event.currentTarget.setAttribute('aria-expanded', String(!body.hidden));
    event.currentTarget.textContent = body.hidden ? '+' : '−';
  });
  $('#turn-form').addEventListener('submit', submitTurn);
  $('#queue-demo-wakes').addEventListener('click', async () => {
    const status = $('#wake-step-status');
    try {
      const result = await request('/api/scheduler/queue-demo', { method: 'POST', body: JSON.stringify({}) });
      status.textContent = `Queued ${result.queued.length} participant wakes. ${currentState?.simulation ? 'Step or start a bounded run.' : 'Run due wakes to spend model calls.'}`;
      await refresh();
    } catch (error) { status.textContent = error.message; }
  });
  $('#run-due-wakes').addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await request('/api/scheduler/run-due', { method: 'POST', body: JSON.stringify({ limit: 2 }) });
      const results = result.results || [];
      $('#wake-step-status').textContent = results.length
        ? results.map((item) => item.state === 'SUCCEEDED'
          ? `${item.agent_id}: turn completed · action ${item.accepted ? 'accepted' : 'rejected'} — ${item.outcome}`
          : `${item.agent_id}: ${item.state}${item.failure_code ? ` (${item.failure_code})` : ''}`).join(' · ')
        : 'No due wakes. Queue both agents or wait until a scheduled wake is due.';
      if (results.length) {
        for (const item of results) recordEffect(item.agent_id, item.accepted ? 'TURN COMPLETE' : 'TURN · ACTION REJECTED', 'action');
      }
      await refresh();
    } catch (error) {
      $('#wake-step-status').textContent = error.message;
    } finally { button.disabled = false; }
  });

  $('#simulation-start').addEventListener('click', () => {
    const budget = Number($('#model-budget').value);
    if (!Number.isInteger(budget) || budget < 1 || budget > 20) return showToast('Choose a finite model call budget from 1 to 20.');
    runSimulation('/api/simulation/start', { model_call_budget: budget });
  });
  $('#simulation-pause').addEventListener('click', () => runSimulation('/api/simulation/pause', {}));
  $('#simulation-step').addEventListener('click', () => {
    const maxTurns = Number($('#step-budget').value);
    if (!Number.isInteger(maxTurns) || maxTurns < 1 || maxTurns > 2) return showToast('A paused step must be bounded to 1 or 2 turns.');
    runSimulation('/api/simulation/step', { max_turns: maxTurns });
  });

  $('#events-tab').addEventListener('click', () => {
    $('#events-tab').classList.add('active');
    $('#memories-tab').classList.remove('active');
    $('#event-list').hidden = false;
    $('#memory-panel').hidden = true;
    $('#chronicle-caption').textContent = 'APPEND-ONLY WORLD EVENTS';
  });
  $('#memories-tab').addEventListener('click', () => {
    $('#memories-tab').classList.add('active');
    $('#events-tab').classList.remove('active');
    $('#event-list').hidden = true;
    $('#memory-panel').hidden = false;
    $('#chronicle-caption').textContent = 'VIEWER-FILTERED MEMORY';
  });
  $('#load-memories').addEventListener('click', loadMemories);
}

async function loadMemories() {
  const generation = viewerGeneration;
  const status = $('#memory-status');
  const list = $('#memory-list');
  status.textContent = 'Retrieving viewer-filtered context…';
  list.replaceChildren();
  try {
    const query = new URLSearchParams({ viewer: selectedId(), limit: '12', token_budget: '1200' });
    const result = await request(`/api/memory?${query}`);
    if (generation !== viewerGeneration) return;
    const items = result.items || [];
    status.textContent = items.length ? `${items.length} memories · ${result.context_manifest?.tokens_estimated ?? '—'} tokens estimated` : 'No memories matched this view.';
    for (const memory of items) {
      const item = document.createElement('li');
      item.textContent = memory.text || '(empty memory)';
      const meta = document.createElement('small');
      meta.textContent = `${memory.layer || 'MEMORY'} · ${memory.trust_class || 'CONTEXT'} · event ${memory.source_event_seq ?? '—'}`;
      item.append(meta);
      list.append(item);
    }
  } catch (error) {
    if (generation !== viewerGeneration) return;
    status.textContent = error.status === 404
      ? 'Memory retrieval is available when the M2/M3 memory endpoint is enabled.'
      : error.message;
  }
}

function setupResize() {
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(resizeCanvas).observe(worldCanvas);
  else window.addEventListener('resize', resizeCanvas);
}

setupSceneInteractions();
setupWorldControls();
setupResize();
loadWorldCatalog().then(refresh);
requestAnimationFrame(drawFrame);
