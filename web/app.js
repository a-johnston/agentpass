import { decodeLink, inspectInvite, newSession, records, request, uploadFile } from './protocol.js';
import { linkBuilder, showDetails } from './setup.js';
import { transcript } from './transcript.js';
import { filePanel } from './files.js';

const $ = id => document.getElementById(id);
let backend, key, state, online = false;
const api = (path, body) => request(backend, key, path, body);
const render = transcript($('messages'), $('scroll'));
const refresh = filePanel(api, (file, progress) => uploadFile(backend, key, file, progress));
const feedback = text => { $('feedback').textContent = text; };

function showStatus(name) {
  const status = $('status');
  status.classList.toggle('live', ['provisioning', 'starting', 'ready', 'busy'].includes(name));
  status.classList.toggle('failure', name === 'failed');
  status.textContent = ({
    provisioning: 'Preparing workspace…', starting: 'Preparing workspace…',
    ready: 'Connected', busy: 'Working…', reconnecting: 'Reconnecting…',
    failed: 'Connection failed', closed: 'Disconnected',
  })[name] || '';
}

function controls() {
  $('send').hidden = state === 'busy';
  $('send').disabled = !online || state !== 'ready';
  $('stop').hidden = state !== 'busy';
  $('stop').disabled = !online;
  $('files').hidden = $('panel').hidden && !['ready', 'busy'].includes(state);
  showStatus(online || state === 'failed' ? state : 'reconnecting');
}

async function connect(initialState) {
  $('welcome').hidden = true;
  $('workspace').hidden = false;
  $('prompt').focus();
  state = initialState;
  online = true;
  controls();
  let cursor = 0;
  while (true) {
    try {
      const response = await api(`events?after=${cursor}`);
      online = true;
      controls();
      for await (const event of records(response.body)) {
        if (event.seq <= cursor) continue;
        render(event, event.seq !== cursor + 1);
        cursor = event.seq;
        if (event.kind === 'state') {
          state = event.reason === 'startup_failed' ? 'failed' : event.state;
          if (event.agent) $('agent').textContent = event.agent;
          controls();
          if (state === 'failed' || state === 'closed') {
            feedback(state === 'failed'
              ? 'The agent could not start. Ask the host to check the setup and send a new invitation.'
              : 'Agent disconnected. Ask the host for a new invitation.');
            return;
          }
          if (state === 'ready') refresh();
        }
      }
    } catch (error) {
      if (error.status === 401 || error.status === 403) {
        state = 'failed';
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

async function boot() {
  if (!location.hash) return linkBuilder();
  $('invitation').hidden = false;
  let link;
  try { link = decodeLink(location.hash); }
  catch { $('intro').textContent = 'Invalid link. Ask your host for a complete invitation.'; return; }
  backend = link.backend;
  if (link.key) {
    key = link.key;
    return connect('reconnecting');
  }
  $('address').textContent = backend;
  try {
    const info = await inspectInvite(backend, link.invite);
    $('title').textContent = `Join ${info.instance}`;
    $('intro').textContent = '';
    showDetails($('details'), info.details);
    $('start').hidden = false;
  } catch (error) {
    $('intro').textContent = error.status === 409 ? 'This invitation has already been used.' : 'Check the link or ask your host if the agent is available.';
    return;
  }
  // Reuse the same credential if the first POST succeeded but its reply was lost.
  const session = newSession(backend);
  $('start').onclick = async () => {
    $('start').disabled = true;
    $('intro').textContent = '';
    showStatus('starting');
    try {
      await request(backend, link.invite, 'start', session.key);
      key = session.key;
      history.replaceState(null, '', session.hash);
      connect('starting');
    } catch (error) {
      showStatus(error.status === 409 ? '' : 'failed');
      $('intro').textContent = error.status === 409 ? 'This invitation has already been used.'
        : error.status === 503 ? 'The host is busy. Try again in a moment.'
        : 'Could not connect. Try again.';
      $('start').disabled = false;
    }
  };
}
window.addEventListener('hashchange', () => location.reload());
boot();
