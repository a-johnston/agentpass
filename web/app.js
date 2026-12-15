import { decodeInvite, records, request, sessionKey } from './protocol.js';
import { transcript } from './transcript.js';
import { filePanel } from './files.js';

const $ = id => document.getElementById(id);
const store = `agentpass:${location.pathname}`;
let backend, key, state, online = false;
const api = (path, body) => request(backend, key, path, body);
const render = transcript($('messages'), $('scroll'));
const refresh = filePanel(api);
const feedback = text => { $('feedback').textContent = text; };
function controls() {
  $('send').hidden = state === 'busy';
  $('send').disabled = !online || state !== 'ready';
  $('stop').hidden = state !== 'busy';
  $('stop').disabled = !online;
  $('files').hidden = !['ready', 'busy'].includes(state);
  $('status').classList.toggle('live', online && state !== 'closed');
  $('status').textContent = !online ? 'Reconnecting…' :
    ({ starting: 'Connecting…', ready: 'Connected', busy: 'Working…', closed: 'Disconnected' })[state];
}

async function connect() {
  $('welcome').hidden = true;
  $('workspace').hidden = false;
  $('prompt').focus();
  state = 'starting';
  online = true;
  controls();
  let cursor = 0;
  while (state !== 'closed') {
    try {
      const response = await api(`events?after=${cursor}`);
      online = true;
      controls();
      for await (const event of records(response.body)) {
        if (event.seq <= cursor) continue;
        render(event, event.seq !== cursor + 1);
        cursor = event.seq;
        if (event.kind === 'state') {
          state = event.state;
          if (event.agent) $('agent').textContent = event.agent;
          controls();
          if (state === 'closed') { feedback('Agent disconnected. Ask the host for a new invitation.'); return; }
          if (state === 'ready') refresh();
        }
      }
    } catch (error) {
      if (error.status === 401 || error.status === 403) {
        state = 'closed';
        controls();
        feedback('This session is no longer available.');
        return;
      }
    }
    online = false;
    controls();
    await new Promise(resolve => setTimeout(resolve, 1600));
  }
}

$('composer').onsubmit = async e => {
  e.preventDefault();
  const input = $('prompt');
  const text = input.value;
  if (!text.trim() || $('send').disabled) return;
  $('send').disabled = true;
  feedback('');
  try {
    await api('prompt', text);
    if (input.value === text) input.value = '';
    input.focus();
  } catch { feedback('Could not confirm sending. Check the conversation before retrying.'); controls(); }
};
$('prompt').onkeydown = e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    $('composer').requestSubmit();
  }
};
$('stop').onclick = async () => {
  $('stop').disabled = true;
  try { await api('cancel', ''); }
  catch { feedback('Could not stop the agent.'); controls(); }
};

function remember(value) {
  try { sessionStorage.setItem(store, JSON.stringify(value)); } catch { /* Still works until reload. */ }
}
async function boot() {
  let saved;
  try { saved = JSON.parse(sessionStorage.getItem(store)); } catch { /* Storage disabled. */ }
  if (!location.hash) {
    if (saved?.connected) {
      ({ backend, key } = saved);
      return connect();
    }
    $('status').textContent = 'Not connected';
    $('intro').textContent = 'Open the invitation link from your host to get started.';
    return;
  }
  let invite;
  try { invite = decodeInvite(location.hash); }
  catch { $('status').textContent = 'Invalid link'; $('intro').textContent = 'Ask your host for a complete invitation.'; return; }
  backend = invite.backend;
  $('address').textContent = backend;
  const pending = saved?.pending === invite.token && saved.backend === backend;
  key = pending ? saved.key : sessionKey();
  try {
    const info = await (await request(backend, invite.token, 'invite')).json();
    if (info.claimed && !pending) throw Object.assign(Error(), { status: 409 });
    $('title').textContent = `Join ${info.instance}`;
    $('intro').textContent = 'This agent can run programs and use the network. Only share files you trust this host to access.';
    $('status').textContent = 'Invited';
    $('start').hidden = false;
  } catch (error) {
    $('status').textContent = 'Unavailable';
    $('intro').textContent = error.status === 409 ? 'This invitation has already been used.' : 'Check the link or ask your host if the agent is available.';
    return;
  }
  $('start').onclick = async () => {
    $('start').disabled = true;
    remember({ backend, key, pending: invite.token });
    try {
      await request(backend, invite.token, 'start', key);
      remember({ backend, key, connected: true });
      history.replaceState(null, '', location.pathname + location.search);
      connect();
    } catch (error) {
      $('intro').textContent = error.status === 409 ? 'This invitation has already been used.' : 'Could not connect. Try again.';
      $('start').disabled = false;
    }
  };
}
window.addEventListener('hashchange', () => location.reload());
boot();
