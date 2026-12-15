import { decodeLink, newSession, records, request, uploadFile } from './protocol.js';
import { transcript } from './transcript.js';
import { filePanel } from './files.js';

const $ = id => document.getElementById(id);
let backend, key, state, online = false;
const api = (path, body) => request(backend, key, path, body);
const render = transcript($('messages'), $('scroll'));
const refresh = filePanel(api, (file, progress) => uploadFile(backend, key, file, progress));
const feedback = text => { $('feedback').textContent = text; };
function controls() {
  $('send').hidden = state === 'busy';
  $('send').disabled = !online || state !== 'ready';
  $('stop').hidden = state !== 'busy';
  $('stop').disabled = !online;
  $('files').hidden = $('panel').hidden && !['ready', 'busy'].includes(state);
  $('status').classList.toggle('live', online && state !== 'closed');
  $('status').textContent = !online ? 'Reconnecting…' :
    ({ provisioning: 'Preparing workspace…', starting: 'Connecting…', ready: 'Connected', busy: 'Working…', closed: 'Disconnected' })[state];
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
          if (state === 'closed') {
            feedback(event.reason === 'startup_failed'
              ? 'The agent could not start. Ask the host to check the setup and send a new invitation.'
              : 'Agent disconnected. Ask the host for a new invitation.');
            return;
          }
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

// Older browsers need to measure wrapped lines themselves. CSS caps the height.
if (!CSS.supports('field-sizing', 'content')) {
  const input = $('prompt');
  function fitPrompt() {
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight}px`;
  }
  input.addEventListener('input', fitPrompt);
  let width;
  new ResizeObserver(([entry]) => {
    if (width === entry.contentRect.width) return;
    width = entry.contentRect.width;
    fitPrompt();
  }).observe($('composer'));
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
    if (input.value === text) {
      input.value = '';
      input.style.height = '';
    }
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

function showDetails(details) {
  const list = $('details');
  for (const [label, value] of Object.entries(details || {})) {
    const term = document.createElement('dt');
    const description = document.createElement('dd');
    term.textContent = label;
    description.textContent = value;
    list.append(term, description);
  }
  list.hidden = !list.childElementCount;
}

async function boot() {
  if (!location.hash) {
    $('status').textContent = 'Not connected';
    $('intro').textContent = 'Open the invitation link from your host to get started.';
    return;
  }
  let link;
  try { link = decodeLink(location.hash); }
  catch { $('status').textContent = 'Invalid link'; $('intro').textContent = 'Ask your host for a complete invitation.'; return; }
  backend = link.backend;
  if (link.key) {
    key = link.key;
    return connect();
  }
  $('address').textContent = backend;
  try {
    const info = await (await request(backend, link.invite, 'invite')).json();
    if (info.claimed) throw Object.assign(Error(), { status: 409 });
    $('title').textContent = `Join ${info.instance}`;
    $('intro').textContent = '';
    showDetails(info.details);
    $('status').textContent = 'Invited';
    $('start').hidden = false;
  } catch (error) {
    $('status').textContent = 'Unavailable';
    $('intro').textContent = error.status === 409 ? 'This invitation has already been used.' : 'Check the link or ask your host if the agent is available.';
    return;
  }
  // Reuse the same credential if the first POST succeeded but its reply was lost.
  const session = newSession(backend);
  $('start').onclick = async () => {
    $('start').disabled = true;
    try {
      await request(backend, link.invite, 'start', session.key);
      key = session.key;
      history.replaceState(null, '', session.hash);
      connect();
    } catch (error) {
      $('intro').textContent = error.status === 409 ? 'This invitation has already been used.' : 'Could not connect. Try again.';
      $('start').disabled = false;
    }
  };
}
window.addEventListener('hashchange', () => location.reload());
boot();
