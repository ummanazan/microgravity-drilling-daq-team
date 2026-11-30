'use strict';
/* Space background: star field, textured planet with orbit ring, or the radar grid for the "Radar" skin.
   Used by the app shell (one background behind every tab) and by the full Mission Control page at /mission.
   This file only draws pictures; it never touches run data or the server.

   Usage:
     const background = OrbitalBackground({
       canvas, video,                 // the <canvas> and optional <video> inside .bg-stage
       getSkin: () => 'orbital',      // current visual skin
       getEffects: () => 'static',    // 'off' | 'static' (draw once) | 'animated' (redraw every 100 ms)
       getCondition: () => '0.16',    // gravity condition key: picks the planet texture
       isActive: () => false,         // true while data is being acquired (animation runs a bit faster)
       counters: {backgroundDraws:0}, // optional, counts draws for browser performance checks
     });
     background.schedule();           // call after any setting changes
     background.draw();               // redraw once (for example after a window resize)
*/
window.OrbitalBackground = function createBackground(options) {
  const {canvas, video, getSkin, getEffects, getCondition, isActive} = options;
  const counters = options.counters || {backgroundDraws: 0};

  const CONDITION_CONFIG = {
    '0.16': {label:'Moon', texture:'/assets/textures/moon.jpg', video:'/assets/videos/moon.webm',
      palette:['#71dfd0','#91d9f4','#1e3f5a','#091524'], atmo:'rgba(113, 223, 208, 0.28)', rim:'rgba(145, 217, 244, 0.5)'},
    '0.38': {label:'Mars', texture:'/assets/textures/mars.jpg', video:'/assets/videos/mars.webm',
      palette:['#ff9e6b','#f1c47a','#7a2815','#240b06'], atmo:'rgba(255, 130, 90, 0.38)', rim:'rgba(255, 180, 120, 0.55)'},
    '0': {label:'Deep Space', texture:'/assets/textures/space.jpg', video:'/assets/videos/space.webm',
      palette:['#8ce2ff','#a68cff','#1d2f6f','#070c24'], atmo:'rgba(140, 226, 255, 0.22)', rim:'rgba(180, 160, 255, 0.45)'},
    '1': {label:'Earth', texture:'/assets/textures/earth.jpg', video:'/assets/videos/earth.webm',
      palette:['#56d9c2','#6ab8ff','#145266','#061b26'], atmo:'rgba(86, 217, 194, 0.42)', rim:'rgba(106, 184, 255, 0.6)'}
  };
  const conditionKey = () => {
    const key = String(getCondition() ?? '0.16');
    return CONDITION_CONFIG[key] ? key : '0.16';
  };

  // Textures load once and trigger a redraw when ready.
  const textureCache = {};
  function texture(key) {
    if (!textureCache[key]) {
      const img = new Image(); img.onload = () => draw(); img.src = CONDITION_CONFIG[key].texture; textureCache[key] = img;
    }
    return textureCache[key];
  }

  // The looping video is only used by the "Cinema" skin with animated effects.
  function updateMedia() {
    if (!video) return;
    const cfg = CONDITION_CONFIG[conditionKey()];
    if (getSkin() === 'cinema' && getEffects() === 'animated' && !document.hidden) {
      if (video.getAttribute('src') !== cfg.video) {
        video.src = cfg.video;
        video.play().catch(() => {});
      } else if (video.paused) {
        video.play().catch(() => {});
      }
    } else {
      video.pause();
      if (video.getAttribute('src')) {video.removeAttribute('src'); video.load();}
    }
  }

  // Animation state: pointer parallax, ripples, a fixed star field and points on the planet surface.
  const bg = {mx:innerWidth*0.5, my:innerHeight*0.5, tx:0, ty:0, cx:0, cy:0, t:0, ripples:[],
    stars:Array.from({length:180}, (_, i) => ({x:((i*73)%100)/100, y:((i*41)%100)/100, z:0.15+((i*19)%85)/100, r:0.5+((i*13)%22)/10})),
    surface:Array.from({length:260}, (_, i) => {
      const u = ((i*0.61803398875)%1)*Math.PI*2, v = Math.acos(1-2*((i+0.5)/260));
      return {x:Math.sin(v)*Math.cos(u), y:Math.cos(v), z:Math.sin(v)*Math.sin(u), s:1+((i*7)%15)/10};
    })};
  window.addEventListener('pointermove', event => {
    if (getEffects() !== 'animated' || document.hidden) return;
    bg.mx = event.clientX; bg.my = event.clientY;
    bg.tx = (event.clientX/Math.max(1, innerWidth)-0.5)*2;
    bg.ty = (event.clientY/Math.max(1, innerHeight)-0.5)*2;
    document.documentElement.style.setProperty('--mx', event.clientX+'px');
    document.documentElement.style.setProperty('--my', event.clientY+'px');
  });
  window.addEventListener('pointerdown', event => {
    if (getEffects() !== 'animated' || document.hidden) return;
    bg.ripples.push({x:event.clientX, y:event.clientY, r:4, a:0.75});
    if (bg.ripples.length > 6) bg.ripples.shift();
  });

  function drawTexturedPlanet(ctx, img, gx, gy, rad, rotY, cfg) {
    if (!img || !img.complete || img.naturalWidth === 0) return false;
    ctx.save();
    const atmoGrad = ctx.createRadialGradient(gx, gy, rad * 0.85, gx, gy, rad * 1.35);
    atmoGrad.addColorStop(0, cfg.atmo);
    atmoGrad.addColorStop(0.5, cfg.atmo.replace(/[\d\.]+\)$/, '0.08)'));
    atmoGrad.addColorStop(1, 'transparent');
    ctx.globalAlpha = 1;
    ctx.fillStyle = atmoGrad;
    ctx.beginPath();
    ctx.arc(gx, gy, rad * 1.35, 0, Math.PI * 2);
    ctx.fill();

    ctx.beginPath();
    ctx.arc(gx, gy, rad, 0, Math.PI * 2);
    ctx.clip();

    // Wrap the flat texture onto a sphere by drawing narrow vertical slices.
    const texW = img.naturalWidth;
    const texH = img.naturalHeight;
    const normRot = ((rotY / (Math.PI * 2)) % 1 + 1) % 1;
    const slices = 48;
    const sliceWidth = (rad * 2) / slices;
    for (let i = 0; i < slices; i++) {
      const sliceX = -rad + i * sliceWidth;
      const xNorm = Math.max(-0.999, Math.min(0.999, (sliceX + sliceWidth * 0.5) / rad));
      const theta = Math.asin(xNorm);
      const hHalf = Math.sqrt(Math.max(0, 1 - xNorm * xNorm)) * rad;
      if (hHalf <= 0) continue;
      const lonFrac = ((normRot + theta / (Math.PI * 2)) % 1 + 1) % 1;
      const sx = lonFrac * texW;
      const sw = Math.max(1, (texW / (Math.PI * 2)) * (sliceWidth / Math.max(0.1, hHalf * 1.2)));
      const drawW = Math.min(sw, texW - sx);
      ctx.drawImage(img, sx, 0, drawW, texH, gx + sliceX, gy - hHalf, sliceWidth + 0.6, hHalf * 2);
      if (drawW < sw) {
        ctx.drawImage(img, 0, 0, sw - drawW, texH, gx + sliceX + (drawW / sw) * sliceWidth, gy - hHalf, sliceWidth * (1 - drawW / sw) + 0.6, hHalf * 2);
      }
    }

    // Sunlight from the upper left, then a coloured rim.
    const sunAngle = -Math.PI * 0.22;
    const lx = gx + Math.cos(sunAngle) * rad * 0.42;
    const ly = gy + Math.sin(sunAngle) * rad * 0.42;
    const lightGrad = ctx.createRadialGradient(lx, ly, rad * 0.1, gx, gy, rad * 1.05);
    lightGrad.addColorStop(0, 'rgba(255, 255, 255, 0.16)');
    lightGrad.addColorStop(0.35, 'rgba(0, 0, 0, 0.0)');
    lightGrad.addColorStop(0.72, 'rgba(3, 7, 18, 0.72)');
    lightGrad.addColorStop(1, 'rgba(1, 4, 10, 0.97)');
    ctx.fillStyle = lightGrad;
    ctx.beginPath();
    ctx.arc(gx, gy, rad, 0, Math.PI * 2);
    ctx.fill();

    const rimGrad = ctx.createRadialGradient(gx, gy, rad * 0.82, gx, gy, rad);
    rimGrad.addColorStop(0, 'transparent');
    rimGrad.addColorStop(0.85, 'transparent');
    rimGrad.addColorStop(1, cfg.rim);
    ctx.fillStyle = rimGrad;
    ctx.beginPath();
    ctx.arc(gx, gy, rad, 0, Math.PI * 2);
    ctx.fill();

    ctx.restore();
    return true;
  }

  function draw() {
    if (!canvas) return;
    const skin = getSkin() || 'orbital';
    const effects = getEffects();
    if (skin === 'lab' || document.hidden || effects === 'off') return;
    counters.backgroundDraws++;
    const w = innerWidth, h = innerHeight;
    if (canvas.width !== w || canvas.height !== h) {canvas.width = w; canvas.height = h;}
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, w, h);
    if (effects === 'animated') bg.t += isActive() ? 0.022 : 0.008;
    bg.cx += (bg.tx-bg.cx)*0.07;
    bg.cy += (bg.ty-bg.cy)*0.07;
    const condKey = conditionKey();
    const cfg = CONDITION_CONFIG[condKey];
    const palette = skin === 'nebula' ? ['#c48aff','#ff7ce5','#2b1055','#120726'] : cfg.palette;

    // Faint deep-space photo behind everything.
    const spaceImg = texture('0');
    if (spaceImg && spaceImg.complete && spaceImg.naturalWidth > 0) {
      ctx.save();
      ctx.globalAlpha = skin === 'space' || condKey === '0' ? 0.42 : 0.18;
      ctx.drawImage(spaceImg, -bg.cx*32, -bg.cy*20, w+64, h+40);
      ctx.restore();
    }

    // Stars, with a soft "constellation" line to the pointer when animated.
    for (const s of bg.stars) {
      const px = ((s.x*w-bg.cx*55*s.z)%w+w)%w;
      const py = ((s.y*h-bg.cy*42*s.z)%h+h)%h;
      const dx = px-bg.mx, dy = py-bg.my, dist = Math.hypot(dx, dy);
      ctx.fillStyle = dist < 160 ? palette[0] : '#d9ecff';
      ctx.globalAlpha = 0.2+0.6*s.z*(0.65+0.35*Math.sin(bg.t*3+s.x*25));
      ctx.beginPath(); ctx.arc(px, py, s.r*(dist < 140 ? 1.5 : 1), 0, Math.PI*2); ctx.fill();
      if (dist < 145) {
        ctx.strokeStyle = palette[0]; ctx.globalAlpha = (1-dist/145)*0.32; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(bg.mx, bg.my); ctx.stroke();
      }
    }

    if (skin === 'orbital' || skin === 'cinema' || skin === 'space') {
      // Planet with an orbit ring: back half of the ring, planet, grid lines, front half and a satellite.
      const gx = w*0.74-bg.cx*34, gy = h*0.48-bg.cy*26, rad = Math.min(w, h)*(skin === 'space' ? 0.22 : 0.28);
      const tilt = -0.3+bg.cx*0.1;
      ctx.save(); ctx.translate(gx, gy); ctx.rotate(tilt);
      ctx.globalAlpha = 0.22; ctx.strokeStyle = palette[1]; ctx.lineWidth = 2.2;
      ctx.beginPath(); ctx.ellipse(0, 0, rad*1.62, rad*0.44, 0, Math.PI, Math.PI*2); ctx.stroke();
      ctx.globalAlpha = 0.12; ctx.lineWidth = 8;
      ctx.beginPath(); ctx.ellipse(0, 0, rad*1.48, rad*0.39, 0, Math.PI, Math.PI*2); ctx.stroke();
      ctx.restore();
      const rotY = bg.t*0.65+bg.cx*0.55, rotX = 0.32+bg.cy*0.28, cosY = Math.cos(rotY), sinY = Math.sin(rotY), cosX = Math.cos(rotX), sinX = Math.sin(rotX);
      const textured = drawTexturedPlanet(ctx, texture(condKey), gx, gy, rad, rotY, cfg);
      if (!textured) {
        // Fallback while the texture loads: gradient sphere with dotted surface points.
        const atmo = ctx.createRadialGradient(gx, gy, rad*0.82, gx, gy, rad*1.38);
        atmo.addColorStop(0, palette[0]+'44'); atmo.addColorStop(0.45, palette[2]+'33'); atmo.addColorStop(1, 'transparent');
        ctx.globalAlpha = 1; ctx.fillStyle = atmo; ctx.beginPath(); ctx.arc(gx, gy, rad*1.38, 0, Math.PI*2); ctx.fill();
        const bodyGrad = ctx.createRadialGradient(gx-rad*0.38, gy-rad*0.38, rad*0.06, gx+rad*0.15, gy+rad*0.15, rad*1.05);
        bodyGrad.addColorStop(0, palette[1]+'aa'); bodyGrad.addColorStop(0.35, palette[2]+'dd'); bodyGrad.addColorStop(0.85, palette[3]+'f5'); bodyGrad.addColorStop(1, '#02050bfa');
        ctx.fillStyle = bodyGrad; ctx.beginPath(); ctx.arc(gx, gy, rad, 0, Math.PI*2); ctx.fill();
        for (const pt of bg.surface) {
          const x1 = pt.x*cosY+pt.z*sinY, z1 = -pt.x*sinY+pt.z*cosY;
          const y2 = pt.y*cosX-z1*sinX, z2 = pt.y*sinX+z1*cosX;
          if (z2 > -0.1) {
            ctx.fillStyle = z2 > 0.55 ? palette[0] : palette[1];
            ctx.globalAlpha = Math.max(0.05, z2)*0.65;
            ctx.beginPath(); ctx.arc(gx+x1*rad, gy+y2*rad, pt.s*(0.6+0.6*z2), 0, Math.PI*2); ctx.fill();
          }
        }
      }
      ctx.strokeStyle = palette[0]; ctx.lineWidth = 1;
      for (let lat = -60; lat <= 60; lat += 30) {
        const rLat = Math.cos(lat*Math.PI/180)*rad, yLat = Math.sin(lat*Math.PI/180)*rad;
        ctx.globalAlpha = 0.18; ctx.beginPath();
        for (let a = 0; a <= 64; a++) {
          const th = a/64*Math.PI*2, x = rLat*Math.cos(th), z = rLat*Math.sin(th), y2 = yLat*cosX-z*sinX;
          if (a === 0) ctx.moveTo(gx+x, gy+y2); else ctx.lineTo(gx+x, gy+y2);
        }
        ctx.stroke();
      }
      for (let lon = 0; lon < 6; lon++) {
        const phi = rotY+lon*Math.PI/6;
        ctx.globalAlpha = 0.2; ctx.beginPath();
        for (let a = 0; a <= 64; a++) {
          const th = a/64*Math.PI*2, x0 = rad*Math.cos(th)*Math.cos(phi), y0 = rad*Math.sin(th), z0 = rad*Math.cos(th)*Math.sin(phi), y2 = y0*cosX-z0*sinX;
          if (a === 0) ctx.moveTo(gx+x0, gy+y2); else ctx.lineTo(gx+x0, gy+y2);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 0.45; ctx.strokeStyle = palette[0]; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(gx, gy, rad, 0, Math.PI*2); ctx.stroke();
      ctx.save(); ctx.translate(gx, gy); ctx.rotate(tilt);
      ctx.globalAlpha = 0.52; ctx.strokeStyle = palette[0]; ctx.lineWidth = 2.2;
      ctx.beginPath(); ctx.ellipse(0, 0, rad*1.62, rad*0.44, 0, 0, Math.PI); ctx.stroke();
      ctx.globalAlpha = 0.18; ctx.lineWidth = 8;
      ctx.beginPath(); ctx.ellipse(0, 0, rad*1.48, rad*0.39, 0, 0, Math.PI); ctx.stroke();
      const satA = bg.t*1.5, sx = Math.cos(satA)*rad*1.62, sy = Math.sin(satA)*rad*0.44;
      ctx.globalAlpha = 0.95; ctx.fillStyle = '#ffffff'; ctx.beginPath(); ctx.arc(sx, sy, 4, 0, Math.PI*2); ctx.fill();
      ctx.strokeStyle = palette[0]; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.arc(sx, sy, 9+Math.sin(bg.t*6)*3, 0, Math.PI*2); ctx.stroke();
      ctx.restore();
    } else if (skin === 'nebula') {
      // "Radar" skin: perspective grid and a sweeping radar scope.
      const horizon = h*0.62+bg.cy*18;
      ctx.strokeStyle = palette[0]; ctx.lineWidth = 1;
      for (let i = -12; i <= 12; i++) {
        ctx.globalAlpha = 0.18; ctx.beginPath();
        ctx.moveTo(w*0.5+i*28-bg.cx*25, horizon);
        ctx.lineTo(w*0.5+i*165-bg.cx*90, h); ctx.stroke();
      }
      for (let j = 0; j < 10; j++) {
        const p = ((j/10+(bg.t*0.35)%0.1));
        const y = horizon+Math.pow(p, 1.8)*(h-horizon);
        ctx.globalAlpha = 0.06+p*0.22; ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
      }
      const rx = w*0.76-bg.cx*20, ry = h*0.34-bg.cy*15, rr = Math.min(w, h)*0.19;
      ctx.globalAlpha = 0.22; ctx.beginPath(); ctx.arc(rx, ry, rr, 0, Math.PI*2); ctx.stroke();
      ctx.beginPath(); ctx.arc(rx, ry, rr*0.6, 0, Math.PI*2); ctx.stroke();
      ctx.globalAlpha = 0.45; ctx.beginPath(); ctx.moveTo(rx, ry);
      ctx.lineTo(rx+Math.cos(bg.t*2.4)*rr, ry+Math.sin(bg.t*2.4)*rr); ctx.stroke();
    }
    for (let i = bg.ripples.length-1; i >= 0; i--) {
      const rp = bg.ripples[i]; rp.r += 3.2; rp.a *= 0.94;
      ctx.globalAlpha = rp.a; ctx.strokeStyle = palette[0]; ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.arc(rp.x, rp.y, rp.r, 0, Math.PI*2); ctx.stroke();
      if (rp.a < 0.02) bg.ripples.splice(i, 1);
    }
    ctx.globalAlpha = 1;
  }

  // Draw once now; keep a 100 ms timer only while effects are "animated" and the window is visible.
  let timer = null;
  function schedule() {
    clearInterval(timer); timer = null;
    updateMedia(); draw();
    if (getEffects() === 'animated' && !document.hidden && getSkin() !== 'lab') timer = setInterval(draw, 100);
  }
  document.addEventListener('visibilitychange', schedule);
  window.addEventListener('resize', draw);

  return {draw, schedule};
};
