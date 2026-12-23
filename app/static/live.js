(function(){
  const page=document.querySelector('[data-live-page]');
  if(!page) return;

  const sessionsGrid=document.querySelector('[data-live-sessions]');
  const downloadsGrid=document.querySelector('[data-live-downloads]');
  const bandwidth=document.querySelector('[data-live-bandwidth]');
  const summary=document.querySelector('[data-live-summary]');
  const bars=document.querySelector('[data-live-bars]');
  const remaining=document.querySelector('[data-live-remaining]');
  const sync=document.querySelector('[data-live-sync]');
  const clientStatus=document.querySelector('[data-download-client]');
  const isAdmin=page.dataset.admin==='true';
  let timer=null;
  let inFlight=null;
  let lastSignature=null;

  const text=value=>value == null ? '' : String(value);
  const esc=value=>text(value).replace(/[&<>"']/g, char=>({
    '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
  }[char]));
  const enc=value=>encodeURIComponent(text(value));
  const number=value=>Number.isFinite(Number(value)) ? Number(value) : 0;
  const pct=value=>Math.max(0, Math.min(100, number(value)));
  const gb=value=>value ? `${(number(value)/1000000000).toFixed(2)} GB` : '—';
  const playbackTranscodeLabel=count=>`${count} playback transcode${count===1 ? '' : 's'}`;

  function signature(payload){
    const sessions=(payload.sessions||[]).map(s=>[
      s.session_key,s.session_id,s.library,s.storage,s.user,s.title,s.grandparent_title,s.state,s.view_offset,
      s.bandwidth,s.part_decision,s.transcode_decision,s.remote_public_address,s.machine_identifier
    ].join('|'));
    const downloads=(payload.downloads||[]).map(d=>[
      d.item_key,d.source,d.title,d.display_title,d.status,d.progress,d.message,d.timeleft,d.size_bytes,d.size_left_bytes,d.quality,d.indexer,d.speed_label,d.priority,d.controls
    ].join('|'));
    return sessions.concat(downloads).join('~');
  }

  function isEditing(){
    const active=document.activeElement;
    if(active && page.contains(active) && ['INPUT','TEXTAREA','SELECT'].includes(active.tagName)){
      return true;
    }
    if(page.querySelector('details[open]')) return true;
    return [...page.querySelectorAll('form[data-live-terminate] input[name="reason"]')]
      .some(input=>input.value.trim().length>0);
  }

  function setSyncStatus(text, kind){
    if(!sync) return;
    sync.textContent=text;
    sync.classList.toggle('paused', kind==='paused');
    sync.classList.toggle('bad', kind==='bad');
  }

  function renderStats(payload){
    const stats=payload.stats||{};
    const ops=payload.ops||{};
    const mbps=number(stats.total_mbps);
    const active=Number(stats.active_sessions||0);
    const paused=Number(stats.paused_sessions||0);
    const transcodes=Number(stats.transcodes||0);
    if(bandwidth) bandwidth.textContent=`${mbps.toFixed(1)} Mb/s`;
    if(summary) summary.textContent=`${active} playing${paused ? ` · ${paused} paused` : ''}${transcodes ? ` · ${playbackTranscodeLabel(transcodes)}` : ''}`;
    if(remaining) remaining.textContent=`${(payload.downloads||[]).length} in queue · ${ops.remaining_label||'0 B'} left`;
    if(clientStatus) clientStatus.textContent=`${ops.client_status||'Not connected'} · ${ops.queue_speed_label||'—'} queue speed`;
    if(bars){
      bars.innerHTML=(stats.bars||[]).map((h, index)=>
        `<i style="height:${pct(h)}%; animation-delay:-${index*0.19}s"></i>`
      ).join('');
    }
  }

  function streamTitle(s){
    return s.grandparent_title || s.title || 'Untitled';
  }

  function subhead(s){
    if(!s.grandparent_title) return '';
    return `<p class="subhead">${esc(s.parent_title||'')} · ${esc(s.title||'')}</p>`;
  }

  function isLocal(s){
    return s.local==='1' && s.secure==='1' && s.relayed==='0';
  }

  function stopForm(s){
    if(!isAdmin || !s.session_id) return '';
    return `<form method="post" action="/live/terminate" data-live-terminate><input type="hidden" name="session_id" value="${esc(s.session_id)}"><input name="reason" placeholder="Message if stopping" autocomplete="off"><button class="stop-button" type="submit">Stop</button></form>`;
  }

  function banOptions(s){
    if(!isAdmin) return '';
    const userPath=enc(s.user);
    const ip=s.remote_public_address||'';
    const ipLabel=s.isp||s.org||s.ptr||ip;
    const device=s.machine_identifier||'';
    const deviceLabel=s.product||s.player||s.device||device;
    return `<details class="moderation-menu"><summary>Ban options for ${esc(s.user)}</summary><div>
      ${ip ? `<form method="post" action="/users/${userPath}/blocks"><input type="hidden" name="block_type" value="ip"><input type="hidden" name="value" value="${esc(ip)}"><input type="hidden" name="label" value="${esc(ipLabel)}"><input type="hidden" name="message" value="The IP address you are connecting from is banned. Please contact your server administrator."><input type="hidden" name="return_to" value="/users/${userPath}?tab=bans"><button class="quiet-warn" type="submit">Ban this IP for ${esc(s.user)}</button></form>` : ''}
      ${device ? `<form method="post" action="/users/${userPath}/blocks"><input type="hidden" name="block_type" value="device"><input type="hidden" name="value" value="${esc(device)}"><input type="hidden" name="label" value="${esc(deviceLabel)}"><input type="hidden" name="message" value="The device you are connecting from is banned. Please contact your server administrator."><input type="hidden" name="return_to" value="/users/${userPath}?tab=bans"><button class="quiet-warn" type="submit">Ban this device</button></form>` : ''}
      <a class="quiet-link" href="/users/${userPath}?tab=bans">Open ${esc(s.user)} bans</a>
    </div></details>`;
  }

  function sessionCard(s){
    const progress=s.duration ? pct(number(s.view_offset)/number(s.duration)*100) : 0;
    const local=isLocal(s);
    const actions=isAdmin ? `<div class="stream-actions calm-actions">${stopForm(s)}${banOptions(s)}</div>` : '';
    const art=s.thumb ? ` style="background-image:url('/plex-image?path=${enc(s.thumb)}')"` : '';
    return `<article class="stream-card">
      <div class="art"${art}></div>
      <div class="stream-body">
        <p class="eyebrow">${esc(s.user)} · ${esc(s.state)}${s.library ? ' · '+esc(s.library) : ''}${s.storage && s.storage !== 'unknown' ? ' · '+esc(s.storage.toUpperCase()) : ''}</p>
        <h2>${esc(streamTitle(s))}</h2>
        ${subhead(s)}
        <div class="progress"><span style="width:${progress}%"></span></div>
        <ul class="facts">
          <li><b>Client:</b> ${esc(s.product)} on ${esc(s.device)}</li>
          <li><b>Device ID:</b> ${esc(s.machine_identifier||'—')}</li>
          <li><b>Reach:</b> ${local ? 'Local' : 'Remote'}</li>
          ${local ? `<li><b>LAN IP:</b> ${esc(s.player_address||'—')}</li>` : ''}
          <li><b>Public IP:</b> ${esc(s.remote_public_address||'—')}</li>
          <li><b>PTR:</b> ${esc(s.ptr||'—')}</li>
          <li><b>ISP:</b> ${esc(s.isp||s.org||'Private network')}</li>
          <li><b>Bandwidth:</b> ${s.state==='paused' ? 'Paused - not counted' : `${esc(s.bandwidth)} kbps`}</li>
          <li><b>Decision:</b> ${esc(s.part_decision)} / ${esc(s.transcode_decision)}</li>
          <li><b>Media:</b> ${esc(s.resolution)} ${esc(s.video_codec)} · ${esc(s.container)}</li>
        </ul>
        ${actions}
        <details><summary>More</summary><dl>
          <dt>Library</dt><dd>${esc(s.library)}</dd>
          <dt>Client</dt><dd>${esc(s.product)} ${esc(s.version)} · ${esc(s.platform)} ${esc(s.platform_version)}</dd>
          <dt>Local IP</dt><dd>${esc(s.player_address||'—')}</dd>
          <dt>Public IP</dt><dd>${esc(s.remote_public_address||'—')}</dd>
          <dt>Security</dt><dd>local=${esc(s.local)} secure=${esc(s.secure)} relayed=${esc(s.relayed)}</dd>
          <dt>Audio</dt><dd>${esc(s.audio_stream_title)}</dd>
          <dt>File</dt><dd>${esc(s.file)}</dd>
          <dt>Size</dt><dd>${esc(gb(s.file_size))}</dd>
          <dt>Session</dt><dd>${esc(s.session_key)} / ${esc(s.session_id)}</dd>
        </dl></details>
      </div>
    </article>`;
  }

  function downloadControls(item){
    if(!isAdmin) return '';
    if(!item.controls) return '<td><span class="muted">—</span></td>';
    const paused=text(item.status).toLowerCase()==='paused';
    const options=[['-1','Low'],['0','Normal'],['1','High']].map(([value,label])=>`<option value="${value}" ${item.priority===label ? 'selected' : ''}>${label}</option>`).join('');
    return `<td><div class="download-controls"><form method="post" action="/live/downloads/control"><input type="hidden" name="download_id" value="${esc(item.download_id)}"><button name="action" value="${paused ? 'resume' : 'pause'}" aria-label="${paused ? 'Resume' : 'Pause'} ${esc(item.display_title||item.title)}">${paused ? 'Resume' : 'Pause'}</button></form><details><summary>Priority</summary><form method="post" action="/live/downloads/control"><input type="hidden" name="download_id" value="${esc(item.download_id)}"><input type="hidden" name="action" value="priority"><select name="priority" aria-label="Priority for ${esc(item.display_title||item.title)}">${options}</select><button>Set</button></form></details></div></td>`;
  }

  function downloadRow(item){
    const title=item.display_title||item.title||'Unknown title';
    const progress=item.progress==null ? null : pct(item.progress);
    const status=text(item.status||'Unknown').replace(/([a-z])([A-Z])/g,'$1 $2').replace(/_/g,' ');
    return `<tr id="download-${esc(item.download_id||item.item_key)}">
      <td class="download-name"><strong>${esc(title)}</strong><span class="download-source">${esc(item.source)}${item.quality ? ` · ${esc(item.quality)}` : ''}</span><details class="download-details"><summary>Release details</summary><p>${esc(item.title)}</p>${item.indexer ? `<p>Indexer: ${esc(item.indexer)}</p>` : ''}${item.client ? `<p>${esc(item.client)} · ${esc(item.category||'No category')} · ${esc(item.priority||'Normal')} priority</p>` : ''}${item.size_left_bytes != null ? `<p>${esc(gb(item.size_left_bytes))} remaining</p>` : ''}</details>${item.message ? `<p class="download-warning">${esc(item.message)}</p>` : ''}</td>
      <td><span class="download-state">${esc(status)}</span></td>
      <td class="download-progress">${progress==null ? '<span>Not reported</span>' : `<span>${Math.round(progress)}%</span><progress max="100" value="${progress}" aria-label="Progress for ${esc(title)}"></progress>`}</td>
      <td class="download-number">${esc(gb(item.size_bytes))}</td>
      <td class="download-number">${esc(item.speed_label||'—')}<small>${esc(item.timeleft||'—')}</small></td>${downloadControls(item)}
    </tr>`;
  }

  function renderPayload(payload){
    renderStats(payload);
    if(isEditing()){
      setSyncStatus('Updates paused while viewing details or editing', 'paused');
      return;
    }
    const nextSignature=signature(payload);
    if(nextSignature===lastSignature){
      setSyncStatus('Updates automatically', 'ok');
      return;
    }
    lastSignature=nextSignature;
    if(sessionsGrid){
      const sessions=payload.sessions||[];
      sessionsGrid.innerHTML=sessions.length ? sessions.map(sessionCard).join('') : '<p class="playback-empty">No one is watching right now.</p>';
    }
    if(downloadsGrid){
      const downloads=payload.downloads||[];
      downloadsGrid.innerHTML=downloads.length ? downloads.map(downloadRow).join('') : `<tr><td colspan="${isAdmin ? 6 : 5}" class="download-empty">Queue is empty.</td></tr>`;
    }
    setSyncStatus('Updates automatically', 'ok');
  }

  function schedule(delay){
    clearTimeout(timer);
    timer=setTimeout(tick, delay);
  }

  async function tick(){
    clearTimeout(timer);
    if(inFlight) inFlight.abort();
    const controller=new AbortController();
    inFlight=controller;
    try{
      const response=await fetch('/api/live', {cache:'no-store', signal:controller.signal});
      if(!response.ok) throw new Error(`Live refresh failed: ${response.status}`);
      renderPayload(await response.json());
    } catch(error){
      if(!controller.signal.aborted) setSyncStatus('Unable to refresh. Retrying…', 'bad');
    } finally {
      if(inFlight===controller){
        inFlight=null;
        schedule(document.hidden ? 30000 : 10000);
      }
    }
  }

  document.addEventListener('visibilitychange', ()=>{ if(!document.hidden) tick(); });
  page.addEventListener('focusout', ()=>setTimeout(tick, 150));
  page.addEventListener('toggle', event=>{ if(event.target.matches('details')) setTimeout(tick, 150); }, true);
  window.addEventListener('online', tick);
  tick();
})();
