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

export function newSession(backend, origin = location.origin) {
  // Keep the 32-byte session secret, but use base64url instead of hex in the fragment.
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  const token = encode(String.fromCharCode(...bytes));
  const suffix = backend === origin ? '' : '.' + encode(backend.replace(/^https:\/\//, ''));
  const hash = `#s.${token}${suffix}`;
  return { hash, key: decodeLink(hash, origin).key };
}

export async function request(backend, token, path, body) {
  const headers = { Authorization: `Bearer ${token}` };
  const response = await fetch(`${backend}/api/${path}`, {
    method: body === undefined ? 'GET' : 'POST', headers, body, credentials: 'omit', redirect: 'error', cache: 'no-store',
  });
  if (!response.ok) throw Object.assign(Error(`HTTP ${response.status}`), { status: response.status });
  return response;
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
