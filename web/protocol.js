export function decodeInvite(hash) {
  const raw = hash.slice(1).replaceAll('-', '+').replaceAll('_', '/');
  const [version, backend, token] = JSON.parse(atob(raw));
  const url = new URL(backend);
  const loopback = ['localhost', '127.0.0.1'].includes(url.hostname);
  if (version !== 1 || backend !== url.origin || !/^[\w-]{43}$/.test(token) ||
      !(url.protocol === 'https:' || (loopback && url.protocol === 'http:'))) throw Error('Invalid link');
  return { backend, token };
}

export function sessionKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), n => n.toString(16).padStart(2, '0')).join('');
}

export async function request(backend, token, path, body) {
  const headers = { Authorization: `Bearer ${token}` };
  const response = await fetch(`${backend}/api/${path}`, {
    method: body === undefined ? 'GET' : 'POST', headers, body, credentials: 'omit', redirect: 'error', cache: 'no-store',
  });
  if (!response.ok) throw Object.assign(Error(`HTTP ${response.status}`), { status: response.status });
  return response;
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
