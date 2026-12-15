const encode = text => btoa(text).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
const decode = text => atob(text.replaceAll('-', '+').replaceAll('_', '/'));

// Host is omitted for a same-origin page. A remote host defaults to HTTPS.
export function decodeLink(hash, origin = location.origin) {
  const parts = hash.slice(1).split('.');
  let [type, token, host] = parts;
  let backend = origin;
  if (parts.length === 1) {
    // Original v1 links from launchers still running during a static site upgrade.
    const old = JSON.parse(decode(type));
    if (old[0] !== 1 || !/^[\w-]{43}$/.test(old[2])) throw Error('Invalid link');
    [type, backend, token] = ['i', old[1], old[2]];
  } else {
    if (parts.length > 3 || (parts.length === 3 && !/^[\w-]+$/.test(host))) throw Error('Invalid link');
    if (host) {
      const address = decode(host);
      backend = address.startsWith('http://') ? address : `https://${address}`;
    }
    const length = type === 'i' ? 22 : 43;
    if (!['i', 's'].includes(type) || token.length !== length || !/^[\w-]+$/.test(token)) throw Error('Invalid link');
  }
  const url = new URL(backend);
  const loopback = ['localhost', '127.0.0.1'].includes(url.hostname);
  if (url.origin !== backend || !(url.protocol === 'https:' || (loopback && url.protocol === 'http:'))) {
    throw Error('Invalid link');
  }
  if (type === 'i') return { backend, invite: token };
  return { backend, key: Array.from(decode(token), c => c.charCodeAt(0).toString(16).padStart(2, '0')).join('') };
}

function suffix(backend, origin) {
  return backend === origin ? '' : '.' + encode(backend.replace(/^https:\/\//, ''));
}

export function serverOrigin(value) {
  // Accept an origin (and optional trailing slash), never a credential, API
  // path or query. Validate before making any request with the invite key.
  if (!/^https?:\/\/[^\s\\/@?#]+\/?$/i.test(value)) throw Error('Invalid server URL');
  const url = new URL(value);
  if (url.protocol !== 'https:' && !['127.0.0.1', 'localhost'].includes(url.hostname)) {
    throw Error('HTTPS required');
  }
  return url.origin;
}

export function invitationLink(backend, token, page = location.href) {
  const url = new URL(page);
  if (!/^[\w-]{22}$/.test(token)) throw Error('Invalid invitation key');
  url.search = '';
  url.hash = `i.${token}${suffix(serverOrigin(backend), url.origin)}`;
  return url.href;
}

export function newSession(backend, origin = location.origin) {
  // Keep the 32-byte session secret, but use base64url instead of hex in the fragment.
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  const token = encode(String.fromCharCode(...bytes));
  const hash = `#s.${token}${suffix(backend, origin)}`;
  return { hash, key: decodeLink(hash, origin).key };
}

export async function request(backend, token, path, body, signal) {
  const headers = { Authorization: `Bearer ${token}` };
  const response = await fetch(`${backend}/api/${path}`, {
    method: body === undefined ? 'GET' : 'POST', headers, body, signal, credentials: 'omit', redirect: 'error', cache: 'no-store',
  });
  if (!response.ok) throw Object.assign(Error(`HTTP ${response.status}`), { status: response.status });
  return response;
}

export async function inspectInvite(backend, token, signal) {
  const info = await (await request(backend, token, 'invite', undefined, signal)).json();
  if (info?.claimed === true) throw Object.assign(Error('Already used'), { status: 409 });
  if (info?.claimed !== false || typeof info.instance !== 'string' || !info.instance) throw Error('Not an invitation');
  // Legacy launchers sent just the instance name and claimed flag.
  const { instance, details = {} } = info;
  if (!details || typeof details !== 'object' || Array.isArray(details) ||
      Object.values(details).some(value => typeof value !== 'string')) throw Error('Not an invitation');
  return { instance, details };
}

// Fetch doesn't expose upload progress. Finishing the request body is not the
// same as the launcher finishing the copy into the guest.
export function uploadFile(backend, key, file, progress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `${backend}/api/inbox?name=${encodeURIComponent(file.name)}`);
    xhr.setRequestHeader('Authorization', `Bearer ${key}`);
    xhr.upload.onprogress = e => {
      if (e.lengthComputable && e.total) progress(`${Math.floor(100 * e.loaded / e.total)}%`);
    };
    xhr.upload.onload = () => progress('Saving…');
    xhr.onload = () => xhr.status === 201 ? resolve() : reject(Error(`HTTP ${xhr.status}`));
    xhr.onerror = xhr.onabort = () => reject(Error('Upload failed'));
    xhr.send(file);
  });
}

// A partial final line is not committed; on reconnect, request it again by cursor.
export async function* records(body) {
  const reader = body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) return;
      const lines = (pending + value).split('\n');
      pending = lines.pop();
      for (const line of lines) if (line) yield JSON.parse(line);
    }
  } finally {
    await reader.cancel();
  }
}
