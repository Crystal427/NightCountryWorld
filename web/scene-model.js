// Read only the entities and terrain in this viewer's observation.
function parseMapRows(state) {
  const structured = state.map?.terrain || state.map?.rows || state.terrain || state.place?.terrain;
  if (Array.isArray(structured) && structured.length) {
    return structured.map((row) => Array.isArray(row) ? row.map(String) : [...String(row)]);
  }

  const lines = String(state.ascii || '').split('\n');
  const mapIndex = lines.findIndex((line) => line.trim() === '[MAP]');
  if (mapIndex >= 0) {
    const rows = [];
    for (const line of lines.slice(mapIndex + 1)) {
      if (!line.trim()) break;
      if (/^\s*\|.*\|\s*$/.test(line)) rows.push([...line.trim().slice(1, -1)]);
    }
    if (rows.length) return rows;
  }

  return [];
}


function visibleAgents(state) {
  return state?.agents || state?.entities?.filter((entity) => entity.kind === 'AGENT').map((entity) => ({
    agent_id: entity.entity_id,
    name: entity.name,
    role: 'PARTICIPANT',
    place_id: state.place?.place_id,
    x: entity.x,
    y: entity.y,
  })) || [];
}

function worldEntities(state) {
  const entities = [...(state?.entities || [])];
  const ids = new Set(entities.map((entity) => entity.entity_id));
  for (const agent of visibleAgents(state)) {
    if (ids.has(agent.agent_id) || (agent.place_id && agent.place_id !== state.place?.place_id)) continue;
    entities.push({
      entity_id: agent.agent_id,
      kind: 'AGENT',
      name: agent.name || agent.agent_id,
      x: agent.x,
      y: agent.y,
      glyph: 'A',
      state: {},
      description: '',
      facing: agent.facing,
    });
  }
  return entities;
}


function isContained(entity, state) {
  if (entity.container_id || entity.state?.container_id) return true;
  const line = String(state?.ascii || '').split('\n').find(row => row.includes(`|entity_id=${entity.entity_id}|`));
  return Boolean(line?.includes('|state=inside a nearby container|'));
}

function visibleContents(container, state) {
  if (container.kind !== 'CONTAINER' || !container.state?.open) return [];
  return (state?.entities || []).filter(item => {
    if (item.kind !== 'ITEM' || !isContained(item, state)) return false;
    const parent = item.container_id || item.state?.container_id;
    return parent ? parent === container.entity_id : item.x === container.x && item.y === container.y;
  });
}

function communityRecords(state, tab) {
  const society = state?.society || {};
  if (tab === 'groups') return (society.groups || []).flatMap(group => [
    [group.name, group.members.map(m => m.agent_id + ' · ' + m.role).join(' / ')],
    ...group.plans.map(plan => [plan.status.toUpperCase() + ' · ' + plan.goal,
      plan.pledges.map(p => p.agent_id + ': ' + p.role).join(' / ')]),
  ]);
  if (tab === 'notices') return (society.notices || []).map(n => [n.text,
    '#' + n.notice_id + ' · ' + n.category + ' by ' + n.author + (n.reply_to ? ' · reply to #' + n.reply_to : '')]);
  if (tab === 'fixtures') return (state?.entities || []).filter(e => e.state?.builder).map(e => [
    e.name + ' · ' + (e.kind === 'SIGN' ? 'sign' : (e.state.lit ? 'lit' : 'unlit')),
    e.description + ' · ' + e.state.builder + ' · tile ' + e.x + ', ' + e.y,
  ]);
  if (tab === 'ties') {
    const self = state?.agents?.find(a => a.agent_id === state.viewer?.agent_id);
    return (self?.relationships || []).map(t => [t.agent_id,
      'Trust ' + Math.round(100 * t.trust) + '% · Affinity ' + Math.round(100 * t.affinity) + '%']);
  }
  return [];
}

if (typeof module !== "undefined") module.exports = { parseMapRows, visibleAgents, worldEntities, visibleContents, communityRecords };
