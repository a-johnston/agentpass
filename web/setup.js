import { inspectInvite, invitationLink, serverOrigin } from './protocol.js';

const $ = id => document.getElementById(id);

export function showDetails(list, details) {
  list.replaceChildren();
  for (const [label, value] of Object.entries(details)) {
    const term = document.createElement('dt');
    const description = document.createElement('dd');
    term.textContent = label;
    description.textContent = value;
    list.append(term, description);
  }
  list.hidden = !list.childElementCount;
}

// The host can inspect and copy an invitation here, never redeem one.
export function linkBuilder() {
  const form = $('setup');
  const server = $('server-url');
  const key = $('invite-key');
  const link = $('share-link');
  const copy = $('copy-link');
  let timer, current, copied;

  function status(text, error = '') {
    $('status').textContent = text;
    $('status').classList.toggle('live', !$('preview').hidden);
    $('check-error').textContent = error;
  }

  function changed(event) {
    server.onblur = null;
    clearTimeout(timer);
    clearTimeout(copied);
    current?.abort();
    current = null;
    link.value = '';
    copy.disabled = true;
    copy.textContent = 'Copy';
    $('copy-note').textContent = '';
    $('preview').hidden = true;
    status('Link setup');
    const address = server.value.trim();
    const token = key.value.trim();
    if (!address || !token) return;

    // Never send an existing key to a partially typed hostname. A whole URL
    // pasted at once is ready; finish incremental edits on blur or Enter.
    if (event?.target === server && event.data?.trim() !== address) {
      server.onblur = () => changed();
      $('copy-note').textContent = 'Finish the server URL, then press Enter or leave the field to verify.';
      return;
    }
    const check = new AbortController();
    current = check;
    timer = setTimeout(async () => {
      let backend, url;
      try { backend = serverOrigin(address); }
      catch { return status('Link setup', 'Enter an HTTPS server URL without a path, or use HTTP on loopback.'); }
      try { url = invitationLink(backend, token); }
      catch { return status('Link setup', 'Paste the 22-character invitation key printed by Agentpass.'); }
      status('Verifying…');
      const timeout = setTimeout(() => check.abort(), 10000);
      try {
        const info = await inspectInvite(backend, token, check.signal);
        if (check.signal.aborted) return;
        $('preview-title').textContent = info.instance;
        showDetails($('preview-details'), info.details);
        $('preview').hidden = false;
        link.value = url;
        copy.disabled = false;
        status('Verified');
      } catch (error) {
        if (current !== check) return;
        status('Not verified', error.status === 409 ? 'This invitation has already been used.' :
          error.status === 401 ? 'This server did not accept the invitation key.' :
          `Could not verify the invitation. Check the server URL and that it allows ${location.origin}.`);
      } finally { clearTimeout(timeout); }
    }, 400);
  }

  form.onsubmit = event => event.preventDefault();
  form.oninput = changed;
  form.onkeydown = event => {
    if (event.key !== 'Enter' || event.isComposing || ![server, key].includes(event.target)) return;
    event.preventDefault();
    changed();
  };
  link.onclick = () => link.select();
  copy.onclick = async () => {
    const value = link.value;
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      if (link.value !== value) return;
      copy.textContent = 'Copied';
      clearTimeout(copied);
      copied = setTimeout(() => { copy.textContent = 'Copy'; }, 1800);
    } catch {
      if (link.value !== value) return;
      link.select();
      $('copy-note').textContent = 'Copy the selected link to share it.';
    }
  };
  form.hidden = false;
  changed();
}
