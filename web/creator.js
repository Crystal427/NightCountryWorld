// The preview is server-rendered from the saved blueprint. Never inject SVG or model text as HTML.
const studio = (() => {
  const root = '/api/creator/templates';
  let catalog = null, template = null, projection = 'svg', busy = false, dirty = false;
  const message = text => { $('#studio-message').textContent = text; };
  function paint() {
    const bp = template?.blueprint || catalog?.starter;
    const published = template?.status === 'PUBLISHED';
    $('#studio-state').textContent = template ? `v${template.revision} · ${template.status.replaceAll('_',' ')}` : 'UNSAVED';
    const projected = template || catalog?.starter_view;
    const image = $('#plan-image');
    image.hidden = !projected;
    $('#plan-empty').hidden = !!projected;
    if (projected) {
      image.src = projection === 'png' ? projected.png : 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(projected.svg);
      image.alt = `${bp.name} · ${projection.toUpperCase()} projection`;
    } else image.removeAttribute('src');
    $('#show-vector').setAttribute('aria-pressed', String(projection === 'svg'));
    $('#show-pixels').setAttribute('aria-pressed', String(projection === 'png'));
    $('#plan-size').textContent = projected ? `${template ? '' : 'Starter · '}${bp.terrain[0].length} × ${bp.terrain.length} tiles · ${bp.entities.length} entities` : 'No saved projection';
    $('#plan-digest').textContent = projected ? `SHA256 / ${projected.png_sha256.slice(0,10)}` : '';
    $('#entity-index').replaceChildren(...(bp?.entities || []).map(e => {
      const item = document.createElement('li'); item.dataset.kind = e.kind;
      item.textContent = `${e.name} · ${e.x},${e.y}`; item.title = `${e.kind} / ${e.id}`; return item;
    }));
    if (!dirty) $('#blueprint-json').value = bp ? JSON.stringify(bp,null,2) : '';
    const checks = template?.checks;
    $('#geometry').textContent = checks ? `${checks.passed ? 'Geometry passed' : 'Geometry needs revision'} · ${checks.reachable}/${checks.walkable} reachable tiles` : 'Checks run on the saved layout.';
    $('#geometry-issues').replaceChildren(...(checks?.issues || []).map(t => { const li=document.createElement('li'); li.textContent=t; return li; }));
    const review = template?.review;
    const evidence = $('#review-evidence'); evidence.hidden = !review;
    evidence.textContent = review ? [`${review.decision} · ${review.model} · ${review.mode === 'image' ? 'PNG snapshot' : 'text grid'} · v${review.revision}`,review.summary,...review.findings].join('\n') : '';
    $('#new-template').disabled = busy;
    $('#template-list').disabled = busy;
    $('#starter-template').disabled = busy || !!template || !bp || dirty;
    $('#plan-template').disabled = busy || published || dirty || !$('#design-brief').value.trim();
    $('#blueprint-json').readOnly = busy || published;
    $('#save-blueprint').disabled = busy || published || !bp || !dirty;
    $('#review-template').disabled = busy || published || dirty || !template;
    $('#approve-template').disabled = busy || dirty || template?.status !== 'REVIEWED';
    $('#publish-template').disabled = busy || dirty || template?.status !== 'APPROVED';
  }
  async function library(selected) {
    catalog = await request(root);
    const choices = catalog.templates.map(t => new Option(`${t.name} · v${t.revision} · ${t.status.toLowerCase()}`,t.id));
    // An older open document can remain accessible even if outside the latest catalog page.
    if (selected && !choices.some(c=>c.value===selected)) choices.push(new Option('Current template',selected));
    $('#template-list').replaceChildren(new Option('New template',''),...choices);
    $('#template-list').value = selected || '';
  }
  async function open(id) {
    if (busy) return;
    if (dirty && !window.confirm('Discard unsaved blueprint edits?')) { $('#template-list').value=template?.id || ''; return; }
    busy=true; paint(); message('Loading template library…');
    try {
      const next = id ? await request(`${root}/${id}`) : null;
      await library(id); template=next; dirty=false; message(''); $('#design-brief').value='';
    } catch(e) { message(e.message); $('#template-list').value=template?.id || ''; }
    finally { busy=false; paint(); }
  }
  async function command(op, fields={}) {
    if (busy) return;
    busy=true; paint(); message(['review','plan'].includes(op) ? 'Waiting for the agent…' : 'Saving…');
    const url = root + (template ? '/'+template.id : '') + (op === 'create' ? '' : '/'+op);
    try {
      const result=await request(url,{method:'POST',body:JSON.stringify({revision:template?.revision,...fields,idempotency_key:makeIdempotencyKey('studio')})});
      template=await request(root+'/'+result.id); dirty=false;
      await library(result.id);
      message(op==='publish' ? 'Published to the template library. The live world was not changed.' : op==='plan' ? 'Agent plan saved as a new revision.' : 'Saved.');
    } catch(e) {
      message(e.status===503 && op==='review' ? e.message+' No review recorded. For a text-only model, choose Tile grid explicitly.' : e.message);
    } finally { busy=false; paint(); }
  }
  $('#template-list').onchange = e=>open(e.target.value);
  $('#new-template').onclick = ()=>open('');
  $('#show-vector').onclick = ()=>{projection='svg'; paint();};
  $('#show-pixels').onclick = ()=>{projection='png'; paint();};
  $('#blueprint-json').oninput=()=>{dirty=true; paint();};
  $('#design-brief').oninput=paint;
  $('#starter-template').onclick=()=>command('create',{blueprint:catalog.starter});
  $('#save-blueprint').onclick=()=>{
    try { const blueprint=JSON.parse($('#blueprint-json').value); void command(template?'save':'create',{blueprint}); }
    catch { message('Blueprint must be valid JSON; edits were kept.'); }
  };
  $('#plan-template').onclick=()=>command('plan',{brief:$('#design-brief').value.trim()});
  $('#review-template').onclick=()=>command('review',{mode:$('#review-mode').value});
  $('#approve-template').onclick=()=>command('approve');
  $('#publish-template').onclick=()=>command('publish');
  return {enter(){if (!catalog && !busy) void open('');}};
})();
