(() => {
  const pages = {town:'Live Town',creator:'World Creator',agents:'Agents & Layered Memory',tools:'Tools & Research',ops:'Evolver & Ops'};
  const owner = $('#notebook-owner');
  let files = {}, notebookEpoch=0, recallEpoch=0, travelBusy=false, toolsEpoch=0, opsEpoch=0;
  function route() {
    const hash=location.hash.slice(1);
    if (hash === 'workspace-main') return;
    const page=Object.hasOwn(pages,hash) ? hash : 'town';
    for (const name of Object.keys(pages)) {
      $('#page-'+name).hidden=name!==page;
      const link=$(`.nav-link[href="#${name}"]`);
      if (name===page) link.setAttribute('aria-current','page'); else link.removeAttribute('aria-current');
    }
    $('#page-name').textContent=pages[page]; document.title=pages[page]+' · Night Country';
    window.scrollTo(0,0);
    if(page==='creator') studio.enter();
    if(page==='agents' && owner.value) void notebook();
    $('#access-bar').hidden=!['tools','ops','agents'].includes(page);
    if(!$('#access-bar').hidden) void accessStatus();
    if(page==='tools') void loadTools();
    if(page==='ops') void loadOps();
    if(page==='town' && currentState && !cameraInitialized) renderState(currentState);
  }
  function reason(e, feature) {
    if(e.status===401) return 'Authentication required. Connect a server-authorized control session.';
    if(e.status===403) return 'Access denied. This identity does not have the required grant.';
    if(e.status===404) return `${feature} is not available on this server.`;
    return e.message;
  }
  function record(title,detail) {
    const li=document.createElement('li'), small=document.createElement('small');
    li.append(document.createTextNode(String(title)));small.textContent=detail;li.append(small);return li;
  }
  const outgoing = s=>(s?.portals||[]).filter(p=>p.from_place_id===s.place.place_id);
  function updateTravel(s) {
    const portals=outgoing(s), sel=$('#destination'), old=sel.value;
    $('#travel-row').hidden=!portals.length;
    sel.replaceChildren(...portals.map(p=>new Option(s.places?.find(z=>z.place_id===p.to_place_id)?.name||p.to_place_id,p.portal_id)));
    if(portals.some(p=>p.portal_id===old)) sel.value=old;
    const p=portals.find(p=>p.portal_id===sel.value), actor=worldEntities(s).find(e=>e.entity_id===s.viewer.agent_id);
    const near=p && actor && Math.abs(actor.x-p.x)+Math.abs(actor.y-p.y)<=1;
    $('#travel').disabled=travelBusy || !p?.is_open || !near;
    $('#travel-hint').textContent=p ? (!p.is_open?'The portal is closed.':near?'Within reach. Travel moves the observed agent.':`Move next to the portal at ${p.x}, ${p.y} to travel.`) : '';
  }
  $('#destination').onchange=()=>updateTravel(currentState);
  $('#travel').onclick=async()=>{
    if(!currentState || travelBusy) return;
    const s=currentState, portal=$('#destination').value, gen=viewerGeneration; travelBusy=true;updateTravel(s);
    try {
      const r=await request('/api/actions',{method:'POST',body:JSON.stringify({actor_id:s.viewer.agent_id,expected_version:s.world.version,
        idempotency_key:makeIdempotencyKey('ui-travel'),action:{type:'TRAVERSE',portal_id:portal}})});
      if(gen===viewerGeneration) renderState(r.state);
    } catch(e){showToast(e.message);} finally{travelBusy=false;if(currentState)updateTravel(currentState);}
  };
  function snapshot(s) {
    updateTravel(s);
    const prior=owner.value, agents=workspaceRoster.length ? workspaceRoster : visibleAgents(s);
    owner.replaceChildren(...agents.map(a=>new Option(a.name||a.agent_id,a.agent_id)));
    if(agents.some(a=>a.agent_id===prior)) owner.value=prior;
    else owner.value=s.viewer.agent_id;
    if(prior!==owner.value && !$('#page-agents').hidden) void notebook();
    else if(!$('#page-agents').hidden && owner.value===s.viewer.agent_id) renderCharacterSheet($('#resident-sheet'),s);
  }
  document.addEventListener('worldsnapshot',e=>snapshot(e.detail));
  const topic=$('#notebook-file');
  topic.onchange=()=>{$('#notebook-text').textContent=files[topic.value]||'';};
  async function notebook() {
    const id=owner.value, epoch=++notebookEpoch; ++recallEpoch;
    files={};topic.replaceChildren();topic.onchange();$('#recall-results').replaceChildren();$('#recall-status').textContent='';
    if(!id) return;
    const sheet=$('#resident-sheet');
    if(currentState?.viewer.agent_id===id) renderCharacterSheet(sheet,currentState);
    else {
      sheet.textContent='Loading character sheet…';
      request('/api/state?'+new URLSearchParams({viewer:id})).then(s=>{
        if(epoch===notebookEpoch) renderCharacterSheet(sheet,s);
      }).catch(e=>{if(epoch===notebookEpoch)sheet.textContent=reason(e,'Character sheet');});
    }
    void residentContext(id, epoch);
    $('#notebook-status').textContent='Opening notebook…';
    try{
      const r=await request('/api/memory/notebook?'+new URLSearchParams({viewer:id,owner:id}));
      if(epoch!==notebookEpoch)return;
      files=r.files||{};topic.replaceChildren(...Object.keys(files).sort().map(name=>new Option(name,name)));
      topic.value=r.entrypoint||'MEMORY.md';topic.onchange();
      $('#notebook-status').textContent=`${id} · ${Object.keys(files).length} documents${r.truncated?' · latest 100 entries':''}`;
    }catch(e){if(epoch===notebookEpoch)$('#notebook-status').textContent=reason(e,'Layered notebook');}
  }
  owner.onchange=notebook;$('#notebook-refresh').onclick=notebook;
  $('#recall-form').onsubmit=async e=>{
    e.preventDefault();const epoch=++recallEpoch,id=owner.value;if(!id)return;
    const params=new URLSearchParams({viewer:id,query:$('#recall-query').value.trim(),limit:12,token_budget:1200});
    if($('#recall-layer').value) params.set('layer',$('#recall-layer').value);
    const status=$('#recall-status'), list=$('#recall-results');
    status.textContent='Retrieving context…';list.replaceChildren();
    try{
      const r=await request('/api/memory?'+params);if(epoch!==recallEpoch)return;
      list.replaceChildren(...r.items.map(m=>record(m.text,`${m.layer} · ${m.trust_class} · ${m.source_event_id||m.memory_id}`)));
      status.textContent=`${r.items.length} memories · ${r.context_manifest?.tokens_estimated??0} estimated tokens`;
    }catch(err){if(epoch===recallEpoch)status.textContent=reason(err,'Memory retrieval');}
  };
  // Authentication, if configured, is supplied by a trusted same-origin deployment.
  // Never pass selected viewer IDs as credentials or put bearer secrets in browser storage.
  const api=(path,body)=>request('/api/v1/'+path,body===undefined?{}:{method:'POST',body:JSON.stringify(body)});
  let identity=null, daemonBusy=false, daemonEpoch=0;
  const daemonButtons=Array.from($('#daemon-buttons').querySelectorAll('button'));
  const computeLine=a=>`weight ${a.weight} · priority ${a.priority} · rest ${a.min_rest_seconds}–${a.max_rest_seconds}s`;
  const contextLine=r=>`${r.summarized_turns}/${r.history_turns} turns summarized · history ≈${r.history_tokens_estimated}/${r.threshold_tokens} tokens · last prompt ${r.last_prompt_tokens??'—'}/${r.last_prompt_budget??r.allocation.token_budget}`;
  async function residentContext(id, epoch){
    const button=$('#context-compact'), feedback=$('#context-feedback');
    button.disabled=true;$('#tier-save').disabled=true;
    $('#context-summary').textContent='';$('#context-stats').textContent='Loading context…';feedback.textContent='';
    try{
      const r=await request('/api/context?'+new URLSearchParams({viewer:id}));
      if(epoch!==notebookEpoch)return;
      $('#context-tier').textContent=r.allocation.tier;$('#resident-tier').value=r.allocation.tier;
      $('#context-stats').textContent=computeLine(r.allocation)+' · '+contextLine(r);
      const view=await api('context/'+encodeURIComponent(id));
      if(epoch!==notebookEpoch)return;
      $('#context-summary').textContent=JSON.stringify({summary:view.summary,recent_turns:view.recent_turns},null,2);
      button.disabled=view.recent_turns.length<2;$('#tier-save').disabled=identity!=='operator';
      feedback.textContent=button.disabled?'Two or more recent turns are needed to compact.':'Full history stays in this save.';
    }catch(e){if(epoch===notebookEpoch)feedback.textContent=reason(e,'Resident context');}
  }
  async function changeResident(compact){
    const id=owner.value, epoch=notebookEpoch;
    $('#context-compact').disabled=true;$('#tier-save').disabled=true;
    try{
      if(compact) await api('context/'+encodeURIComponent(id)+'/compact',{});
      else await api('operator/daemon/importance',{agent_id:id,tier:$('#resident-tier').value});
      if(epoch===notebookEpoch)await notebook();
    }catch(e){if(epoch===notebookEpoch){await residentContext(id,epoch);$('#context-feedback').textContent=reason(e,'Resident context');}}
  }
  $('#context-compact').onclick=()=>changeResident(true);
  $('#tier-save').onclick=()=>changeResident(false);
  async function loadDaemon(){
    const epoch=++daemonEpoch;
    try{
      const {simulation:s,agents}=await request('/api/simulation/status');
      if(epoch!==daemonEpoch)return;
      const daemon=s.mode==='daemon', running=s.status==='RUNNING', paused=daemon&&s.status==='PAUSED';
      $('#daemon-state').textContent=`${s.mode} · ${s.status.toLowerCase()} · ${s.model_calls_used} calls${s.in_flight?' · in flight':''}`;
      const enable={start:!running&&!paused&&!s.in_flight,pause:daemon&&running,resume:paused&&!s.in_flight,stop:daemon&&(paused||running)};
      for(const b of daemonButtons)b.disabled=identity!=='operator'||daemonBusy||!enable[b.dataset.command];
      $('#daemon-min').disabled=$('#daemon-max').disabled=!enable.start||daemonBusy;
      if(daemon&&(running||paused)){$('#daemon-min').value=s.min_rest_seconds;$('#daemon-max').value=s.max_rest_seconds;}
      $('#daemon-roster').replaceChildren(...agents.map(r=>record(`${r.agent_id} · ${r.allocation.tier}`,
        computeLine(r.allocation)+' · '+contextLine(r)+(r.next_wake_utc?` · ${r.wake_state.toLowerCase()} ${formatDate(r.next_wake_utc)}`:''))));
    }catch(e){if(epoch===daemonEpoch)$('#daemon-feedback').textContent=reason(e,'Resident loop');}
  }
  for(const button of daemonButtons)button.onclick=async()=>{
    const cmd=button.dataset.command, body={};
    if(cmd==='start'){
      body.min_rest_seconds=Number($('#daemon-min').value);body.max_rest_seconds=Number($('#daemon-max').value);
      if(!window.confirm('Start recurring model calls without a call limit?'))return;
    }
    daemonBusy=true;daemonButtons.forEach(b=>b.disabled=true);
    try{await api('operator/daemon/'+cmd,body);$('#daemon-feedback').textContent='Loop command accepted.';}
    catch(e){$('#daemon-feedback').textContent=reason(e,'Resident loop');}
    finally{daemonBusy=false;await loadDaemon();void refresh();}
  };
  setInterval(()=>{if(!document.hidden&&!$('#page-ops').hidden&&!daemonBusy)void loadDaemon();},5000);
  async function accessStatus(){
    let subject;
    try {subject=(await api('session')).subject;} catch {}
    identity=subject;
    $('#daemon-access-hint').hidden=subject==='operator';
    if(!$('#page-ops').hidden)void loadDaemon();
    if(!$('#page-agents').hidden && owner.value)void residentContext(owner.value,notebookEpoch);
    $('#access-status').textContent = subject ? 'Control identity · '+subject : 'Control access · not connected';
    $('#access-disconnect').hidden=!subject;$('#access-form').hidden=!!subject;
  }
  $('#access-form').onsubmit=async e=>{
    e.preventDefault();const input=$('#access-secret'), value=input.value;input.value='';
    try {
      await api('session/connect',{pairing_code:value});
      await accessStatus(); if(!$('#page-tools').hidden) await loadTools();else if(!$('#page-ops').hidden)await loadOps();
    } catch(err){$('#access-status').textContent=reason(err,'Control access');}
  };
  $('#access-disconnect').onclick=async()=>{
    try { await api('session/disconnect',{}); location.reload(); }
    catch(err){$('#access-status').textContent=err.message;}
  };
  $('#proposal-create').onsubmit=async e=>{
    e.preventDefault();const b=e.target.querySelector('button');b.disabled=true;
    try {
      const result=await api('evolution/propose',{candidate:{style:$('#candidate-style').value,wake_minutes:Number($('#candidate-wake').value)},idempotency_key:makeIdempotencyKey('routine')});
      $('#proposal-id').value=result.result?.id || result.id;await inspect();
    } catch(err){$('#proposal').textContent=reason(err,'Evolution proposal');}
    finally{b.disabled=false;}
  };
  let mayResearch=false,reportBusy=false;
  const researchButton=()=>{$('#research-submit').disabled=!mayResearch||reportBusy;};
  async function loadTools(){
    const epoch=++toolsEpoch;
    mayResearch=false;researchButton();$('#tools-list').replaceChildren();$('#tools-status').textContent='Loading granted manifests…';
    try {
      const r=await api('tools');if(epoch!==toolsEpoch)return;const tools=r.tools||[];
      $('#tools-list').replaceChildren(...tools.map(t=>record(t.tool_id,`v${t.version} · ${t.capability} · ${t.effect_class}`)));
      $('#tools-status').textContent=`${tools.length} granted tools`;
      mayResearch=tools.some(t=>t.tool_id==='research.report');researchButton();
      if(!mayResearch) $('#research-status').textContent='The cited-report tool is not granted to this identity.';
      else if(!reportBusy) $('#research-status').textContent='';
    }catch(e){if(epoch!==toolsEpoch)return;$('#tools-status').textContent=reason(e,'Tool manifests');$('#research-status').textContent='A granted research.report tool is required.';}
  }
  $('#tools-refresh').onclick=loadTools;
  $('#research-form').onsubmit=async e=>{
    e.preventDefault();if(!mayResearch||reportBusy)return;reportBusy=true;researchButton();
    const out=$('#research-result'),status=$('#research-status');out.replaceChildren();status.textContent='Gathering cited evidence…';
    try {
      const r=await api('tools/invoke',{tool_id:'research.report',arguments:{query:$('#research-query').value.trim()},idempotency_key:makeIdempotencyKey('research')});
      const report=r.result;const summary=document.createElement('p');summary.textContent=report.summary;
      const citations=document.createElement('ol');citations.className='records';
      citations.append(...(report.citations||[]).map(c=>record(c.excerpt||c.title||c.source_id,[c.source_id,c.url,c.retrieved_at].filter(Boolean).join(' · '))));
      out.append(summary,citations);status.textContent='Artifact · '+report.artifact_id;
    }catch(err){status.textContent=reason(err,'Research');}finally{reportBusy=false;researchButton();}
  };
  async function loadOps(){
    void loadDaemon();
    const epoch=++opsEpoch;
    await Promise.all(['health','metrics','policy','trace'].map(async k=>{
      const el=$('#ops-'+k);el.textContent='Loading…';
      try{const r=await api(k==='trace'?'trace?after_seq=0':k);if(epoch===opsEpoch)el.textContent=JSON.stringify(r,null,2);}
      catch(e){if(epoch===opsEpoch)el.textContent=reason(e,k.charAt(0).toUpperCase()+k.slice(1));}
    }));
  }
  $('#ops-refresh').onclick=loadOps;
  let inspected=null, proposalEpoch=0, gateBusy=false;
  $('#proposal-id').oninput=()=>{++proposalEpoch;inspected=null;$('#gate-actions').hidden=true;$('#proposal').textContent='';};
  async function inspect(){
    const id=$('#proposal-id').value.trim(), epoch=++proposalEpoch;
    inspected=null;$('#gate-actions').hidden=true;
    if(!/^[a-zA-Z0-9_-]{1,120}$/.test(id)){ $('#proposal').textContent='Enter a valid proposal ID.';return; }
    try{
      const r=await api('evolution/'+id);if(epoch!==proposalEpoch)return;
      inspected=id;$('#proposal').textContent=JSON.stringify(r,null,2);$('#gate-actions').hidden=false;
    }catch(e){if(epoch===proposalEpoch)$('#proposal').textContent=e.status===404?'Proposal or evolution service not found.':reason(e,'Evolution gates');}
  }
  $('#evolution-form').onsubmit=e=>{e.preventDefault();if(!gateBusy) void inspect();};
  $('#apply-gate').onclick=async()=>{
    const id=inspected,gate=$('#gate').value;
    if(!id||gateBusy||!window.confirm(`Run the ${gate} gate on ${id}?`))return;
    gateBusy=true;$('#apply-gate').disabled=true;$('#proposal-id').disabled=true;
    try{await api(`operator/evolution/${id}/${gate}`,{});await inspect();void loadOps();}
    catch(e){$('#proposal').textContent=reason(e,'Evolution gate');}
    finally{gateBusy=false;$('#apply-gate').disabled=false;$('#proposal-id').disabled=false;}
  };
  window.addEventListener('hashchange',route);
  if(currentState)snapshot(currentState);
  route();
})();
