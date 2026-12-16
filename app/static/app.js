const $ = (id) => document.getElementById(id);
let polling = null;
let publishSlot = null;
let jobLimit = 100;
let totals = null;
let activeAccountId = new URLSearchParams(location.search).get("account_id") || localStorage.getItem("clipvault.account_id") || "legacy";
localStorage.setItem("clipvault.account_id", activeAccountId);
function withAccount(path) { if (path.startsWith("/api/accounts")) return path; return `${path}${path.includes("?") ? "&" : "?"}account_id=${encodeURIComponent(activeAccountId)}`; }

async function api(path, options = {}) {
  const response = await fetch(withAccount(path), { headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}
function showNotice(message, bad = false) { const el = $('notice'); el.textContent = message; el.classList.remove('hidden', 'bad'); if (bad) el.classList.add('bad'); }
function esc(value) { return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function renderJobs(jobs) {
  const pending = totals ? totals.pending : jobs.filter(j => j.status === 'pending_upload').length;
  const published = totals ? totals.published : jobs.filter(j => j.status === 'completed' && j.youtube_video_id).length;
  $('pendingCount').textContent = pending;
  $('publishedCount').textContent = published;
  const paused = Boolean(publishSlot && publishSlot.publishing_paused);
  $('schedulerState').textContent = paused ? 'Publishing paused' : (pending ? 'Queue active' : (publishSlot && publishSlot.seconds_until_next > 0 ? 'Cooldown' : 'Ready'));
  $('nextSlot').textContent = paused ? `Paused · ${formatCountdown(publishSlot.seconds_until_next)}` : (publishSlot && publishSlot.seconds_until_next > 0 ? formatCountdown(publishSlot.seconds_until_next) : 'Available');
  let pauseNotice = document.getElementById('publishPauseNotice');
  if (paused) {
    if (!pauseNotice) { pauseNotice = document.createElement('p'); pauseNotice.id = 'publishPauseNotice'; pauseNotice.className = 'dashboard-note scheduler-paused'; $('schedulerState').closest('.dashboard').appendChild(pauseNotice); }
    pauseNotice.textContent = `${publishSlot.pause_reason || 'Publishing temporarily paused'}${publishSlot.pause_until ? ` · resumes ${new Date(publishSlot.pause_until).toLocaleString()}` : ' · reconnect Google to resume'}`;
    pauseNotice.classList.remove('hidden');
  } else if (pauseNotice) { pauseNotice.classList.add('hidden'); }
  if (!jobs.length) { $('jobs').innerHTML = '<div class="empty">No videos submitted yet.</div>'; return; }
  $('jobs').innerHTML = jobs.map(job => {
    const title = job.title || job.filename || job.url;
    const status = String(job.status || '').replaceAll('_', ' ');
    const driveLink = job.drive_url ? `<a href="${esc(job.drive_url)}" target="_blank" rel="noopener">Drive ↗</a>` : '';
    const youtubeLink = job.youtube_url ? `<a href="${esc(job.youtube_url)}" target="_blank" rel="noopener">YouTube ↗</a>` : '';
    const links = [driveLink, youtubeLink].filter(Boolean).join(' · ');
    const error = job.error ? `<div class="error">${esc(job.error)}</div>` : '';
    const retry = job.status === 'failed' ? `<button class="ghost retry-job" data-job-id="${esc(job.id)}" type="button" data-unconfirmed="${job.upload_unconfirmed ? 1 : 0}">${job.upload_unconfirmed ? 'Checked YouTube · upload again' : 'Retry transfer'}</button>` : '';
    let preview = '';
    try { const m = JSON.parse(job.metadata_json || '{}'); if (m.snippet) preview = `<div class="metadata-preview"><strong>Prepared YouTube metadata</strong><div>${esc(m.snippet.title || '')}</div><small>${esc((m.snippet.description || '').slice(0,300))}</small><small>Tags: ${esc((m.snippet.tags || []).join(', '))}</small></div>`; } catch {}
    let analytics = '';
    try { const a = JSON.parse(job.analytics_json || 'null'); if (a) analytics = `<div class="analytics-grid"><div><span>Views</span><b>${fmt(a.views)}</b></div><div><span>Watch time</span><b>${fmt(a.estimatedMinutesWatched)} min</b></div><div><span>Avg. view</span><b>${fmtDuration(a.averageViewDuration)}</b></div><div><span>Likes</span><b>${fmt(a.likes)}</b></div><div><span>Comments</span><b>${fmt(a.comments)}</b></div><div><span>Subscribers</span><b>${fmt(a.subscribersGained)}</b></div></div><small class="analytics-updated">Analytics updated ${esc(a.refreshed_at || job.analytics_updated_at || '')}</small>`; } catch {}
    const refreshAnalytics = job.youtube_video_id ? `<button class="ghost analytics-refresh" data-job-id="${esc(job.id)}" type="button">Refresh analytics</button>` : '';
    const approve = job.status === 'awaiting_approval' ? `<button class="primary approve-job" data-job-id="${esc(job.id)}" type="button">Approve & queue publishing</button>` : '';
    const progress = ['pending_upload','publishing','completed','awaiting_approval'].includes(job.status) ? (job.status === 'completed' ? 100 : job.status === 'publishing' ? Number(job.youtube_progress)||0 : 96) : Number(job.progress)||0;
    const queueHint = job.status === 'pending_upload' ? '<small class="queue-hint">Stored in Drive · waiting for next 3-hour YouTube slot</small>' : job.status === 'publishing' ? '<small class="queue-hint">YouTube upload slot reserved · publishing now</small>' : '';
    return `<article class="job"><div class="job-top"><div class="job-title">${esc(title)}</div><span class="job-stage">${esc(status)}</span></div><div class="bar"><i style="width:${Math.max(0,Math.min(100,progress))}%"></i></div><div class="job-foot"><span>${Math.round(progress)}% · ${esc(job.filename || 'Preparing video')}</span>${links}</div>${queueHint}${preview}${analytics}${error}<div class="job-actions">${approve}${refreshAnalytics}${retry}</div></article>`;
  }).join('') + (totals && totals.total > jobs.length && jobLimit < 5000 ? '<button class="ghost show-older" type="button">Show older</button>' : '');
}
function fmt(v) { return Number(v || 0).toLocaleString(); }
function fmtDuration(v) { const n = Number(v || 0); return `${Math.floor(n/60)}m ${Math.round(n%60)}s`; }
function formatCountdown(seconds) { const h=Math.floor(seconds/3600),m=Math.floor((seconds%3600)/60),s=seconds%60; return `${h}h ${m}m ${s}s`; }
async function refreshJobs() { try { const data = await api(`/api/downloads?limit=${jobLimit}`); totals = data.totals; publishSlot = data.publish_slot; renderJobs(data.jobs); const active = data.jobs.some(j => ['queued','processing','pending_upload','publishing'].includes(j.status)); if (!active && polling) { clearInterval(polling); polling = null; } } catch (e) { if (e.message !== 'Login required.') showNotice(e.message, true); } }
async function init() {
  const initialConfig = await api('/api/config');
  if (initialConfig.auth_required && !initialConfig.authenticated) {
    $('loginPanel').classList.remove('hidden');
    $('appPanel').classList.add('hidden');
    return;
  }
  $('loginPanel').classList.add('hidden');
  const {accounts} = await api('/api/accounts');
  const selector = $('accountSelect');
  selector.innerHTML = accounts.map(a => `<option value="${esc(a.id)}">${esc(a.email)}${a.status === 'active' ? '' : ` · ${esc(a.status)}`}</option>`).join('');
  if (!accounts.some(a => a.id === activeAccountId)) activeAccountId = accounts[0]?.id || 'legacy';
  selector.value = activeAccountId;
  const config = await api('/api/config');
  if (new URLSearchParams(location.search).get('google') === 'drive_connected') showNotice('Google Drive connected. Next, authorize YouTube upload and Analytics.');
  if (new URLSearchParams(location.search).get('google') === 'youtube_connected') showNotice('YouTube upload and Analytics authorized successfully.');
  if (new URLSearchParams(location.search).get('google') === 'error') showNotice('Google authorization was not completed.', true);
  if (config.auth_required && !config.authenticated) $('loginPanel').classList.remove('hidden'); else $('appPanel').classList.remove('hidden');
  if (!config.auth_required || config.authenticated) {
  if (config.drive.connected && config.drive.youtube_upload_scope && config.drive.youtube_analytics_scope) { $('driveText').textContent = (config.drive.folder_configured ? 'Drive + YouTube + Analytics connected · configured Drive folder' : 'Drive + YouTube + Analytics connected · My Drive') + (config.metadata_ai_configured ? ` · DeepSeek ${config.metadata_model} metadata enabled` : ' · local metadata fallback') + ` · ${config.youtube_chunk_size_mb} MiB chunks · 3-hour publishing`; $('connectDrive').href = `/auth/google/youtube/start?account_id=${encodeURIComponent(activeAccountId)}`; $('connectDrive').textContent = 'Reconnect YouTube ↗'; }
  else if (config.drive.reconnect_required) { $('driveText').textContent = 'Google Drive authorization expired · reconnect required'; $('connectDrive').href = `/auth/google/drive/start?account_id=${encodeURIComponent(activeAccountId)}`; $('connectDrive').textContent = 'Reconnect Drive ↗'; }
  else if (config.drive.connected) { $('driveText').textContent = 'Drive connected · authorize YouTube upload and Analytics separately'; $('connectDrive').href = `/auth/google/youtube/start?account_id=${encodeURIComponent(activeAccountId)}`; $('connectDrive').textContent = 'Authorize YouTube ↗'; }
  else { $('driveText').textContent = 'Drive not connected · connect Google Drive first'; $('connectDrive').href = `/auth/google/drive/start?account_id=${encodeURIComponent(activeAccountId)}`; $('connectDrive').textContent = 'Connect Drive ↗'; }
  } else { $('driveText').textContent = 'Log in to view connection status'; }
  if (!config.auth_required || config.authenticated) { await refreshJobs(); polling = setInterval(refreshJobs, 2500); }
}
$('loginForm').addEventListener('submit', async e => { e.preventDefault(); $('loginError').textContent = ''; try { await api('/api/login', { method:'POST', body:JSON.stringify({password:$('password').value}) }); $('loginPanel').classList.add('hidden'); $('appPanel').classList.remove('hidden'); await init(); } catch(err) { $('loginError').textContent = err.message; } });
$('downloadForm').addEventListener('submit', async e => { e.preventDefault(); const button = e.submitter; button.disabled = true; button.textContent = 'Starting…'; try { await api('/api/downloads', {method:'POST', body:JSON.stringify({account_id:activeAccountId,url:$('url').value.trim(),title:$('youtubeTitle').value.trim()||null,description:$('youtubeDescription').value||null,tags:$('youtubeTags').value||null,privacy_status:$('youtubeVisibility').value,publish_mode:$('publishMode').value})}); $('url').value = ''; $('youtubeTitle').value=''; $('youtubeDescription').value=''; $('youtubeTags').value=''; showNotice($('publishMode').value === 'review' ? 'Queued. ClipVault will store the video in Drive and pause for your approval.' : 'Queued. ClipVault will store the video in Drive, then queue it for the next available 3-hour YouTube publishing slot. You can close this page.'); await refreshJobs(); if (!polling) polling = setInterval(refreshJobs, 2500); } catch(err) { showNotice(err.message, true); } finally { button.disabled = false; button.innerHTML = 'Queue transfer <span>↗</span>';  } });
$('refresh').addEventListener('click', refreshJobs);
document.querySelectorAll('.mode-choice').forEach(button => button.addEventListener('click', () => { $('publishMode').value = button.dataset.mode; document.querySelectorAll('.mode-choice').forEach(item => { const selected = item === button; item.classList.toggle('active', selected); item.setAttribute('aria-pressed', String(selected)); }); }));
$('jobs').addEventListener('click', async e => { if (e.target.closest('.show-older')) { jobLimit = Math.min(5000, jobLimit + 100); await refreshJobs(); return; } const analytics = e.target.closest('.analytics-refresh'); if (analytics) { analytics.disabled = true; analytics.textContent = 'Refreshing…'; try { await api(`/api/downloads/${encodeURIComponent(analytics.dataset.jobId)}/analytics/refresh`, {method:'POST'}); showNotice('YouTube analytics refreshed.'); await refreshJobs(); } catch(err) { showNotice(err.message, true); analytics.disabled = false; analytics.textContent = 'Refresh analytics'; } return; } const approve = e.target.closest('.approve-job'); if (approve) { approve.disabled = true; try { await api(`/api/downloads/${encodeURIComponent(approve.dataset.jobId)}/approve`, {method:'POST'}); showNotice('Approved. The video is approved and waiting for its next 3-hour YouTube publishing slot.'); await refreshJobs(); if (!polling) polling = setInterval(refreshJobs, 2500); } catch(err) { showNotice(err.message, true); approve.disabled = false; } return; } const button = e.target.closest('.retry-job'); if (!button) return; if (button.dataset.unconfirmed === '1' && !confirm('Is this video missing from YouTube Studio? Uploading again can create a duplicate.')) return; button.disabled = true; try { await api(`/api/downloads/${encodeURIComponent(button.dataset.jobId)}/retry`, {method:'POST'}); showNotice('Transfer requeued. ClipVault will retry it in the background.'); await refreshJobs(); if (!polling) polling = setInterval(refreshJobs, 2500); } catch(err) { showNotice(err.message, true); button.disabled = false; } });
init().catch(err => showNotice(err.message, true));

$('accountSelect').addEventListener('change', async e => { activeAccountId=e.target.value; localStorage.setItem('clipvault.account_id',activeAccountId); if (polling) clearInterval(polling); polling=null; await init(); if (!polling) polling=setInterval(refreshJobs,2500); });
$('addAccount').addEventListener('click', async () => { const email=$('accountEmail').value.trim(); if (!email) return; try { const account=await api('/api/accounts',{method:'POST',body:JSON.stringify({email})}); $('accountEmail').value=''; activeAccountId=account.id; localStorage.setItem('clipvault.account_id',activeAccountId); await init(); showNotice(`Account ${account.email} ready. Connect its Google Drive, then its YouTube account.`); if (!polling) polling=setInterval(refreshJobs,2500); } catch(err) { showNotice(err.message,true); } });
