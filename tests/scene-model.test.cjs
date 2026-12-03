const { test } = require('node:test');
const assert = require('node:assert/strict');
const { parseMapRows, visibleAgents, worldEntities, visibleContents } = require('../web/scene-model.js');
const { communityRecords } = require('../web/scene-model.js');

test('parse only the framed ASP map; do not fabricate terrain for missing observations', () => {
  const ascii = '[MAP]\n+----+\n|####|\n|#@.#|\n+----+\n\n[ENTITIES]\nA01|entity_id=rhea|';
  assert.deepEqual(parseMapRows({ascii}).map(row => row.join('')), ['####', '#@.#']);
  assert.deepEqual(parseMapRows({place:{width:16,height:8}}), []);
  assert.deepEqual(parseMapRows({map:{terrain:['.##']}, ascii}), [['.', '#', '#']]);
});

test('combine same-place summaries without duplicating actors or projecting a distant actor', () => {
  const state = {
    place:{place_id:'station'},
    entities:[{entity_id:'rhea',kind:'AGENT',x:2,y:2}],
    agents:[
      {agent_id:'rhea',place_id:'station',x:2,y:2},
      {agent_id:'mara',place_id:'station',x:8,y:2,facing:'WEST'},
      {agent_id:'archivist',place_id:'archives',x:1,y:2},
    ],
  };
  const entities = worldEntities(state);
  assert.deepEqual(entities.map(e => e.entity_id), ['rhea','mara']);
  assert.equal(entities[1].facing, 'WEST');
  assert.equal(state.entities.length, 1);
});

test('legacy views use only observed agents and never guess an absent viewer', () => {
  const state = {place:{place_id:'archives'},entities:[
    {entity_id:'mara',kind:'AGENT',x:2,y:3}, {entity_id:'book',kind:'ITEM',x:3,y:3},
  ]};
  assert.deepEqual(visibleAgents(state).map(a => [a.agent_id,a.x,a.y]), [['mara',2,3]]);
  assert.deepEqual(worldEntities(null), []);
});

test('commons inspector reflects signed roles, threaded rumors and the observed fixture state', () => {
  const lantern = {entity_id:'lamp', kind:'LANTERN', name:'Festival light', x:2, y:3,
    description:'Handmade', state:{builder:'nido',lit:false}};
  const state = { entities:[lantern], society:{
    groups:[{name:'Chapel crew', members:[{agent_id:'nido',role:'painter'}],
      plans:[{status:'agreed',goal:'Meet at dusk',pledges:[{agent_id:'nido',role:'make signs'}]}]}],
    notices:[{notice_id:2,category:'rumor',author:'nido',text:'At the chapel?',reply_to:1}],
  }};
  assert.deepEqual(communityRecords(state,'groups')[1], ['AGREED · Meet at dusk', 'nido: make signs']);
  assert.match(communityRecords(state,'notices')[0][1], /rumor by nido · reply to #1/);
  assert.equal(communityRecords(state,'fixtures')[0][0],'Festival light · unlit');
  lantern.state.lit = true;
  assert.equal(communityRecords(state,'fixtures')[0][0],'Festival light · lit');
  assert.deepEqual(communityRecords(null,'groups'),[]);
});

test('open containers expose only observed contents, not loose items on the same tile', () => {
  const chest = {entity_id:'chest', kind:'CONTAINER', state:{open:true}, x:5, y:2};
  const map = {entity_id:'map', kind:'ITEM', x:5, y:2};
  const loose = {...map, entity_id:'mug'};
  const state = {entities:[chest,map,loose], ascii:'*01|entity_id=map|kind=ITEM|state=inside a nearby container|visible=true'};
  assert.deepEqual(visibleContents(chest, state), [map]);
  assert.deepEqual(visibleContents({...chest, state:{open:false}}, state), []);
});
