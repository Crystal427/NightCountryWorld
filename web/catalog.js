// World is encoded in the page URL, not mutable shared storage: concurrent tabs stay isolated.
const activePrefix = /^\/worlds\/(station|lanternflower)(?:\/|$)/.exec(location.pathname)?.[0].replace(/\/$/,'') || '';
const worldPath = path => activePrefix + path;
let initialViewer = 'rhea', workspaceRoster = [];
async function loadWorldCatalog(){
  const select = document.querySelector('#world-switch');
  try {
    const response=await fetch(worldPath('/api/workspace'));
    if(!response.ok)throw Error('catalog unavailable');
    const catalog=await response.json(), current=catalog.worlds.find(w=>w.key===catalog.active);
    initialViewer=current.default_viewer; workspaceRoster=current.participants;
    select.replaceChildren(...catalog.worlds.map(w=>new Option(w.name,w.key)));
    select.value=catalog.active;
    if(catalog.active==='lanternflower' && document.fonts) void document.fonts.load('12px "Town CJK"', '惠介');
    select.onchange=()=>{
      const dest=catalog.worlds.find(w=>w.key===select.value);
      if(dest)location.assign('/worlds/'+encodeURIComponent(dest.key)+'/'+location.hash);
    };
    document.querySelector('#world-title').textContent=current.name;
    document.querySelector('#scene-weather-name').textContent=catalog.active==='lanternflower'?'LANTERNFLOWER EVE':'LIGHT RAIN';
  }catch{
    select.replaceChildren(new Option('Current save','')); select.disabled=true;
  }
}
