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

if (typeof module !== "undefined") module.exports = { parseMapRows, visibleAgents, worldEntities, visibleContents };
