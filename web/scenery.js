// Non-interactive scenery outside the playable map. All distances are canvas pixels.
// Cache this static layer; rain, lighting, characters and objects animate above it.
function drawStationGrounds(ctx, width, height, tile) {
  const w = width * tile, h = height * tile, margin = tile * 5;
  const box = (x, y, dx, dy, color) => {
    ctx.fillStyle = color;
    ctx.fillRect(Math.round(x), Math.round(y), dx, dy);
  };
  const noise = (x, y) => {
    const n = Math.sin(x * 17.31 + y * 51.9) * 44873;
    return n - Math.floor(n);
  };
  const pine = (x, y, s) => {
    ctx.save(); ctx.translate(x, y); ctx.scale(s, s);
    box(-12, 3, 24, 4, '#152a29'); box(-3, -8, 7, 13, '#614a36');
    for (let level = 0; level < 3; level++) {
      const base = -4 - level * 11, size = 19 - level * 4;
      for (let r = 0; r < 6; r++) {
        const radius = Math.round(size * (6-r)/6);
        box(-radius, base - r*4, radius*2, 4, r < 2 ? '#193e38' : '#295749');
        box(-radius+1, base-r*4, Math.max(2, radius-1), 2, '#3c7159');
      }
      box(-size+4, base+1, 4, 2, '#426a4e');
    }
    ctx.restore();
  };
  box(-margin,-margin,w+2*margin,h+2*margin,'#263d36');
  for (let y=-margin; y<h+margin; y+=8) for (let x=-margin; x<w+margin; x+=9) {
    if (x>0 && y>0 && x<w-9 && y<h-8) continue;
    const n = noise(x,y);
    box(x+4*n, y+3*n, n>.9?4:2, 2, n>.73?'#486448':'#314b3d');
    if (n>.95) box(x+4,y+1,2,2,'#869058');
  }
  const tracks = (y) => {
    box(-margin,y-4,w+2*margin,38,'#3c423c');
    for (let x=-margin; x<w+margin; x+=13) {
      box(x,y,5,29,'#5a5146'); box(x,y,2,29,'#72664f');
      box(x+1,y+4,3,2,'#222c2c'); box(x+1,y+22,3,2,'#222c2c');
    }
    for (const offset of [5,21]) {
      box(-margin,y+offset,w+2*margin,4,'#454c48');
      box(-margin,y+offset,w+2*margin,2,'#89918a');
    }
  };
  tracks(-60);
  box(-12,-13,w+24,15,'#6d7567'); box(-12,-5,w+24,7,'#4a554f');
  for (let x=-10;x<w+12;x+=14) box(x,-11,8,2,'#d3b879');
  for (let row=0;row<2;row++) {
    const y=-170+row*72;
    for (let x=-margin+row*24;x<w+margin;x+=37)
      pine(x+noise(x,y)*12,y+noise(y,x)*15,1+noise(x,7)*.65);
  }
  box(-5,h,w+10,6,'#171e1b'); box(0,h+6,w,16,'#736c58');
  box(0,h+19,w,3,'#a69a76');
  for (let x=0; x<w; x+=29) box(x,h+7,1,10,'#5d5e50');
  for (let r=0;r<3;r++) for (let x=-margin+r*17;x<w+margin;x+=41)
    pine(x+9*noise(x,r),h+75+r*58+10*noise(r,x),.8+noise(x,r)*.64);
  for (let y=28;y<h;y+=50) {
    pine(-36-noise(17,y)*48,y,.8+noise(y,5)*.5);
    pine(w+47+noise(y,17)*38,y+15,1+noise(4,y)*.4);
  }
  // Enamel station board above the platform and two indicator lanterns.
  const sx = w*.46;
  box(sx-42,-34,3,21,'#473f34'); box(sx+38,-34,3,21,'#473f34');
  box(sx-49,-33,98,18,'#9c9c79'); box(sx-47,-31,94,14,'#253e39');
  ctx.fillStyle='#ece9c5'; ctx.font='bold 9px monospace, "Town CJK"';
  ctx.textAlign='center';ctx.fillText('THE LAST STOP',sx,-21);ctx.textAlign='start';
  for (const x of [tile*1.5,w-tile*1.5]) {
    box(x-1,-47,3,31,'#555e56'); box(x-4,-51,9,13,'#202d29');
    box(x-2,-49,5,5,'#f3bc69'); box(x-1,-48,3,2,'#fff1c5');
  }
}

// Rendering pipeline for the live observation.
function seeded(x, y, salt = 0) {
  const value = Math.sin(x * 127.1 + y * 311.7 + salt * 74.7) * 43758.5453;
  return value - Math.floor(value);
}

function drawFrame(timestamp) {
  requestAnimationFrame(drawFrame);
  const delta = Math.min(40, timestamp - (lastFrameTime || timestamp));
  lastFrameTime = timestamp;
  const rect = worldCanvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  resizeCanvas();
  const ctx = canvasContext;
  const width = rect.width;
  const height = rect.height;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = '#101a19';
  ctx.fillRect(0, 0, width, height);

  const ease = 1 - Math.pow(.001, delta / 1000);
  camera.zoom += (camera.targetZoom - camera.zoom) * (reducedMotion.matches ? 1 : ease);
  ctx.imageSmoothingEnabled = false;
  camera.x += (camera.targetX - camera.x) * ease;
  camera.y += (camera.targetY - camera.y) * ease;
  if (followSelected) {
    const agent = worldEntities(currentState).find((entity) => entity.entity_id === selectedId());
    if (agent) {
      const position = entityPosition(agent, timestamp);
      camera.targetX = position.x * TILE;
      camera.targetY = position.y * TILE + TILE * .05;
    }
  }

  ctx.save();
  ctx.translate(width / 2, height / 2);
  ctx.scale(camera.zoom, camera.zoom);
  ctx.translate(-camera.x, -camera.y);
  if (mapRows.length && currentState) drawWorld(ctx, timestamp);
  ctx.restore();
  if (!reducedMotion.matches && !currentState?.place?.tile_rows) drawRain(ctx, width, height, timestamp);
  drawAmbient(ctx, width, height);
}

function drawWorld(ctx, timestamp) {
  const rows = mapRows.length ? mapRows : [['#']];
  const height = rows.length;
  const width = Math.max(1, ...rows.map((row) => row.length));
  ctx.fillStyle = '#172221';
  ctx.fillRect(-TILE * 6, -TILE * 6, (width + 12) * TILE, (height + 12) * TILE);
  if (currentState.place?.place_id === 'station') {
    const margin = TILE * 5;
    if (!staticGround || staticGround.width !== width*TILE+margin*2 || staticGround.height !== height*TILE+margin*2) {
      staticGround = document.createElement('canvas');
      staticGround.width = width*TILE+margin*2;
      staticGround.height = height*TILE+margin*2;
      const g = staticGround.getContext('2d');
      g.translate(margin,margin);
      drawStationGrounds(g,width,height,TILE);
    }
    ctx.drawImage(staticGround,-margin,-margin);
  }
  drawGroundDetails(ctx, width, height, timestamp);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      if (currentState.place?.tile_rows) drawNovelTile(ctx,x,y,currentState.place.tile_rows[y][x],timestamp);
      else if (cellAt(x, y) === '#') drawWall(ctx, x, y);
      else drawFloor(ctx, x, y);
    }
  }
  if (!currentState.place?.tile_rows) drawRoomFurnishings(ctx, width, height, timestamp);

  const agents = new Map(visibleAgents(currentState).map((agent) => [agent.agent_id, agent]));
  const entities = worldEntities(currentState);
  for (const e of entities.filter(e => e.kind === 'LANTERN' && e.state?.lit)) {
    const x = (e.x + .5) * TILE, y = (e.y + .5) * TILE, radius = TILE * 1.25;
    const glow = ctx.createRadialGradient(x, y, 1, x, y, radius);
    glow.addColorStop(0, 'rgba(255,201,105,.55)'); glow.addColorStop(1, 'rgba(255,201,105,0)');
    ctx.fillStyle = glow; ctx.fillRect(x-radius, y-radius, radius*2, radius*2);
  }
  for (const entity of entities.sort((a,b) => a.y-b.y || Number(a.kind==='AGENT')-Number(b.kind==='AGENT'))) {
    const position = entityPosition(entity, timestamp);
    const agent = agents.get(entity.entity_id);
    if (entity.kind === 'AGENT') drawAgent(ctx, entity, agent, position, timestamp);
    else if (entity.kind === 'PORTAL') drawPortal(ctx, entity, position, timestamp);
    else if (entity.kind === 'CONTAINER') drawChest(ctx, entity, position, timestamp);
    else if (entity.kind === 'SIGN' || entity.kind === 'LANTERN') drawFixture(ctx, entity, position);
    else if (entity.kind === 'ITEM') {
      if (!isContained(entity, currentState)) drawItem(ctx, entity, position, timestamp);
    }
    else drawProp(ctx, entity, position);
  }
  drawMapLabel(ctx, width, height);
}

function drawGroundDetails(ctx, width, height, timestamp) {
  ctx.fillStyle = '#26302c';
  ctx.fillRect(0, 0, width * TILE, height * TILE);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      if (cellAt(x, y) === '#') continue;
      const px = x * TILE;
      const py = y * TILE;
      const floorColors = ['#615c49', '#69634e', '#5e5947', '#64634d'];
      ctx.fillStyle = floorColors[Math.floor(seeded(x, y, 1) * floorColors.length)];
      ctx.fillRect(px, py, TILE, TILE);
      for (let plank = 0; plank < 4; plank++) {
        ctx.fillStyle = 'rgba(23, 33, 27, .29)';
        ctx.fillRect(px, py+plank*12, TILE, 1);
        ctx.fillRect(px+((x+plank+y)%3)*14+3, py+plank*12, 1, 12);
        ctx.fillStyle = 'rgba(222, 204, 145, .10)';
        ctx.fillRect(px+4+plank*3, py+plank*12+2, 22-plank*2, 1);
      }
      ctx.fillStyle = 'rgba(14, 19, 17, .28)';
      ctx.fillRect(px, py + TILE - 2, TILE, 2);
      ctx.fillRect(px + TILE - 2, py, 2, TILE);
      const grain = seeded(x, y, 2);
      ctx.fillStyle = grain > .5 ? 'rgba(212, 203, 166, .11)' : 'rgba(18, 24, 21, .2)';
      ctx.fillRect(px + 7 + Math.floor(grain * 18), py + 10 + Math.floor(seeded(y, x, 3) * 20), 2, 2);
      if (seeded(x, y, 4) > .73) {
        ctx.fillStyle = 'rgba(180, 158, 116, .1)';
        ctx.fillRect(px + 5, py + 5, 1, 1);
      }
    }
  }
  const place = currentState?.place?.place_id;
  if (place === 'station' || !place) {
    ctx.fillStyle = 'rgba(143, 111, 71, .15)';
    ctx.fillRect(TILE * 8.5, TILE * 4.55, TILE * 3.2, TILE * 1.2);
    ctx.strokeStyle = 'rgba(195, 164, 112, .3)';
    ctx.lineWidth = 1;
    ctx.strokeRect(TILE * 8.5 + .5, TILE * 4.55 + .5, TILE * 3.2 - 1, TILE * 1.2 - 1);
  }
  const lampGlow = .12 + (Math.sin(timestamp / 360) + 1) * .035;
  const lamp = ctx.createRadialGradient(TILE * 10.5, TILE * 2.5, 1, TILE * 10.5, TILE * 2.5, TILE * 2.1);
  lamp.addColorStop(0, `rgba(245, 190, 112, ${lampGlow})`);
  lamp.addColorStop(1, 'rgba(245, 190, 112, 0)');
  ctx.fillStyle = lamp;
  ctx.fillRect(TILE * 8.4, 0, TILE * 4.2, TILE * 5);
}

// The novel pack supplies authored visual tiles; collision and residents still come from the engine.
function drawNovelTile(ctx,x,y,kind,time){
  const a=x*TILE,b=y*TILE,n=seeded(x,y,23);
  const rect=(dx,dy,w,h,c)=>{ctx.fillStyle=c;ctx.fillRect(a+dx,b+dy,w,h);};
  if(kind==='#'){drawWall(ctx,x,y);return;}
  if(kind==='b'){rect(0,0,TILE,TILE,'#493d32');for(let row=0;row<3;row++){
    rect(2,row*15+12,44,3,'#a47c50');for(let k=0;k<7;k++)rect(3+k*6,row*15+3,4,9,['#6d735a','#a47a60','#59776c'][(x+y+k+row)%3]);}return;}
  if(kind==='T'){rect(0,0,TILE,TILE,'#354f3e');rect(18,25,9,20,'#674e38');
    rect(4,11,39,22,'#355d48');rect(10,4,26,29,'#4f7252');rect(14,4,12,8,'#698457');
    rect(11,18,6,3,'#849164');return;}
  if(kind==='r'){rect(0,0,TILE,TILE,'#745548');for(let r=0;r<4;r++){
    rect(0,11*r+7,48,3,'#99705b');rect((r%2)*12+5,11*r,2,8,'#583e35');}return;}
  if(kind==='~'){rect(0,0,TILE,TILE,'#385b62');const wave=Math.round(Math.sin(time/1100+n*5)*2);
    rect(5+wave,14,17,2,'#658286');rect(27-wave,34,12,2,'#567578');return;}
  if(kind==='g'){rect(0,0,TILE,TILE,n>.55?'#58774e':'#536f4b');for(let k=0;k<4;k++)
    rect(Math.floor(seeded(x,y,k)*42),Math.floor(seeded(y,x,k+5)*42),4,2,'#80935b');
    if(n>.8){rect(20,22,2,7,'#4c6043');rect(18,21,5,3,'#dbb66f');}return;}
  if(kind==='='||kind==='s'){rect(0,0,TILE,TILE,kind==='s'?'#977552':'#7f664b');
    for(let j=0;j<3;j++){rect(0,j*16+14,TILE,2,'#62523d');rect((x+j)%2*23,j*16,1,14,'#695841');}return;}
  rect(0,0,TILE,TILE,kind===':'?'#88846e':'#888571');for(let r=0;r<3;r++){
    rect(0,r*16+14,TILE,2,'#726e5e');rect((r%2)*16+10,r*16,2,15,'#77735e');}
}

function drawFloor(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.strokeStyle = 'rgba(13, 18, 16, .23)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(px + .5, py + TILE - .5);
  ctx.lineTo(px + TILE - .5, py + TILE - .5);
  ctx.moveTo(px + TILE - .5, py + .5);
  ctx.lineTo(px + TILE - .5, py + TILE - .5);
  ctx.stroke();
}

function drawWall(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = '#252d29';
  ctx.fillRect(px, py, TILE, TILE);
  ctx.fillStyle = y === 0 ? '#3a443b' : '#303832';
  ctx.fillRect(px + 1, py + 1, TILE - 2, TILE - 3);
  const row = Math.floor(seeded(x, y, 7) * 2);
  ctx.fillStyle = 'rgba(137, 146, 124, .14)';
  ctx.fillRect(px + 5, py + 9 + row * 15, TILE - 11, 1);
  ctx.fillRect(px + (seeded(x, y, 8) > .5 ? 15 : 31), py + 2, 1, 8);
  ctx.fillRect(px + (seeded(x, y, 9) > .5 ? 8 : 29), py + 24, 1, 13);
  ctx.fillStyle = 'rgba(9, 14, 13, .4)';
  ctx.fillRect(px, py + TILE - 4, TILE, 4);
  if (cellAt(x, y + 1) !== '#') {
    ctx.fillStyle = '#202823';
    ctx.fillRect(px, py + TILE - 1, TILE, 5);
    ctx.fillStyle = 'rgba(178, 152, 106, .22)';
    ctx.fillRect(px + 3, py + TILE - 2, TILE - 6, 1);
  }
}

function occupiedAt(x, y) {
  return worldEntities(currentState).some((entity) => entity.x === x && entity.y === y);
}

function drawRoomFurnishings(ctx, width, height, timestamp) {
  const station = currentState?.place?.place_id === 'station' || !currentState?.place?.place_id;
  if (station && width >= 12 && height >= 6) {
    drawBench(ctx, 7, 2, timestamp);
    drawWindow(ctx, 5, 0);
    drawWindow(ctx, 6, 0);
    drawCounter(ctx, 2, 5);
    if (!occupiedAt(11, 6)) drawShelf(ctx, 11, 6);
    if (!occupiedAt(10, 2)) drawLamp(ctx, 10, 2, timestamp);
    drawMat(ctx, 9, 5);
  } else if (width > 8 && height > 5) {
    drawShelf(ctx, 2, 2);
    drawDesk(ctx, 6, 4);
    drawLamp(ctx, Math.min(width - 3, 8), 1, timestamp);
  }
}

function drawBench(ctx, x, y, timestamp) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = 'rgba(7, 12, 10, .36)';
  ctx.fillRect(px + 7, py + 33, 35, 8);
  ctx.fillStyle = '#5b4432';
  ctx.fillRect(px + 6, py + 18, 36, 12);
  ctx.fillStyle = '#876247';
  ctx.fillRect(px + 7, py + 17, 34, 7);
  ctx.fillStyle = '#b1885b';
  ctx.fillRect(px + 9, py + 18, 29, 2);
  ctx.fillStyle = '#332a22';
  ctx.fillRect(px + 10, py + 30, 4, 8);
  ctx.fillRect(px + 34, py + 30, 4, 8);
  ctx.fillStyle = `rgba(228, 184, 114, ${.12 + Math.sin(timestamp / 360) * .025})`;
  ctx.fillRect(px + 22, py + 16, 3, 1);
}

function drawWindow(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = '#121b20';
  ctx.fillRect(px + 7, py + 7, 34, 28);
  ctx.fillStyle = '#293c41';
  ctx.fillRect(px + 10, py + 10, 28, 22);
  ctx.fillStyle = 'rgba(134, 177, 181, .3)';
  ctx.fillRect(px + 11, py + 11, 26, 1);
  ctx.fillStyle = '#b09e72';
  ctx.fillRect(px + 6, py + 6, 36, 3);
  ctx.fillRect(px + 6, py + 34, 36, 3);
  ctx.fillRect(px + 22, py + 8, 2, 27);
}

function drawCounter(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = 'rgba(7, 12, 10, .4)';
  ctx.fillRect(px + 5, py + 31, 39, 9);
  ctx.fillStyle = '#3d3429';
  ctx.fillRect(px + 5, py + 15, 38, 20);
  ctx.fillStyle = '#745a3c';
  ctx.fillRect(px + 4, py + 12, 40, 7);
  ctx.fillStyle = '#b08a56';
  ctx.fillRect(px + 5, py + 12, 38, 2);
  ctx.fillStyle = '#272820';
  ctx.fillRect(px + 10, py + 19, 29, 10);
  ctx.fillStyle = '#9a7650';
  ctx.fillRect(px + 13, py + 21, 3, 2);
}

function drawShelf(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = 'rgba(7, 12, 10, .35)';
  ctx.fillRect(px + 9, py + 34, 31, 7);
  ctx.fillStyle = '#493a2d';
  ctx.fillRect(px + 8, py + 10, 33, 27);
  ctx.fillStyle = '#876748';
  ctx.fillRect(px + 7, py + 9, 35, 4);
  ctx.fillRect(px + 9, py + 20, 31, 3);
  ctx.fillRect(px + 9, py + 29, 31, 3);
  for (let i = 0; i < 5; i += 1) {
    ctx.fillStyle = ['#72816c', '#9a7d51', '#536c6b', '#806752', '#9b8d69'][i];
    ctx.fillRect(px + 11 + i * 5, py + 14 + (i % 2), 3, 6);
    ctx.fillRect(px + 12 + i * 5, py + 24, 3, 4);
  }
}

function drawLamp(ctx, x, y, timestamp) {
  const px = x * TILE;
  const py = y * TILE;
  const shimmer = Math.sin(timestamp / 145) * 1.2;
  ctx.fillStyle = 'rgba(5, 8, 6, .35)';
  ctx.fillRect(px + 19, py + 35, 12, 4);
  ctx.fillStyle = '#493e2d';
  ctx.fillRect(px + 23, py + 18, 4, 18);
  ctx.fillStyle = '#8e764f';
  ctx.fillRect(px + 20, py + 16, 10, 3);
  ctx.fillStyle = '#d1aa66';
  ctx.fillRect(px + 20, py + 7 + shimmer, 10, 10);
  ctx.fillStyle = '#ffe0a0';
  ctx.fillRect(px + 23, py + 8 + shimmer, 4, 7);
  ctx.fillStyle = 'rgba(242, 185, 102, .2)';
  ctx.fillRect(px + 15, py + 15, 20, 2);
}

function drawMat(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = '#50453a';
  ctx.fillRect(px + 3, py + 8, TILE * 2 - 4, 28);
  ctx.fillStyle = '#78604a';
  ctx.fillRect(px + 5, py + 10, TILE * 2 - 8, 24);
  ctx.fillStyle = 'rgba(205, 173, 121, .45)';
  ctx.fillRect(px + 7, py + 12, TILE * 2 - 12, 1);
  ctx.fillRect(px + 7, py + 31, TILE * 2 - 12, 1);
  ctx.fillStyle = 'rgba(61, 50, 40, .45)';
  ctx.fillRect(px + 10, py + 16, TILE * 2 - 18, 13);
}

function drawDesk(ctx, x, y) {
  const px = x * TILE;
  const py = y * TILE;
  ctx.fillStyle = '#4e3c2e';
  ctx.fillRect(px + 6, py + 14, 36, 19);
  ctx.fillStyle = '#8b6846';
  ctx.fillRect(px + 5, py + 12, 38, 5);
  ctx.fillStyle = '#c1a16c';
  ctx.fillRect(px + 10, py + 13, 28, 1);
  ctx.fillStyle = '#292c25';
  ctx.fillRect(px + 11, py + 33, 4, 7);
  ctx.fillRect(px + 33, py + 33, 4, 7);
}

function entityPosition(entity, timestamp) {
  const track = entityTracks.get(entity.entity_id);
  if (!track) return { x: entity.x + .5, y: entity.y + .5, moving: false, facing: entity.facing || 'SOUTH' };
  const progress = Math.min(1, Math.max(0, (timestamp - track.start) / MOTION_MS));
  const eased = progress * progress * (3 - 2 * progress);
  return {
    x: track.fromX + .5 + (track.toX - track.fromX) * eased,
    y: track.fromY + .5 + (track.toY - track.fromY) * eased,
    moving: progress < 1,
    facing: entity.facing || track.facing || 'SOUTH',
  };
}

function drawAgent(ctx, entity, agent, position, timestamp) {
  const x = position.x * TILE;
  const y = position.y * TILE;
  const selected = entity.entity_id === selectedId();
  const moving = position.moving;
  const breath = moving || reducedMotion.matches ? 0 : Math.sin(timestamp / 410 + entity.entity_id.length) * 1.2;
  const step = moving ? Math.sin(timestamp / 42) * 2.2 : 0;
  const palettes = [
    { coat: '#536b70', shade: '#35484b', hair: '#382f2a', skin: '#d6b38e', scarf: '#b78362' },
    { coat: '#755a49', shade: '#49392f', hair: '#312a26', skin: '#d8b893', scarf: '#a17b58' },
    { coat: '#687458', shade: '#3d4b3d', hair: '#b08b5d', skin: '#d0ac84', scarf: '#9d7057' },
    { coat: '#6e617b', shade: '#403a4c', hair: '#4c3d35', skin: '#d7b091', scarf: '#967d9a' },
  ];
  const paletteIndex = [...entity.entity_id].reduce((sum, character) => sum + character.charCodeAt(0), 0) % palettes.length;
  const colors = palettes[paletteIndex];
  const profile = agent || {};
  const emotion = String(profile.emotion?.state || '').toUpperCase();
  const facing = String(profile.facing || position.facing || 'SOUTH').toUpperCase();

  ctx.fillStyle = 'rgba(4, 8, 7, .48)';
  ctx.beginPath();
  ctx.ellipse(x, y + 13, 14, 5, 0, 0, Math.PI * 2);
  ctx.fill();
  if (selected) {
    const pulse = .25 + (Math.sin(timestamp / 260) + 1) * .08;
    ctx.strokeStyle = `rgba(190, 215, 153, ${pulse})`;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.ellipse(x, y + 11, 18, 6, 0, 0, Math.PI * 2);
    ctx.stroke();
  }

  const bodyTop = y - 7 + breath;
  ctx.fillStyle = colors.shade;
  ctx.fillRect(x - 8, bodyTop + 5, 16, 15);
  ctx.fillStyle = colors.coat;
  ctx.fillRect(x - 7, bodyTop + 4, 14, 13);
  ctx.fillStyle = colors.scarf;
  ctx.fillRect(x - 6, bodyTop + 7, 12, 3);
  ctx.fillStyle = colors.shade;
  ctx.fillRect(x - 7, bodyTop + 16, 5, 7 + step);
  ctx.fillRect(x + 2, bodyTop + 16, 5, 7 - step);
  ctx.fillStyle = '#302c27';
  ctx.fillRect(x - 8, bodyTop + 21 + step, 6, 3);
  ctx.fillRect(x + 2, bodyTop + 21 - step, 6, 3);
  ctx.fillStyle = colors.skin;
  ctx.fillRect(x - 6, bodyTop - 7, 12, 12);
  ctx.fillStyle = colors.hair;
  ctx.fillRect(x - 7, bodyTop - 9, 14, 5);
  ctx.fillRect(x - 7, bodyTop - 5, 3, 5);
  ctx.fillRect(x + 4, bodyTop - 5, 3, 5);
  ctx.fillStyle = '#232620';
  if (facing === 'NORTH') {
    ctx.fillRect(x - 6, bodyTop - 7, 12, 8);
    ctx.fillStyle = '#a99c77';
    ctx.fillRect(x - 4, bodyTop - 1, 8, 1);
  } else if (facing === 'EAST') {
    ctx.fillRect(x + 2, bodyTop - 3, 2, 2);
  } else if (facing === 'WEST') {
    ctx.fillRect(x - 4, bodyTop - 3, 2, 2);
  } else {
    ctx.fillRect(x - 4, bodyTop - 2, 2, 2);
    ctx.fillRect(x + 2, bodyTop - 2, 2, 2);
  }

  drawNameplate(ctx, entity.name || entity.entity_id, x, y + 23, selected);
  const speech = speechText(profile.speech);
  const speechTrack = speechTracks.get(entity.entity_id);
  if (speechTrack && (speechTrack.text === speech || !speech)) {
    const age = timestamp - speechTrack.started;
    if (age < 7800) drawBubble(ctx, speechTrack.text, x, y - 36, false, Math.min(1, (7800 - age) / 700));
  }
  const emotionTrack = emotionTracks.get(entity.entity_id);
  const speechVisible = speechTrack && (speechTrack.text === speech || !speech) && timestamp - speechTrack.started < 7800;
  if (!speechVisible && emotionTrack && timestamp - emotionTrack.started < 5200) {
    drawBubble(ctx, emotionTrack.emotion.toLowerCase().replaceAll('_', ' '), x, y - 35, true, Math.min(1, (5200 - (timestamp - emotionTrack.started)) / 700));
  }
  if (emotion && emotion !== 'NEUTRAL' && emotion !== 'CALM' && emotion !== 'NONE') {
    drawEmotionBadge(ctx, emotion, x + 16, y - 13);
  }
  const effect = effects.get(entity.entity_id);
  if (effect) {
    const age = timestamp - effect.started;
    if (age < 1650) drawEffect(ctx, effect, x, y - 30, age);
    else effects.delete(entity.entity_id);
  }
}

function drawNameplate(ctx, name, x, y, selected) {
  ctx.font = 'bold 10px monospace, "Town CJK"';
  const width = ctx.measureText(name).width + 13;
  ctx.fillStyle = selected ? 'rgba(22, 34, 26, .94)' : 'rgba(17, 25, 22, .86)';
  ctx.fillRect(Math.round(x - width / 2), Math.round(y), width, 14);
  ctx.fillStyle = selected ? '#dce5c3' : '#bdc6b7';
  ctx.fillRect(Math.round(x - width / 2) + 1, Math.round(y), width - 2, 1);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(name, x, y + 7.5);
  ctx.textAlign = 'start';
}

function drawBubble(ctx, text, x, y, thought, opacity = 1) {
  const clipped = text.length > 42 ? `${text.slice(0, 40)}…` : text;
  ctx.font = '8px monospace, "Town CJK"';
  const width = Math.min(190, Math.max(60, ctx.measureText(clipped).width + 17));
  const height = 24;
  const left = Math.round(x - width / 2);
  const top = Math.round(y - height);
  ctx.globalAlpha = opacity;
  ctx.fillStyle = thought ? 'rgba(39, 47, 42, .96)' : 'rgba(229, 224, 199, .97)';
  ctx.strokeStyle = thought ? 'rgba(194, 204, 175, .6)' : 'rgba(83, 86, 70, .72)';
  ctx.lineWidth = 1;
  roundedRect(ctx, left, top, width, height, 5);
  ctx.fill();
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(x - 4, top + height - 1);
  ctx.lineTo(x, top + height + 5);
  ctx.lineTo(x + 3, top + height - 1);
  ctx.fill();
  ctx.fillStyle = thought ? '#d1d9c7' : '#343b31';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(clipped, x, top + height / 2 + 1, width - 10);
  ctx.textAlign = 'start';
  ctx.globalAlpha = 1;
}

function roundedRect(ctx, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + width - r, y);
  ctx.quadraticCurveTo(x + width, y, x + width, y + r);
  ctx.lineTo(x + width, y + height - r);
  ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
  ctx.lineTo(x + r, y + height);
  ctx.quadraticCurveTo(x, y + height, x, y + height - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function drawEmotionBadge(ctx, emotion, x, y) {
  const symbols = { HAPPY: '✦', SAD: '·', ANXIOUS: '!', CURIOUS: '?', ANGRY: '✹', LONELY: '…', AFRAID: '!' };
  const symbol = symbols[emotion] || '✧';
  ctx.fillStyle = 'rgba(17, 24, 20, .95)';
  ctx.fillRect(x - 7, y - 7, 15, 14);
  ctx.strokeStyle = 'rgba(215, 190, 128, .62)';
  ctx.strokeRect(x - 6.5, y - 6.5, 14, 13);
  ctx.fillStyle = '#e0c68f';
  ctx.font = '9px monospace, "Town CJK"';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(symbol, x + .5, y + .5);
  ctx.textAlign = 'start';
}

function drawEffect(ctx, effect, x, y, age) {
  const progress = age / 1650;
  const lift = progress * 18;
  const color = effect.kind === 'move' ? '#d6d797' : effect.kind === 'item' ? '#eac782' : '#d7b88a';
  ctx.globalAlpha = Math.max(.08, 1 - progress);
  ctx.font = '8px monospace, "Town CJK"';
  const width = ctx.measureText(effect.text).width + 12;
  ctx.fillStyle = 'rgba(15, 22, 18, .9)';
  ctx.fillRect(x - width / 2, y - lift - 8, width, 14);
  ctx.fillStyle = color;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(effect.text, x, y - lift - 1);
  ctx.textAlign = 'start';
  ctx.globalAlpha = 1;
}

function drawPortal(ctx, entity, position, timestamp) {
  const x = position.x * TILE;
  const y = position.y * TILE;
  const open = Boolean(entity.is_open ?? entity.state?.open ?? true);
  const pulse = .18 + (Math.sin(timestamp / 340) + 1) * .07;
  ctx.fillStyle = 'rgba(5, 10, 10, .55)';
  ctx.fillRect(x - 17, y + 10, 34, 7);
  ctx.fillStyle = '#344541';
  ctx.fillRect(x - 15, y - 17, 30, 28);
  ctx.fillStyle = '#60736a';
  ctx.fillRect(x - 11, y - 14, 22, 23);
  ctx.fillStyle = open ? `rgba(101, 169, 169, ${pulse})` : 'rgba(82, 97, 91, .42)';
  ctx.fillRect(x - 8, y - 10, 16, 18);
  ctx.fillStyle = '#203331';
  ctx.fillRect(x - 5, y - 7, 10, 16);
  ctx.fillStyle = open ? 'rgba(164, 220, 207, .7)' : 'rgba(134, 147, 132, .45)';
  ctx.fillRect(x - 12, y - 15, 24, 2);
  ctx.fillRect(x - 15, y - 12, 2, 19);
  ctx.fillRect(x + 13, y - 12, 2, 19);
  drawNameplate(ctx, entity.name || 'Passage', x, y + 15, false);
}

function drawChest(ctx, entity, position, timestamp) {
  const x = position.x * TILE;
  const y = position.y * TILE;
  const isOpen = Boolean(entity.state?.open);
  ctx.fillStyle = 'rgba(6, 9, 7, .45)';
  ctx.fillRect(x - 14, y + 9, 28, 7);
  ctx.fillStyle = '#433426';
  ctx.fillRect(x - 13, y - 4, 26, 16);
  ctx.fillStyle = '#7f5938';
  ctx.fillRect(x - 14, isOpen ? y - 11 : y - 7, 28, 8);
  ctx.fillStyle = '#a37a4b';
  ctx.fillRect(x - 12, isOpen ? y - 10 : y - 6, 24, 2);
  ctx.fillStyle = '#d1ab65';
  ctx.fillRect(x - 2, y + 1, 4, 6);
  if (isOpen) {
    ctx.fillStyle = `rgba(220, 177, 96, ${.15 + (Math.sin(timestamp / 290) + 1) * .04})`;
    ctx.fillRect(x - 7, y - 1, 14, 2);
  }
  drawNameplate(ctx, entity.name || 'Container', x, y + 18, false);
}

function drawItem(ctx, entity, position, timestamp) {
  const x = position.x * TILE;
  const y = position.y * TILE;
  const twinkle = .25 + (Math.sin(timestamp / 180 + entity.entity_id.length) + 1) * .14;
  ctx.fillStyle = 'rgba(239, 194, 112, .16)';
  ctx.fillRect(x - 11, y - 10, 22, 22);
  ctx.fillStyle = '#8c734e';
  ctx.fillRect(x - 7, y - 5, 14, 11);
  ctx.fillStyle = '#d8b271';
  ctx.fillRect(x - 6, y - 6, 12, 3);
  ctx.fillStyle = '#f3d795';
  ctx.fillRect(x - 1, y - 3, 3, 6);
  ctx.fillStyle = `rgba(255, 231, 172, ${twinkle})`;
  ctx.fillRect(x + 8, y - 10, 2, 2);
  drawNameplate(ctx, entity.name || 'Item', x, y + 11, false);
}

function drawFixture(ctx, entity, position) {
  const x = position.x * TILE, y = position.y * TILE;
  const rect = (dx, dy, w, h, color) => { ctx.fillStyle = color; ctx.fillRect(x+dx, y+dy, w, h); };
  rect(-12, 12, 24, 4, 'rgba(15,23,21,.5)');
  if (entity.kind === 'SIGN') {
    rect(-2, -5, 5, 20, '#61462e'); rect(-16,-14,32,19,'#59452e');
    rect(-14,-12,28,14,'#ddc597'); rect(-10,-8,20,2,'#795c3c'); rect(-10,-4,13,2,'#795c3c');
  } else {
    const lit = entity.state?.lit;
    rect(-2,-17,4,6,'#958465'); rect(-8,-13,16,4,'#584538'); rect(-10,-9,20,15,lit?'#d47d42':'#625d53');
    rect(-7,-9,14,15,lit?'#ffd589':'#878477'); rect(-4,-8,2,14,lit?'#ffefb5':'#6e6e61');
    rect(-8,6,16,4,'#634e39'); rect(-1,10,2,5,'#bc8553');
  }
  drawNameplate(ctx, entity.name, x, y + 17, false);
}

function drawProp(ctx, entity, position) {
  const x = position.x * TILE;
  const y = position.y * TILE;
  ctx.fillStyle = '#6f674d';
  ctx.fillRect(x - 9, y - 8, 18, 16);
  ctx.fillStyle = '#aa986b';
  ctx.fillRect(x - 7, y - 7, 14, 2);
  drawNameplate(ctx, entity.name || entity.entity_id, x, y + 11, false);
}

function drawMapLabel(ctx, width, height) {
  ctx.fillStyle = 'rgba(228, 219, 188, .24)';
  ctx.font = '8px monospace, "Town CJK"';
  ctx.textAlign = 'right';
  ctx.fillText(`${currentState?.place?.place_id || 'UNKNOWN'} · ${width}×${height}`, width * TILE - 8, height * TILE - 8);
  ctx.textAlign = 'start';
}

function drawRain(ctx, width, height, timestamp) {
  const count = Math.floor(width / 7);
  ctx.strokeStyle = 'rgba(173, 204, 199, .13)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let i = 0; i < count; i += 1) {
    const x = (i * 47 + timestamp / 58) % (width + 18) - 9;
    const y = (i * 83 + timestamp / 26) % height;
    ctx.moveTo(x, y);
    ctx.lineTo(x - 3, y + 9);
  }
  ctx.stroke();
}

function drawAmbient(ctx, width, height) {
  const shades = {
    day: 'rgba(205, 189, 132, .045)',
    dusk: 'rgba(139, 91, 61, .09)',
    dawn: 'rgba(66, 100, 120, .13)',
    night: 'rgba(15, 31, 45, .23)',
  };
  ctx.fillStyle = shades[sceneTime.phase] || shades.night;
  ctx.fillRect(0, 0, width, height);
  const glow = ctx.createRadialGradient(width * .62, height * .42, 12, width * .62, height * .42, Math.max(width, height) * .52);
  glow.addColorStop(0, 'rgba(231, 180, 105, .035)');
  glow.addColorStop(1, 'rgba(4, 9, 12, .28)');
  ctx.fillStyle = glow;
  ctx.fillRect(0, 0, width, height);
}
